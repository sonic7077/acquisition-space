"""Resolve public video media via TikHub and transcribe its original audio."""
from dataclasses import dataclass
from hashlib import sha256
import importlib.util
import json
import logging
from math import ceil
import os
from pathlib import Path
from random import uniform
import re
import shutil
import subprocess
import sys
from threading import BoundedSemaphore
import time
from urllib.parse import urlsplit
from uuid import uuid4
import wave

from fastapi import HTTPException, Request
import httpx
from sqlalchemy import func, select, text
from fastapi.responses import JSONResponse

from ..db import Record, User, business_today, now
from ..discovery import number
from ..security import can_record, require_record
from ..permissions import has_feature
from . import tikhub
from .common import client, config as integration_config, IntegrationError, tikhub_budget_key, tikhub_budget_calls, append_tikhub_event
from .platforms import WX_DETAIL
from .transcript_corrector import INSURANCE_ASR_INITIAL_PROMPT, apply_asr_glossary_fixes
from .transcript_network import platform_media_candidates

DOUYIN_DETAIL = '/api/v1/douyin/web/fetch_one_video'
DOUYIN_DETAIL_APP = '/api/v1/douyin/app/v3/fetch_one_video'
DOUYIN_SHARE = '/api/v1/douyin/web/fetch_one_video_by_share_url'
XHS_DETAIL = '/api/v1/xiaohongshu/app_v2/get_video_note_detail'
MAX_MEDIA_BYTES = 120_000_000
MEDIA_TRANSFER_SECONDS = 300
MAX_AUDIO_SECONDS = 20 * 60
MAX_CLOUD_AUDIO_SECONDS = 10 * 60
LONG_VIDEO_SEGMENT_THRESHOLD = 150
AUDIO_SEGMENT_SECONDS = 120
DOWNLOAD_RESUME_ATTEMPTS = 4
TRANSCRIPT_CACHE_TTL_SECONDS = 48 * 3600
MIN_LOCAL_ASR_TIMEOUT = 240
MAX_LOCAL_ASR_TIMEOUT = 600
TRANSCRIPT_LEASE_SECONDS = 660
MAX_RETRIES = 3
MAX_MANUAL_UPLOAD_BYTES = 200 * 1024 * 1024
MANUAL_MEDIA_EXTENSIONS = frozenset({'.mp3', '.wav', '.m4a', '.aac', '.ogg', '.flac', '.mp4', '.mov', '.webm', '.mkv'})
MANUAL_TEXT_EXTENSIONS = frozenset({'.txt', '.md', '.srt', '.vtt'})
STREAM_AUDIO_TIMEOUT_SECONDS = 300
CDN_USER_AGENT = (
    'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) '
    'AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36'
)
PLATFORM_REFERERS = {
    '抖音': 'https://www.douyin.com/',
    '小红书': 'https://www.xiaohongshu.com/',
    '视频号': 'https://channels.weixin.qq.com/',
}
TRANSCRIPT_LINK_DAILY_CAP = 200
SUPPORTED_AUDIO_ERROR = f'视频超过 {MAX_AUDIO_SECONDS // 60} 分钟转写上限，请手工补充逐字稿'
MAX_TEXT_CHARS = 20_000
LOCAL_ASR = BoundedSemaphore(1)
LOGGER = logging.getLogger(__name__)
FASTER_WHISPER_FILES = (
    ('config.json', 10),
    ('model.bin', 10_000_000),
    ('tokenizer.json', 10),
    ('vocabulary.txt', 10),
)
FASTER_WHISPER_MIRRORS = (
    'https://modelscope.cn/models/Systran/faster-whisper-{model}/resolve/master/{filename}',
    'https://hf-mirror.com/Systran/faster-whisper-{model}/resolve/main/{filename}',
    'https://huggingface.co/Systran/faster-whisper-{model}/resolve/main/{filename}',
)
FASTER_WHISPER_WORKER = Path(__file__).with_name('faster_whisper_worker.py')
MEDIA_DOMAINS = {
    '抖音': ('douyinvod.com', 'douyinpic.com', 'bytecdn.cn', 'bytecdn.com', 'zjcdn.com'),
    '小红书': ('xhscdn.com', 'xiaohongshu.com', 'xhsimg.com'),
    '视频号': ('video.qq.com', 'weixin.qq.com'),
}


@dataclass(frozen=True)
class VideoIdentity:
    platform: str
    path: str
    parameter: str
    value: str


class MediaTooLarge(HTTPException):
    def __init__(self):
        super().__init__(422, '视频超过转写大小上限，请手工补充逐字稿')


class RetryableTranscriptError(IntegrationError):
    """Transient transcription/download/lock failure that should be retried automatically."""


def host_is(host, domains):
    return bool(host and any(host == domain or host.endswith('.' + domain) for domain in domains))


def parsed_url(value):
    if not isinstance(value, str) or not value or len(value) > 4096 or any(c.isspace() or ord(c) < 32 for c in value):
        return None
    try:
        p = urlsplit(value)
        if not p.hostname or p.username is not None or p.password is not None or p.fragment:
            return None
        _ = p.port
        return p
    except ValueError:
        return None


def video_identity(payload):
    if payload.get('unavailable'):
        return None
    platform = payload.get('platform')
    if platform not in MEDIA_DOMAINS:
        return None
    work_id = str(payload.get('platform_id') or '')
    share = payload.get('source')
    url = parsed_url(share)
    if url and (url.scheme != 'https' or url.port not in (None, 443)):
        url = None
    if platform == '抖音':
        if not work_id and url and host_is(url.hostname, ('douyin.com',)):
            match = re.fullmatch(r'/video/([0-9]{8,24})/?', url.path)
            if match:
                work_id = match[1]
        if re.fullmatch(r'[0-9]{8,24}', work_id):
            return VideoIdentity(platform, DOUYIN_DETAIL, 'aweme_id', work_id)
        if url and url.hostname == 'v.douyin.com' and re.fullmatch(r'/[a-zA-Z0-9_-]+/?', url.path):
            return VideoIdentity(platform, DOUYIN_SHARE, 'share_url', share)
    if platform == '小红书':
        if str(payload.get('content_type')).lower() in ('image', 'normal', '图文', '图文笔记'):
            return None
        if not work_id and url and host_is(url.hostname, ('xiaohongshu.com',)):
            match = re.fullmatch(r'/(?:explore|discovery/item)/([a-fA-F0-9]{24})/?', url.path)
            if match and not url.query:
                work_id = match[1]
        if re.fullmatch(r'[a-fA-F0-9]{24}', work_id):
            return VideoIdentity(platform, XHS_DETAIL, 'note_id', work_id)
        if url and host_is(url.hostname, ('xiaohongshu.com', 'xhslink.com', 'xhslink.cn')):
            if re.fullmatch(r'/(?:explore/|discovery/item/|o/)?[a-zA-Z0-9_-]+/?', url.path):
                return VideoIdentity(platform, XHS_DETAIL, 'share_text', share)
    if platform == '视频号':
        if re.fullmatch(r'[0-9]{8,26}', work_id):
            return VideoIdentity(platform, WX_DETAIL, 'object_id', work_id)
        if url and url.hostname == 'weixin.qq.com' and re.fullmatch(r'/sph/[a-zA-Z0-9_-]+/?', url.path):
            return VideoIdentity(platform, WX_DETAIL, 'share_url', share)
    return None


def response_media(http, identity, key, *, base_url=None):
    base = (base_url or tikhub.BASE).rstrip('/')
    params = {identity.parameter: identity.value}
    auth = {'Authorization': 'Bearer ' + key}

    def _call(target_base: str, active_http=None, *, path_override: str | None = None):
        cli = active_http or http
        req_path = path_override or identity.path
        if identity.platform == '视频号':
            return cli.post(target_base + req_path, headers=auth, json={**params, 'raw': False})
        return cli.get(target_base + req_path, headers=auth, params=params)

    alt = tikhub.fallback_base(base)
    bases = [b for b in (base, alt) if b]
    response = None
    last_exc: Exception | None = None
    for idx, target_base in enumerate(bases):
        try:
            resp = _call(target_base)
            response = resp
            # TikHub's Douyin web/fetch_one_video frequently returns zero-charge retryable HTTP 400
            # while app/v3/fetch_one_video succeeds immediately for the same aweme_id.
            if identity.path == DOUYIN_DETAIL and (
                tikhub.is_retryable_upstream_400(resp) or resp.status_code in (429, 500, 502, 503, 504)
            ):
                LOGGER.warning(
                    'TikHub %s%s returned HTTP %s; falling back to Douyin app/v3 detail endpoint',
                    target_base, identity.path, resp.status_code,
                )
                try:
                    app_resp = _call(target_base, path_override=DOUYIN_DETAIL_APP)
                    if app_resp.status_code == 200:
                        response = app_resp
                        break
                    response = app_resp
                except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout, httpx.RemoteProtocolError) as app_exc:
                    last_exc = app_exc
            if response.status_code in (429, 500, 502, 503, 504) and idx + 1 < len(bases):
                LOGGER.warning('TikHub %s returned HTTP %s for transcript media; trying fallback base', target_base, response.status_code)
                continue
            break
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout, httpx.RemoteProtocolError) as exc:
            last_exc = exc
            # On macOS with a local proxy, retry overseas fallback host (e.g. api.tikhub.io) via system proxy if direct failed.
            if not _is_mock_http_client(http):
                from ..net_proxy import system_proxy_url
                alt_proxy = system_proxy_url(target_base)
                if alt_proxy:
                    try:
                        with httpx.Client(
                            proxy=alt_proxy,
                            timeout=httpx.Timeout(25.0, connect=12.0),
                            follow_redirects=False,
                            trust_env=False,
                        ) as proxied:
                            resp = _call(target_base, proxied)
                            response = resp
                            break
                    except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout, httpx.RemoteProtocolError) as p_exc:
                        last_exc = p_exc
            if idx + 1 < len(bases):
                LOGGER.warning('TikHub %s failed (%s) for transcript media; trying fallback base', target_base, type(exc).__name__)
                continue
            raise
    if response is None:
        assert last_exc is not None
        raise last_exc
    candidates = platform_media_candidates(response, identity.platform)
    urls = list(dict.fromkeys(
        url for value in candidates
        if (url := media_url(value, identity.platform, allow_http_upgrade=True))
    ))
    if not urls:
        raise IntegrationError('平台未返回可读取的视频媒体，可能是作品已失效或没有音轨')
    return urls[:6]


def media_url(value, platform, *, allow_http_upgrade=False):
    p = parsed_url(value)
    if not p or p.port not in (None, 443):
        return None
    rednote_video_host = platform == '小红书' and re.fullmatch(r'sns-v[0-9]{1,3}\.rednotecdn\.com', p.hostname)
    if rednote_video_host or host_is(p.hostname, MEDIA_DOMAINS[platform]):
        if p.scheme == 'https':
            return value
        if p.scheme == 'http' and allow_http_upgrade:
            return p._replace(scheme='https').geturl()
    return None


def transcript_cache_dir(app, key: str) -> Path:
    root = app.state.data_dir / 'transcript-cache'
    root.mkdir(parents=True, exist_ok=True)
    digest = sha256(str(key).encode('utf-8')).hexdigest()[:32]
    folder = root / digest
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def load_checkpoint(folder: Path) -> dict:
    path = folder / 'checkpoint.json'
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_checkpoint(folder: Path, data: dict) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / 'checkpoint.json'
    tmp = folder / f'checkpoint.{uuid4().hex[:8]}.tmp'
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    os.replace(tmp, target)


def has_resumable_audio_checkpoint(app, key: str) -> bool:
    if app is None:
        return False
    root = getattr(app.state, 'data_dir', None)
    if root is None:
        return False
    folder = root / 'transcript-cache' / sha256(str(key).encode('utf-8')).hexdigest()[:32]
    audio_path = folder / 'audio.wav'
    if not audio_path.is_file() or audio_path.stat().st_size <= 44:
        return False
    ckpt = load_checkpoint(folder)
    return bool(ckpt.get('segmented') and ckpt.get('audio_done'))


def cleanup_transcript_cache(app, key: str) -> None:
    root = getattr(app.state, 'data_dir', None)
    if root is None:
        return
    folder = root / 'transcript-cache' / sha256(str(key).encode('utf-8')).hexdigest()[:32]
    shutil.rmtree(folder, ignore_errors=True)


def prune_stale_transcript_caches(app) -> None:
    root = getattr(app.state, 'data_dir', None)
    if root is None:
        return
    cache_root = root / 'transcript-cache'
    if not cache_root.is_dir():
        return
    cutoff = time.time() - TRANSCRIPT_CACHE_TTL_SECONDS
    for child in cache_root.iterdir():
        try:
            if child.is_dir() and child.stat().st_mtime < cutoff:
                shutil.rmtree(child, ignore_errors=True)
        except OSError:
            continue


def wav_duration_seconds(wav_path: Path) -> float:
    try:
        with wave.open(str(wav_path), 'rb') as wav:
            rate = wav.getframerate()
            return (wav.getnframes() / rate) if rate else 0.0
    except (wave.Error, EOFError, OSError):
        return 0.0


def split_wav_segments(audio_path: Path, folder: Path, segment_seconds: int = AUDIO_SEGMENT_SECONDS) -> list[Path]:
    segments: list[Path] = []
    with wave.open(str(audio_path), 'rb') as wav:
        params = wav.getparams()
        rate = wav.getframerate()
        total_frames = wav.getnframes()
        if not rate or not total_frames:
            return [audio_path]
        frames_per_seg = max(rate * 10, int(rate * segment_seconds))
        idx = 0
        while True:
            frames = wav.readframes(frames_per_seg)
            if not frames:
                break
            chunk_path = folder / f'chunk-{idx:03d}.wav'
            if not (chunk_path.is_file() and chunk_path.stat().st_size > 44):
                tmp_path = folder / f'chunk-{idx:03d}.{uuid4().hex[:6]}.tmp'
                with wave.open(str(tmp_path), 'wb') as out:
                    out.setparams(params)
                    out.writeframes(frames)
                os.replace(tmp_path, chunk_path)
            segments.append(chunk_path)
            idx += 1
    return segments or [audio_path]


def _parse_content_range_total(header_value: str, expected_start: int) -> int | None:
    match = re.fullmatch(r'bytes\s+(\d+)-(\d+)/(\d+|\*)', (header_value or '').strip(), flags=re.IGNORECASE)
    if not match or int(match.group(1)) != expected_start:
        return None
    return int(match.group(3)) if match.group(3).isdigit() else 0


def _cdn_headers(platform: str | None = None, offset: int = 0) -> dict[str, str]:
    headers = {
        'Accept-Encoding': 'identity',
        'User-Agent': CDN_USER_AGENT,
    }
    referer = PLATFORM_REFERERS.get(platform or '')
    if referer:
        headers['Referer'] = referer
    if offset > 0:
        headers['Range'] = f'bytes={offset}-'
    return headers


def _is_mock_http_client(http) -> bool:
    transport = getattr(http, '_transport', None)
    return isinstance(transport, httpx.MockTransport)


def stream_platform_audio(url: str, target, platform: str | None, progress=None):
    """Extract only the 16kHz mono audio track directly via FFmpeg from an allowlisted HTTPS CDN URL.

    Solves long high-bitrate videos (e.g., 8–20 min 1080p MP4 > 120MB) without storing giant video files.
    """
    if not platform:
        raise IntegrationError('缺少平台信息，无法直连提取音轨')
    safe_url = media_url(url, platform, allow_http_upgrade=False)
    if not safe_url:
        raise IntegrationError('平台视频地址不符合安全域名规范，无法直连提取音轨')
    ffmpeg = ffmpeg_executable()
    if not ffmpeg:
        raise HTTPException(409, '长视频直连音轨提取需要本机安装 FFmpeg，请联系管理员或手工补录逐字稿')
    target_path = Path(target)
    target_path.unlink(missing_ok=True)
    header_lines = [f'User-Agent: {CDN_USER_AGENT}']
    if referer := PLATFORM_REFERERS.get(platform):
        header_lines.append(f'Referer: {referer}')
    header_blob = '\r\n'.join(header_lines) + '\r\n'
    if progress:
        progress(28, '视频较大，正在直连流式提取纯音轨')
    base_cmd = [
        ffmpeg, '-y', '-hide_banner', '-loglevel', 'error', '-nostdin',
        '-protocol_whitelist', 'http,https,httpproxy,tls,tcp,file,crypto',
        '-reconnect', '1', '-reconnect_streamed', '1', '-reconnect_delay_max', '5',
        '-rw_timeout', '30000000',
        '-headers', header_blob,
        '-threads', '1', '-i', safe_url,
        '-vn', '-sn', '-dn', '-ac', '1', '-ar', '16000',
        '-c:a', 'pcm_s16le', '-t', str(MAX_AUDIO_SECONDS + 1), str(target_path),
    ]
    ff_env = dict(os.environ)
    from ..net_proxy import system_proxy_url
    loopback_proxy = system_proxy_url(safe_url)
    if loopback_proxy:
        ff_env['http_proxy'] = loopback_proxy
        ff_env['https_proxy'] = loopback_proxy
    try:
        proc = subprocess.run(
            base_cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            env=ff_env,
            timeout=STREAM_AUDIO_TIMEOUT_SECONDS,
            check=True,
        )
    except subprocess.TimeoutExpired:
        target_path.unlink(missing_ok=True)
        raise RetryableTranscriptError('长视频直连音轨提取超时，将自动重试提取') from None
    except subprocess.CalledProcessError as exc:
        err_tail = (exc.stderr or b'').decode('utf-8', errors='replace').strip()[-400:]
        LOGGER.warning('stream_platform_audio failed (rc=%s): %s', exc.returncode, err_tail)
        target_path.unlink(missing_ok=True)
        raise IntegrationError('直连流式提取视频音轨失败，请重试或手工补录逐字稿') from None
    except OSError:
        target_path.unlink(missing_ok=True)
        raise IntegrationError('直连流式提取视频音轨失败，请重试或手工补录逐字稿') from None
    try:
        with wave.open(str(target_path), 'rb') as wav:
            if wav.getnframes() > 16_000 * MAX_AUDIO_SECONDS:
                target_path.unlink(missing_ok=True)
                raise HTTPException(422, SUPPORTED_AUDIO_ERROR)
            if not wav.getnframes():
                target_path.unlink(missing_ok=True)
                raise IntegrationError('视频没有可转写的音轨，请手工补充逐字稿')
    except HTTPException:
        raise
    except (OSError, wave.Error, EOFError):
        target_path.unlink(missing_ok=True)
        raise IntegrationError('直连提取的音轨不完整，请重试或手工补录逐字稿') from None
    if progress:
        progress(52, '已完成长视频音轨流式提取')
    return target_path


def download_media(
    http,
    url,
    path,
    started,
    progress,
    *,
    platform: str | None = None,
    transfer_seconds: int = MEDIA_TRANSFER_SECONDS,
    request_timeout: float = 20.0,
):
    # CDN requests carry no API credentials; only allowlisted HTTPS same-platform CDN redirects may be followed.
    # Supports HTTP Range checkpoint resume across transient mid-stream drops.
    path = Path(path)
    if path.is_file() and path.stat().st_size > 0:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    part_path = Path(str(path) + '.part')
    url_sig = sha256(url.encode('utf-8')).hexdigest()[:16]
    sig_path = Path(str(path) + '.url')
    if part_path.is_file():
        prev_sig = sig_path.read_text(encoding='utf-8').strip() if sig_path.is_file() else ''
        if prev_sig and prev_sig != url_sig:
            part_path.unlink(missing_ok=True)
    sig_path.write_text(url_sig, encoding='utf-8')

    reported = 15
    current_url = url
    redirects_used = 0
    attempt = 0
    while attempt < DOWNLOAD_RESUME_ATTEMPTS:
        offset = part_path.stat().st_size if part_path.is_file() else 0
        if offset > MAX_MEDIA_BYTES:
            part_path.unlink(missing_ok=True)
            raise MediaTooLarge()
        headers = _cdn_headers(platform, offset)
        try:
            with http.stream('GET', current_url, headers=headers, timeout=request_timeout) as response:
                if response.status_code in (301, 302, 303, 307, 308):
                    loc = (response.headers.get('location') or response.headers.get('Location') or '').strip()
                    safe_next = media_url(loc, platform, allow_http_upgrade=False) if (platform and loc) else None
                    if safe_next and redirects_used < 2:
                        current_url = safe_next
                        redirects_used += 1
                        continue
                    raise IntegrationError('平台视频暂时无法读取，请核对原视频或手工补充逐字稿')
                if response.status_code == 416 and offset > 0:
                    part_path.unlink(missing_ok=True)
                    attempt += 1
                    continue
                resumed = response.status_code == 206 and offset > 0
                if response.status_code not in (200, 206):
                    raise IntegrationError('平台视频暂时无法读取，请核对原视频或手工补充逐字稿')
                media_type = response.headers.get('content-type', '').partition(';')[0].lower()
                if not (media_type.startswith(('audio/', 'video/')) or media_type == 'application/octet-stream'):
                    raise IntegrationError('平台视频暂时无法读取，请核对原视频或手工补充逐字稿')
                if response.headers.get('content-encoding', 'identity').lower() != 'identity':
                    raise IntegrationError('平台返回了无法读取的视频编码，请手工补充逐字稿')

                if resumed:
                    range_total = _parse_content_range_total(response.headers.get('content-range', ''), offset)
                    if range_total is None:
                        part_path.unlink(missing_ok=True)
                        attempt += 1
                        continue
                    expected = range_total
                    if expected > MAX_MEDIA_BYTES:
                        part_path.unlink(missing_ok=True)
                        raise MediaTooLarge()
                    total = offset
                    mode = 'ab'
                    stage_label = '断点续传视频'
                else:
                    length = response.headers.get('content-length', '')
                    expected = int(length) if length.isdigit() else 0
                    if expected > MAX_MEDIA_BYTES:
                        part_path.unlink(missing_ok=True)
                        raise MediaTooLarge()
                    total = 0
                    mode = 'wb'
                    stage_label = '下载视频'

                with part_path.open(mode) as stream:
                    for chunk in response.iter_bytes():
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > MAX_MEDIA_BYTES:
                            part_path.unlink(missing_ok=True)
                            raise MediaTooLarge()
                        if time.monotonic() - started > transfer_seconds:
                            raise RetryableTranscriptError('视频下载超时，已保留断点，将自动续传提取')
                        stream.write(chunk)
                        stream.flush()
                        if expected:
                            percent = 15 + min(23, total * 23 // expected)
                            if percent >= reported + 4:
                                progress(percent, stage_label)
                                reported = percent
                if not total:
                    part_path.unlink(missing_ok=True)
                    raise IntegrationError('平台返回的视频为空，请手工补充逐字稿')
                if expected and total < expected:
                    if attempt < DOWNLOAD_RESUME_ATTEMPTS - 1 and (time.monotonic() - started) < transfer_seconds:
                        attempt += 1
                        continue
                    raise RetryableTranscriptError('视频下载不完整，已保留断点，将自动续传提取')
                os.replace(part_path, path)
                sig_path.unlink(missing_ok=True)
                return
        except httpx.HTTPError:
            partial_bytes = part_path.stat().st_size if part_path.is_file() else 0
            if partial_bytes > 0 and attempt < DOWNLOAD_RESUME_ATTEMPTS - 1 and (time.monotonic() - started) < transfer_seconds:
                progress(reported, '网络波动，正在断点续传视频')
                attempt += 1
                continue
            if partial_bytes > 0:
                raise RetryableTranscriptError('视频下载中断，已保留断点，将自动续传提取') from None
            raise


def read_platform_audio(
    http,
    urls,
    media,
    target,
    progress,
    *,
    platform: str | None = None,
    transfer_seconds: int = MEDIA_TRANSFER_SECONDS,
    request_timeout: float = 20.0,
):
    started = time.monotonic()
    size_failure = audio_failure = retryable_failure = None
    oversized_urls: list[str] = []
    retryable_stream_urls: list[str] = []
    total_urls = len(urls)
    for index, url in enumerate(urls):
        if time.monotonic() - started > transfer_seconds:
            break
        stage_label = f'切换备用线路下载（{index + 1}/{total_urls}）' if index else '下载视频'
        progress(15, stage_label)
        try:
            download_media(
                http,
                url,
                media,
                started,
                progress,
                platform=platform,
                transfer_seconds=transfer_seconds,
                request_timeout=request_timeout,
            )
        except MediaTooLarge as error:
            size_failure = error
            oversized_urls.append(url)
            continue
        except RetryableTranscriptError as error:
            retryable_failure = error
            retryable_stream_urls.append(url)
            continue
        except (IntegrationError, httpx.HTTPError):
            continue
        progress(42, '提取音轨')
        try:
            return audio_file(media, target)
        except IntegrationError as error:
            audio_failure = error
            Path(target).unlink(missing_ok=True)
            Path(media).unlink(missing_ok=True)
            Path(str(media) + '.part').unlink(missing_ok=True)
            Path(str(media) + '.url').unlink(missing_ok=True)
    # Phase 2: Direct FFmpeg audio-only HTTPS streaming fallback for oversized (>120MB)
    # OR slow/timed-out long videos where downloading the full MP4 timed out.
    stream_candidates = list(dict.fromkeys([*oversized_urls, *retryable_stream_urls]))
    if stream_candidates and platform and not _is_mock_http_client(http) and ffmpeg_executable():
        for idx, url in enumerate(stream_candidates[:3]):
            progress(26, f'长视频下载较慢或超限，切换直连音轨流式提取（{idx + 1}/{min(3, len(stream_candidates))}）')
            try:
                return stream_platform_audio(url, target, platform, progress=progress)
            except RetryableTranscriptError as error:
                retryable_failure = error
                continue
            except HTTPException:
                raise
            except IntegrationError as error:
                audio_failure = error
                continue
    if audio_failure:
        raise audio_failure
    if size_failure:
        raise size_failure
    if retryable_failure:
        raise retryable_failure
    raise IntegrationError('平台视频暂时无法读取，请核对原视频或手工补充逐字稿')


def ffmpeg_executable() -> str | None:
    found = shutil.which('ffmpeg')
    if found and os.access(found, os.X_OK):
        return found
    try:
        import imageio_ffmpeg
        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and Path(exe).is_file() and os.access(exe, os.X_OK):
            return exe
    except Exception:
        pass
    return None


def pyav_available() -> bool:
    try:
        from scripts.pyav_media import pyav_available as _pyav_ok
        return _pyav_ok()
    except Exception:
        return False


def audio_file(source, target):
    try:
        with wave.open(str(source), 'rb') as wav:
            if wav.getframerate() == 16_000 and wav.getnchannels() == 1 and wav.getsampwidth() == 2:
                if wav.getnframes() > 16_000 * MAX_AUDIO_SECONDS:
                    raise HTTPException(422, SUPPORTED_AUDIO_ERROR)
                return source
    except (wave.Error, EOFError):
        pass
    ffmpeg = ffmpeg_executable()
    if not ffmpeg and not pyav_available():
        raise HTTPException(409, '音轨提取需要本机安装 FFmpeg 或 PyAV，请联系管理员或手工补充逐字稿')
    try:
        # Remove any stale incomplete output file from an interrupted prior run and force overwrite (-y).
        Path(target).unlink(missing_ok=True)
        extracted = False
        if ffmpeg:
            whitelist = 'mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,mp3,wav,ogg,aac,flac,m4v,flv,mpegts,mpeg,asf,opus'
            attempts = (
                [ffmpeg, '-y', '-hide_banner', '-loglevel', 'error', '-nostdin', '-protocol_whitelist', 'file',
                 '-format_whitelist', whitelist,
                 '-threads', '1', '-i', str(source), '-map', '0:a:0', '-ac', '1', '-ar', '16000',
                 '-c:a', 'pcm_s16le', '-t', str(MAX_AUDIO_SECONDS + 1), str(target)],
                [ffmpeg, '-y', '-hide_banner', '-loglevel', 'error', '-nostdin', '-protocol_whitelist', 'file',
                 '-threads', '1', '-i', str(source), '-vn', '-sn', '-dn', '-ac', '1', '-ar', '16000',
                 '-c:a', 'pcm_s16le', '-t', str(MAX_AUDIO_SECONDS + 1), str(target)],
            )
            last_err: Exception | None = None
            for cmd in attempts:
                try:
                    Path(target).unlink(missing_ok=True)
                    subprocess.run(
                        cmd,
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                        timeout=180, check=True,
                    )
                    if Path(target).is_file() and Path(target).stat().st_size > 44:
                        extracted = True
                        break
                except subprocess.CalledProcessError as exc:
                    err_tail = (exc.stderr or b'').decode('utf-8', errors='replace').strip()[-400:]
                    LOGGER.warning('audio_file ffmpeg failed (rc=%s): %s', exc.returncode, err_tail)
                    last_err = exc
                except (OSError, subprocess.SubprocessError) as exc:
                    last_err = exc
            if not extracted and pyav_available():
                try:
                    Path(target).unlink(missing_ok=True)
                    from scripts.pyav_media import convert_audio_to_wav
                    convert_audio_to_wav(source, target, sample_rate=16000, channels=1, max_seconds=MAX_AUDIO_SECONDS + 1)
                    extracted = Path(target).is_file() and Path(target).stat().st_size > 44
                except Exception as exc:
                    last_err = exc
            if not extracted and last_err is not None:
                raise last_err
        else:
            from scripts.pyav_media import convert_audio_to_wav
            convert_audio_to_wav(source, target, sample_rate=16000, channels=1, max_seconds=MAX_AUDIO_SECONDS + 1)
        with wave.open(str(target), 'rb') as wav:
            if wav.getnframes() > 16_000 * MAX_AUDIO_SECONDS:
                raise HTTPException(422, SUPPORTED_AUDIO_ERROR)
            if not wav.getnframes():
                raise IntegrationError('视频没有可转写的音轨，请手工补充逐字稿')
    except HTTPException:
        raise
    except (OSError, subprocess.SubprocessError, wave.Error, EOFError, ValueError):
        raise IntegrationError('无法读取视频音轨，可能已加密或没有声音，请手工补充逐字稿') from None
    return target


def local_whisper():
    prefer_cli = os.environ.get('WHISPER_PREFER_CLI', '').strip() == '1'
    if (
        not prefer_cli
        and os.environ.get('WHISPER_DISABLE_FASTER', '').strip() != '1'
        and importlib.util.find_spec('faster_whisper')
    ):
        model_name = os.environ.get('FASTER_WHISPER_MODEL', 'small').strip() or 'small'
        return 'faster-whisper', model_name
    user_dir = Path.home()
    env_bin = os.environ.get('WHISPER_BIN', '').strip()
    binary_candidates = [
        Path(env_bin) if env_bin else None,
        Path(found) if (found := shutil.which('whisper')) else None,
        user_dir / '.local' / 'bin' / 'whisper',
        Path('/opt/acquisition-space/tools/whisper/bin/whisper'),
        Path('/usr/local/bin/whisper'),
    ]
    binary = next((p for p in binary_candidates if p and p.is_file() and os.access(p, os.X_OK)), None)
    if binary:
        env_model = os.environ.get('WHISPER_MODEL_PATH', '').strip()
        cache_dir = Path(os.environ.get('XDG_CACHE_HOME') or user_dir / '.cache') / 'whisper'
        model_candidates = [Path(env_model)] if env_model else []
        for fname in ('large-v3-turbo.pt', 'medium.pt', 'small.pt', 'base.pt'):
            model_candidates.extend([
                cache_dir / fname,
                Path('/var/lib/acquisition-space/whisper') / fname,
                Path('/opt/acquisition-space/tools/whisper') / fname,
            ])
        model = next((p for p in model_candidates if p and p.is_file()), None)
        if model:
            return binary, model
    if os.environ.get('WHISPER_DISABLE_FASTER', '').strip() != '1' and importlib.util.find_spec('faster_whisper'):
        model_name = os.environ.get('FASTER_WHISPER_MODEL', 'small').strip() or 'small'
        return 'faster-whisper', model_name
    return None


def faster_whisper_model_dir(model_name: str, model_dir: Path | None = None) -> Path:
    if model_dir is not None:
        base = Path(model_dir)
    elif env_dir := os.environ.get('WHISPER_MODEL_DIR', '').strip():
        base = Path(env_dir)
    else:
        base = Path(os.environ.get('XDG_CACHE_HOME') or Path.home() / '.cache') / 'whisper'
    return base / f'faster-whisper-{model_name}'


def ensure_faster_whisper_model(model_name: str, model_dir: Path | None = None, stage_progress=None) -> Path:
    target_dir = faster_whisper_model_dir(model_name, model_dir)
    if all((target_dir / name).is_file() and (target_dir / name).stat().st_size >= min_bytes
           for name, min_bytes in FASTER_WHISPER_FILES):
        return target_dir
    target_dir.mkdir(parents=True, exist_ok=True)
    from ..net_proxy import system_proxy_url
    for name, min_bytes in FASTER_WHISPER_FILES:
        dest = target_dir / name
        if dest.is_file() and dest.stat().st_size >= min_bytes:
            continue
        last_error = None
        downloaded_ok = False
        for template in FASTER_WHISPER_MIRRORS:
            url = template.format(model=model_name, filename=name)
            part = target_dir / f'{name}.{uuid4().hex}.part'
            try:
                with httpx.Client(
                    follow_redirects=True,
                    proxy=system_proxy_url(url),
                    timeout=httpx.Timeout(300.0, connect=20.0),
                    trust_env=False,
                ) as http:
                    with http.stream('GET', url) as resp:
                        if resp.status_code != 200:
                            last_error = f'HTTP {resp.status_code}'
                            continue
                        total = int(resp.headers.get('content-length') or 0)
                        received = 0
                        last_reported = -1
                        if stage_progress and name == 'model.bin':
                            stage_progress(60, '首次下载本机 Whisper 模型')
                        with part.open('wb') as out:
                            for chunk in resp.iter_bytes(262_144):
                                if not chunk:
                                    continue
                                out.write(chunk)
                                received += len(chunk)
                                if stage_progress and name == 'model.bin' and total > 0:
                                    pct = min(100, int(received * 100 / total))
                                    if pct - last_reported >= 5 or pct == 100:
                                        last_reported = pct
                                        stage_progress(60 + pct * 12 // 100, f'首次下载本机 Whisper 模型（{pct}%）')
                if part.stat().st_size < min_bytes:
                    last_error = f'文件大小异常（{part.stat().st_size}B）'
                    part.unlink(missing_ok=True)
                    continue
                os.replace(part, dest)
                downloaded_ok = True
                break
            except HTTPException:
                part.unlink(missing_ok=True)
                raise
            except Exception as exc:
                part.unlink(missing_ok=True)
                last_error = f'{type(exc).__name__}: {exc}'
                LOGGER.warning('Failed downloading %s from %s: %s', name, url, last_error)
        if not downloaded_ok:
            raise RetryableTranscriptError(f'本机 Whisper 模型下载失败（{name}：{last_error or "网络异常"}），等待自动重试')
    return target_dir


def _faster_whisper_threads() -> int:
    raw = os.environ.get('FASTER_WHISPER_THREADS', '').strip()
    if raw.isdigit():
        return max(1, min(4, int(raw)))
    # Leave CPU headroom for uvicorn HTTP requests so transcription never starves the web server.
    return max(1, min(2, (os.cpu_count() or 2) - 1))


def _faster_whisper_beam_size() -> int:
    raw = os.environ.get('FASTER_WHISPER_BEAM_SIZE', '').strip()
    if raw.isdigit():
        return max(1, min(5, int(raw)))
    return 3


def _transcribe_faster_whisper(
    model_name,
    audio,
    folder,
    progress,
    *,
    language=None,
    model_dir=None,
    stage_progress=None,
):
    resolved_dir = ensure_faster_whisper_model(model_name, model_dir=model_dir, stage_progress=stage_progress)
    timeout = local_asr_timeout(audio)
    threads = _faster_whisper_threads()
    beam_size = _faster_whisper_beam_size()
    out_txt = Path(folder) / (Path(audio).stem + '.faster.txt')
    stderr_path = Path(folder) / 'faster-whisper-progress.log'
    command = [
        sys.executable,
        str(FASTER_WHISPER_WORKER),
        '--model-dir', str(resolved_dir),
        '--audio', str(audio),
        '--output', str(out_txt),
        '--threads', str(threads),
        '--beam-size', str(beam_size),
    ]
    if language:
        command.extend(['--language', str(language)])

    env = dict(os.environ)
    t_str = str(threads)
    env.update({
        'OMP_NUM_THREADS': t_str,
        'OPENBLAS_NUM_THREADS': t_str,
        'MKL_NUM_THREADS': t_str,
        'NUMEXPR_NUM_THREADS': t_str,
        'VECLIB_MAXIMUM_THREADS': t_str,
        'CT2_VERBOSE': '0',
        'FASTER_WHISPER_INITIAL_PROMPT': INSURANCE_ASR_INITIAL_PROMPT,
    })

    if stage_progress:
        stage_progress(62, '启动隔离语音转写进程')

    with stderr_path.open('wb') as writer, stderr_path.open('rb') as reader:
        process = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=writer,
            env=env,
        )
        try:
            deadline = time.monotonic() + timeout
            unfinished = b''
            last_percent = -1
            while True:
                return_code = process.poll()
                raw_chunk = reader.read()
                if raw_chunk or (return_code is not None and unfinished):
                    combined = unfinished + (raw_chunk or b'')
                    lines = re.split(rb'[\r\n]', combined)
                    if return_code is not None:
                        pending_lines = lines
                        unfinished = b''
                    else:
                        pending_lines = lines[:-1]
                        unfinished = lines[-1]
                    for line in pending_lines:
                        text_line = line.decode('utf-8', errors='replace').strip()
                        if text_line.startswith('STAGE:'):
                            parts = text_line.split(':', 2)
                            if len(parts) == 3 and parts[1].isdigit() and stage_progress:
                                stage_progress(62 + min(11, int(parts[1]) * 11 // 100), parts[2])
                        elif text_line.startswith('PROGRESS:'):
                            pct_str = text_line.partition(':')[2].strip()
                            if pct_str.isdigit():
                                pct = max(0, min(100, int(pct_str)))
                                if pct > last_percent:
                                    last_percent = pct
                                    progress(pct)
                if return_code is not None:
                    if return_code < 0:
                        sig_num = -return_code
                        LOGGER.warning('faster-whisper subprocess killed by signal %s (likely OOM or native crash)', sig_num)
                        raise RetryableTranscriptError(f'本机语音转写进程因资源不足中止（信号 {sig_num}），将自动重试提取')
                    if return_code > 0:
                        tail = ''
                        try:
                            tail = stderr_path.read_text(encoding='utf-8', errors='replace').strip().splitlines()[-1][:200]
                        except Exception:
                            tail = ''
                        LOGGER.warning('faster-whisper subprocess exited with %s: %s', return_code, tail)
                        raise IntegrationError('本机 Whisper 转写失败，请手工补充逐字稿')
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(command, timeout)
                try:
                    process.wait(timeout=min(remaining, 0.2))
                except subprocess.TimeoutExpired:
                    pass
        except subprocess.TimeoutExpired:
            LOGGER.warning('faster-whisper subprocess timed out after %ss for %s', timeout, audio)
            raise RetryableTranscriptError('视频较长，本机语音转写超时，将自动重试提取') from None
        finally:
            if process.poll() is None:
                process.kill()
            process.wait()

    if not out_txt.is_file():
        raise IntegrationError('本机 Whisper 转写未生成结果，请手工补充逐字稿')
    return transcript_text(out_txt.read_text(encoding='utf-8'))


def transcript_text(value):
    value = value.strip() if isinstance(value, str) else ''
    if not value:
        raise IntegrationError('语音转写没有返回可用文字，请手工补充逐字稿')
    if len(value) > MAX_TEXT_CHARS:
        raise IntegrationError('转写内容超过 20,000 字，请手工分段补充逐字稿')
    return value


def local_asr_timeout(audio):
    try:
        with wave.open(str(audio), 'rb') as wav:
            seconds = min(MAX_AUDIO_SECONDS, wav.getnframes() / wav.getframerate())
    except (wave.Error, EOFError):
        return MIN_LOCAL_ASR_TIMEOUT
    return min(MAX_LOCAL_ASR_TIMEOUT, max(MIN_LOCAL_ASR_TIMEOUT, ceil(seconds * 1.2)))


def transcribe_locally(
    spec,
    audio,
    folder,
    progress,
    *,
    language=None,
    model_dir=None,
    stage_progress=None,
    lock_dir=None,
    lock_timeout=180.0,
):
    from scripts.whisper_lock import WhisperLockTimeout, acquire_whisper_lock

    if not LOCAL_ASR.acquire(timeout=3):
        raise RetryableTranscriptError('本机正在转写另一条视频，等待自动重试')
    binary, model = spec
    try:
        def _notify_wait():
            if stage_progress:
                stage_progress(61, '等待本机 Whisper 语音通道释放')

        try:
            whisper_guard = acquire_whisper_lock(
                data_dir=lock_dir,
                timeout=lock_timeout,
                on_wait=_notify_wait,
            )
            whisper_guard.__enter__()
        except WhisperLockTimeout:
            raise RetryableTranscriptError('本机 Whisper 正在执行视频对齐或另一条转写，等待自动重试') from None

        try:
            if binary == 'faster-whisper':
                try:
                    return _transcribe_faster_whisper(
                        model, audio, folder, progress, language=language, model_dir=model_dir, stage_progress=stage_progress,
                    )
                except (HTTPException, IntegrationError):
                    raise
                except (OSError, subprocess.SubprocessError, UnicodeError, RuntimeError, ValueError) as exc:
                    LOGGER.warning('faster-whisper transcription failed (%s: %s)', type(exc).__name__, exc)
                    raise IntegrationError('本机 Whisper 转写失败，请手工补充逐字稿') from None
            timeout = local_asr_timeout(audio)
            command = [str(binary), str(audio), '--model', str(model), '--device', 'cpu',
                       '--output_dir', str(folder), '--output_format', 'txt', '--task', 'transcribe',
                       '--fp16', 'False', '--verbose', 'False', '--threads', '4',
                       '--temperature', '0', '--temperature_increment_on_fallback', 'None']
            command.extend(['--initial_prompt', INSURANCE_ASR_INITIAL_PROMPT])
            if language:
                command.extend(['--language', language, '--condition_on_previous_text', 'False'])
            stderr_path = folder / 'whisper-progress.log'
            with stderr_path.open('wb') as writer, stderr_path.open('rb') as reader:
                process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=writer)
                try:
                    deadline = time.monotonic() + timeout
                    unfinished = b''
                    last_percent = -1
                    while True:
                        return_code = process.poll()
                        # Whisper writes tqdm progress lines separated by carriage returns.
                        lines = re.split(rb'[\r\n]', unfinished + reader.read())
                        unfinished = lines[-1]
                        for line in lines:
                            if match := re.match(rb'[ \t]*(\d{1,3})%\|', line):
                                percent = int(match.group(1))
                                if last_percent < percent <= 100:
                                    progress(percent)
                                    last_percent = percent
                        if return_code is not None:
                            if return_code:
                                raise subprocess.CalledProcessError(return_code, command)
                            break
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise subprocess.TimeoutExpired(command, timeout)
                        try:
                            process.wait(timeout=min(remaining, 0.1))
                        except subprocess.TimeoutExpired:
                            pass
                finally:
                    if process.poll() is None:
                        process.kill()
                    process.wait()
            return transcript_text((folder / (audio.stem + '.txt')).read_text(encoding='utf-8'))
        finally:
            whisper_guard.__exit__(None, None, None)
    except (OSError, subprocess.SubprocessError, UnicodeError):
        raise IntegrationError('本机 Whisper 转写失败，请手工补充逐字稿') from None
    finally:
        LOCAL_ASR.release()


def transcribe_remotely(http, app, settings, audio):
    url = settings['base_url'].rstrip('/') + '/audio/transcriptions'
    key = app.state.secrets.decrypt(settings['api_key_encrypted'])
    with wave.open(str(audio), 'rb') as wav:
        chunk_frames = wav.getframerate() * MAX_CLOUD_AUDIO_SECONDS
        if wav.getnframes() <= chunk_frames:
            return transcript_text(request_cloud_asr(http, url, key, settings['model'], audio))
        chunks = []
        while frames := wav.readframes(chunk_frames):
            part = audio.with_name(f'cloud-part-{len(chunks) + 1}.wav')
            with wave.open(str(part), 'wb') as output:
                output.setparams(wav.getparams())
                output.writeframes(frames)
            chunks.append(request_cloud_asr(http, url, key, settings['model'], part))
        return transcript_text('\n'.join(chunk for chunk in chunks if chunk))


def request_cloud_asr(http, url, key, model, audio):
    import time as _time
    from ..credits import record_provider_call
    started = _time.monotonic()
    status = 0
    try:
        with audio.open('rb') as stream:
            response = http.post(url, headers={'Authorization': 'Bearer ' + key},
                                 files={'file': ('original-audio.wav', stream, 'audio/wav')},
                                 data={
                                     'model': model,
                                     'response_format': 'json',
                                     'language': 'zh',
                                     'prompt': INSURANCE_ASR_INITIAL_PROMPT[:480],
                                 },
                                 timeout=115)
        status = response.status_code
    finally:
        secs = 0.0
        try:
            with wave.open(str(audio), 'rb') as w:
                secs = round(w.getnframes() / float(w.getframerate() or 1), 2)
        except Exception:
            secs = 0.0
        record_provider_call(
            None,
            provider='cloud_asr',
            endpoint='/audio/transcriptions',
            model=str(model or ''),
            units=secs if secs > 0 else 1.0,
            unit_type='seconds' if secs > 0 else 'calls',
            http_status=status or 502,
            duration_ms=int((_time.monotonic() - started) * 1000),
            action_key='biz_transcript_extract',
        )
    if response.status_code != 200:
        if response.status_code == 404:
            raise IntegrationError('语音转写服务返回 HTTP 404；当前接口不支持 /audio/transcriptions，请管理员核对语音转写地址与模型或安装本机 Whisper')
        raise IntegrationError(f'语音转写服务返回 HTTP {response.status_code}；请检查模型是否支持音频转写')
    try:
        text = response.json().get('text')
    except (ValueError, AttributeError):
        raise IntegrationError('语音转写服务响应格式无效，请核对管理员配置') from None
    if not isinstance(text, str):
        raise IntegrationError('语音转写服务响应格式无效，请核对管理员配置')
    return text.strip()


def cached_material_media_urls(payload: dict | None) -> list[str]:
    if not isinstance(payload, dict):
        return []
    platform = payload.get('platform')
    if platform not in MEDIA_DOMAINS:
        return []
    raw_list = payload.get('media_urls')
    if not isinstance(raw_list, list):
        return []
    return list(dict.fromkeys(
        u for item in raw_list
        if (u := media_url(item, platform, allow_http_upgrade=True))
    ))[:6]


def checked_settings(db, whisper, *, require_collection: bool = True):
    row = db.get(Record, 'system-settings')
    settings = row.payload if row else {}
    collection = settings.get('collection') or {}
    if require_collection and (not collection.get('enabled') or not collection.get('api_key_encrypted')):
        raise HTTPException(409, '请管理员在系统设置启用并配置 TikHub')
    transcription = settings.get('transcription') or {}
    parsed = parsed_url(transcription.get('base_url'))
    remote = transcription if (parsed and parsed.scheme in ('https', 'http') and not parsed.query
                               and transcription.get('api_key_encrypted') and transcription.get('model')) else None
    if not whisper and not remote:
        raise HTTPException(409, '当前环境尚未就绪本机 Whisper 语音转写引擎，请联系管理员检查 Whisper 运行环境')
    return collection, remote


def transcript_link_budget_key(user_id, budget_date=None):
    day = budget_date or business_today()
    return f'tikhub-transcript-budget-{day}:{user_id}' if user_id else f'tikhub-transcript-budget-{day}'


def reserve_transcript_link_budget(db, settings, user_id=None, *, feature: str = '逐字稿媒体换链', api_path: str = 'transcript',
                                   target_id=None, target_label: str = ''):
    """Independent safety cap for transcript media-URL refresh fallback; never consumes or blocks on the 100-call search quota."""
    key = transcript_link_budget_key(user_id)
    ledger = db.get(Record, key)
    used = ledger.payload.get('calls', 0) if ledger else 0
    cap = max(TRANSCRIPT_LINK_DAILY_CAP, int((settings or {}).get('daily_budget') or 100) * 2)
    if used >= cap:
        raise HTTPException(429, f'今日视频直链刷新已达安全上限（{used}/{cap} 次），请明日再试或手工补充对标逐字稿')
    events = append_tikhub_event(
        ledger.payload if ledger else None,
        user_id=user_id,
        feature=feature,
        api_path=api_path,
        target_id=target_id,
        target_label=target_label,
        delta=1,
    )
    if ledger:
        ledger.payload = {'calls': used + 1, **({'user_id': user_id} if user_id else {}), 'events': events}
        ledger.updated_at = now()
    else:
        db.add(Record(id=key, kind='integration_budget', owner_id=user_id,
                      payload={'calls': 1, **({'user_id': user_id} if user_id else {}), 'events': events}))


def reserve_budget(db, settings, user_id=None, *, feature: str = '逐字稿提取', api_path: str = 'transcript',
                   target_id=None, target_label: str = ''):
    key = tikhub_budget_key(user_id)
    ledger = db.get(Record, key)
    used = ledger.payload.get('calls', 0) if ledger else 0
    if used >= int(settings.get('daily_budget') or 100):
        raise HTTPException(429, '当前账号今日采集调用预算已耗尽，可手工补充对标逐字稿')
    events = append_tikhub_event(
        ledger.payload if ledger else None,
        user_id=user_id,
        feature=feature,
        api_path=api_path,
        target_id=target_id,
        target_label=target_label,
        delta=1,
    )
    if ledger:
        ledger.payload = {'calls': used + 1, **({'user_id': user_id} if user_id else {}), 'events': events}
        ledger.updated_at = now()
    else:
        db.add(Record(id=key, kind='integration_budget', owner_id=user_id,
                      payload={'calls': 1, **({'user_id': user_id} if user_id else {}), 'events': events}))


def require_material(db, user, key, *, write=False):
    row = db.get(Record, key)
    if not row or row.kind != 'materials':
        raise HTTPException(404, '素材不存在')
    require_record(db, user, row, write=write)
    return row



def transcript_key(material_id, identity):
    return 'material-transcript-' + sha256(repr((material_id, identity)).encode()).hexdigest()


def manual_transcript_key(material_id):
    return 'material-transcript-manual-' + sha256(str(material_id).encode()).hexdigest()


def resolve_transcript_key(material_id, payload):
    identity = supported_identity(payload or {})
    return transcript_key(material_id, identity) if identity else manual_transcript_key(material_id)


def _clean_subtitle_text(raw: str) -> str:
    """Strip SRT/VTT sequence numbers and timestamp lines while keeping spoken content."""
    lines: list[str] = []
    for raw_line in (raw or '').replace('\r\n', '\n').replace('\r', '\n').splitlines():
        line = raw_line.strip()
        if not line or line.upper().startswith('WEBVTT') or re.fullmatch(r'\d+', line):
            continue
        if re.match(r'^\d{1,2}:\d{2}(?::\d{2})?[.,]\d{2,3}\s*-->\s*\d{1,2}:\d{2}(?::\d{2})?[.,]\d{2,3}', line):
            continue
        line = re.sub(r'<[^>]+>', '', line).strip()
        if line:
            lines.append(line)
    return '\n'.join(lines).strip()


def transcribe_uploaded_media_file(app, raw_bytes: bytes, filename: str, *, db=None) -> str:
    """Extract and transcribe a user-uploaded local video/audio file using the same chunked ASR pipeline."""
    from pathlib import PurePosixPath
    import tempfile

    ext = PurePosixPath(filename or 'upload.mp4').suffix.lower()
    if ext in MANUAL_TEXT_EXTENSIONS:
        try:
            decoded = raw_bytes.decode('utf-8-sig')
        except UnicodeDecodeError:
            decoded = raw_bytes.decode('gb18030', errors='replace')
        cleaned = _clean_subtitle_text(decoded) if ext in ('.srt', '.vtt') else decoded.strip()
        return transcript_text(cleaned)

    if ext not in MANUAL_MEDIA_EXTENSIONS:
        raise HTTPException(
            422,
            '支持上传音视频（MP4/MOV/WEBM/MKV/MP3/WAV/M4A/AAC/OGG/FLAC）或文本/字幕（TXT/MD/SRT/VTT）文件',
        )
    if len(raw_bytes) > MAX_MANUAL_UPLOAD_BYTES:
        raise HTTPException(422, '上传音视频文件不能超过 200 MB，建议先用剪映/格式工厂导出纯音频（MP3/M4A）后再上传')

    whisper = local_whisper()
    remote_cfg = None
    if db is not None:
        _, remote_cfg = checked_settings(db, whisper, require_collection=False)
    elif not whisper:
        with app.state.Session() as sdb:
            _, remote_cfg = checked_settings(sdb, whisper, require_collection=False)

    with tempfile.TemporaryDirectory(prefix='manual_transcript_') as tmp:
        folder = Path(tmp)
        media_in = folder / ('input' + ext)
        media_in.write_bytes(raw_bytes)
        audio_out = folder / 'audio.wav'
        audio = audio_file(media_in, audio_out)
        media_in.unlink(missing_ok=True)
        duration = wav_duration_seconds(audio)
        seg_seconds = AUDIO_SEGMENT_SECONDS if whisper else MAX_CLOUD_AUDIO_SECONDS
        seg_threshold = LONG_VIDEO_SEGMENT_THRESHOLD if whisper else MAX_CLOUD_AUDIO_SECONDS

        def _asr_one(http, audio_chunk: Path) -> str:
            if whisper:
                from scripts.whisper_lock import whisper_lock_dir
                try:
                    with whisper_lock_dir(app.state.data_dir):
                        if whisper[0] == 'faster-whisper':
                            return transcribe_locally(
                                whisper, audio_chunk, folder, lambda _: None,
                                model_dir=app.state.data_dir / 'whisper-models',
                            )
                        return transcribe_locally(whisper, audio_chunk, folder, lambda _: None)
                except IntegrationError:
                    if not remote_cfg:
                        raise
                    return transcribe_remotely(http, app, remote_cfg, audio_chunk)
            return transcribe_remotely(http, app, remote_cfg, audio_chunk)

        with client(app) as http:
            if duration > seg_threshold:
                chunks = split_wav_segments(audio, folder, seg_seconds)
                parts: list[str] = []
                for chunk_path in chunks:
                    try:
                        piece = _asr_one(http, chunk_path)
                    except IntegrationError as exc:
                        if '没有返回可用文字' in str(exc):
                            piece = ''
                        else:
                            raise
                    if piece.strip():
                        parts.append(piece.strip())
                return transcript_text(apply_asr_glossary_fixes('\n'.join(parts))[0])
            return apply_asr_glossary_fixes(_asr_one(http, audio))[0]


def supported_identity(payload):
    if (number(payload.get('duration')) or 0) > MAX_AUDIO_SECONDS:
        return None
    return video_identity(payload)


def transcript_states(db):
    return {
        row.id: {**row.payload, '_updated_at': row.updated_at}
        for row in db.scalars(select(Record).where(Record.kind == 'material_transcript'))
    }


def _is_model_proofread_ready(app) -> bool:
    if os.environ.get('ACQUISITION_DISABLE_ASR_PROOFREAD', '').strip() == '1':
        return False
    try:
        model_cfg = integration_config(app, 'model')
    except Exception:
        return False
    return bool(
        isinstance(model_cfg, dict)
        and model_cfg.get('enabled')
        and model_cfg.get('api_key_encrypted')
        and model_cfg.get('base_url')
        and model_cfg.get('model')
    )


def progress_view(payload, *, include_text=False, include_feishu=True, model_ready=False):
    status = payload.get('status', 'completed' if payload.get('text') else 'idle')
    retries = int(payload.get('retries') or 0)
    if status == 'running' and payload.get('lease_until', 0) <= time.time():
        if retries < MAX_RETRIES:
            status = 'queued'
            payload = {
                **payload,
                'progress': 0,
                'stage': f'转写中断，等待自动重试（{retries + 1}/{MAX_RETRIES}）',
                'error': None,
            }
        else:
            status = 'failed'
            payload = {**payload, 'stage': f'转写已中断（已重试 {retries} 次）', 'error': '转写任务已中断，请重试提取'}
    result = {
        'status': status,
        'progress': payload.get('progress', 100 if status == 'completed' else 0),
        'stage': payload.get('stage', '逐字稿已保存' if status == 'completed' else '等待提取'),
        'retries': retries,
        'max_retries': MAX_RETRIES,
    }
    if status == 'failed' and payload.get('error'):
        result['error'] = payload['error']
    if payload.get('sync_completed_at'):
        result['sync_completed_at'] = payload['sync_completed_at']
    if payload.get('_updated_at'):
        result['updated_at'] = payload['_updated_at']
    if status == 'completed':
        result['has_text'] = bool(payload.get('text'))
        result['proofread'] = bool(payload.get('proofread'))
        result['proofread_changed'] = bool(payload.get('proofread_changed'))
        result['model_proofread_available'] = bool(model_ready)
        if include_feishu:
            feishu = payload.get('feishu', {'status': 'skipped', 'message': '本地逐字稿已保存，待同步'})
            if feishu['status'] == 'pending' and payload.get('sync_token') and payload.get('sync_until', 0) <= time.time():
                feishu = {'status': 'pending', 'message': '等待恢复逐字稿同步'}
            result['feishu'] = feishu
        if include_text:
            cleaned_display, _ = apply_asr_glossary_fixes(str(payload.get('text') or ''))
            result.update(text=cleaned_display, cached=True)
    return result


def enqueue_transcript(db, material, user_id, *, retry=False):
    identity = supported_identity(material.payload)
    if not identity:
        return None
    key = transcript_key(material.id, identity)
    row = db.get(Record, key)
    if row and (not retry or progress_view(row.payload)['status'] in ('queued', 'running', 'completed')):
        return row
    payload = {'material_id': material.id, 'status': 'queued', 'progress': 0, 'stage': '已排队'}
    if row:
        row.payload, row.owner_id, row.updated_at = payload, user_id, now()
    else:
        row = Record(id=key, kind='material_transcript', ip_id=material.ip_id, owner_id=user_id, payload=payload)
        db.add(row)
    return row


def authorized_material(db, user_id, material_id, key):
    user, material = db.get(User, user_id), db.get(Record, material_id)
    if (not user or not user.active or not has_feature(db, user, 'materials')
            or not material or material.kind != 'materials' or not can_record(db, user, material, write=True)):
        raise HTTPException(403, '素材权限已变更，转写已停止')
    identity = supported_identity(material.payload)
    if not identity or transcript_key(material.id, identity) != key:
        raise HTTPException(409, '素材来源已变更，请重新提取逐字稿')
    return user, material, identity


def prepare_transcript(db, row, *, app=None):
    _, material, _ = authorized_material(db, row.owner_id, row.payload['material_id'], row.id)
    whisper = local_whisper()
    resuming_checkpoint = has_resumable_audio_checkpoint(app, row.id)
    has_saved_urls = bool(cached_material_media_urls(material.payload))
    # Do not tie transcript extraction/retry to the 100-call collection search quota.
    # Local Whisper + cached checkpoint/media_urls run with 0 TikHub calls; TikHub detail fallback
    # is only invoked lazily inside execute_transcript if no local/cached media works.
    collection, settings = checked_settings(db, whisper, require_collection=not (resuming_checkpoint or has_saved_urls))
    token = uuid4().hex
    stage = (
        '从断点恢复分段转写'
        if resuming_checkpoint
        else ('读取已缓存视频直链' if has_saved_urls else '读取视频来源')
    )
    row.payload = {
        **row.payload,
        'status': 'running',
        'stage': stage,
        'progress': max(int(row.payload.get('progress') or 0), 55) if resuming_checkpoint else 5,
        'token': token,
        'lease_until': time.time() + TRANSCRIPT_LEASE_SECONDS,
        'retry_at': 0,
        'error': None,
    }
    row.updated_at = now()
    return collection, settings, whisper, token


def record_failure(row, message, *, retryable=False):
    retries = int(row.payload.get('retries') or 0)
    payload = {**row.payload, 'status': 'failed',
               'stage': f'提取失败（已重试 {retries} 次）' if retries else '提取失败',
               'error': message, 'token': None, 'lease_until': 0, 'retry_at': 0}
    if retryable and retries < MAX_RETRIES:
        payload.update(status='queued', stage=f'等待自动重试提取（{retries + 1}/{MAX_RETRIES}）',
                       progress=0, retries=retries + 1, retry_at=time.time() + uniform(5, 10),
                       error=None, last_error=message)
    row.payload = payload
    row.updated_at = now()


def requeue_unsynced_transcripts(db, material_ids):
    if not material_ids:
        return 0
    wanted = set(material_ids)
    updated = 0
    current_ts = now()
    for row in db.scalars(select(Record).where(Record.kind == 'material_transcript')):
        payload = row.payload or {}
        if payload.get('material_id') not in wanted or payload.get('status') != 'completed' or not payload.get('text'):
            continue
        feishu_state = payload.get('feishu') or {}
        if feishu_state.get('status') in ('failed', 'skipped', None, ''):
            row.payload = {
                **payload,
                'feishu': {'status': 'pending', 'message': '等待同步逐字稿'},
                'sync_token': None,
                'sync_until': 0,
                'sync_retry_at': 0,
                'sync_retries': 0,
            }
            row.updated_at = current_ts
            updated += 1
    return updated


def sync_transcript(app, key, user_id, material_id, *, automatic=False):
    from .feishu import sync_work_transcript
    with app.state.Session() as db:
        db.connection().exec_driver_sql('BEGIN IMMEDIATE')
        row = db.get(Record, key)
        if not row or not row.payload.get('text'):
            raise HTTPException(409, '逐字稿尚未提取完成')
        status = row.payload.get('feishu', {})
        pending = status.get('status') == 'pending'
        started = time.time()
        try:
            _, material, _ = authorized_material(db, user_id, material_id, key)
        except HTTPException as exc:
            if not automatic:
                raise
            result = {'status': 'failed', 'message': exc.detail}
            row.payload = {**row.payload, 'feishu': result, 'sync_token': None, 'sync_until': 0, 'sync_retry_at': 0}
            db.commit()
            return result
        if status.get('status') == 'synced' or row.payload.get('sync_until', 0) > started:
            return status
        if row.payload.get('sync_retry_at', 0) > started or (automatic and not pending):
            return status
        token = uuid4().hex
        text = row.payload['text']
        retries = row.payload.get('sync_retries', 0) if pending else 0
        row.payload = {**row.payload, 'sync_token': token, 'sync_until': started + 180,
                       'sync_retries': retries, 'sync_retry_at': 0,
                       'feishu': {'status': 'pending', 'message': '正在同步逐字稿'}}
        db.commit()

    def before():
        with app.state.Session() as db:
            authorized_material(db, user_id, material.id, key)
            current = db.get(Record, key)
            if not current or current.payload.get('sync_token') != token:
                raise HTTPException(409, '逐字稿同步任务已变更')

    retryable = True
    try:
        result = sync_work_transcript(app, material, text, before=before)
    except HTTPException as exc:
        result = {'status': 'failed', 'message': exc.detail}
        retryable = exc.status_code >= 500
    except Exception:
        result = {'status': 'failed', 'message': '逐字稿已保存在本地；逐字稿同步失败，可重试同步'}
    with app.state.Session() as db:
        db.connection().exec_driver_sql('BEGIN IMMEDIATE')
        row = db.get(Record, key)
        if row and row.payload.get('sync_token') == token:
            retry_at = 0
            if retryable and result['status'] == 'failed' and retries < MAX_RETRIES:
                retries += 1
                retry_at = time.time() + uniform(5, 10)
                result = {'status': 'pending', 'message': f'逐字稿同步失败，等待自动重试（{retries}/{MAX_RETRIES}）'}
            patch = {**row.payload, 'feishu': result, 'sync_token': None, 'sync_until': 0,
                     'sync_retry_at': retry_at, 'sync_retries': retries}
            if result.get('status') == 'synced':
                patch['sync_completed_at'] = now()
            row.payload = patch
            row.updated_at = now()
            db.commit()
    return result


def _split_proofread_chunks(text: str, max_chars: int = 2200) -> list[str]:
    clean = (text or '').strip()
    if len(clean) <= max_chars:
        return [clean] if clean else []
    chunks: list[str] = []
    cur: list[str] = []
    cur_len = 0
    for line in clean.splitlines():
        piece = line.strip()
        if not piece:
            continue
        if cur and cur_len + len(piece) + 1 > max_chars:
            chunks.append('\n'.join(cur))
            cur, cur_len = [], 0
        if len(piece) > max_chars:
            for start in range(0, len(piece), max_chars):
                chunks.append(piece[start:start + max_chars])
            continue
        cur.append(piece)
        cur_len += len(piece) + 1
    if cur:
        chunks.append('\n'.join(cur))
    return chunks


def polish_asr_transcript_with_meta(
    app,
    raw_text: str,
    *,
    title: str = '',
    description: str = '',
    http_client=None,
    raise_on_unavailable: bool = False,
) -> tuple[str, bool, bool]:
    """Proofread ASR spoken homophone/terminology typos via LLM while strictly preserving original wording.

    Returns ``(final_text, proofread_applied, text_changed)``.
    When ``raise_on_unavailable=False``, never raises so automatic transcription stays 100% fault-tolerant.
    """
    base_text = (raw_text or '').strip()
    if len(base_text) < 8:
        return base_text, False, False
    if os.environ.get('ACQUISITION_DISABLE_ASR_PROOFREAD', '').strip() == '1':
        if raise_on_unavailable:
            raise HTTPException(409, '当前环境已关闭逐字稿 AI 校对开关')
        return base_text, False, False
    try:
        model_cfg = integration_config(app, 'model')
    except Exception:
        model_cfg = {}
    if not (
        isinstance(model_cfg, dict)
        and model_cfg.get('enabled')
        and model_cfg.get('api_key_encrypted')
        and model_cfg.get('base_url')
        and model_cfg.get('model')
    ):
        if raise_on_unavailable:
            raise HTTPException(409, '请管理员先在「系统设置 → AI模型」启用并配置模型服务后再执行 AI 错别字校验')
        return base_text, False, False

    try:
        api_key = app.state.secrets.decrypt(model_cfg['api_key_encrypted'])
    except Exception:
        api_key = ''
    if not api_key:
        if raise_on_unavailable:
            raise HTTPException(409, 'AI 模型密钥无效，请管理员在「系统设置 → AI模型」重新保存密钥')
        return base_text, False, False

    # Short texts (< 20 chars) can still be manually proofread, while automatic ASR skips tiny fragments < 16 chars
    if not raise_on_unavailable and len(base_text) < 16:
        return base_text, True, False

    from ..credits import post_chat_completions
    from ..worker import model_body

    sys_prompt = (
        '你是中文口播语音转写（ASR）逐字稿错别字校验与纠错专家。'
        '你的唯一任务是校验并纠正原始口播表达在语音识别后产生的同音错别字、近音误听词、吞音连读错字、专业术语误识以及缺失或断错的中文标点。\n'
        '重点纠错范围：\n'
        '1. 商业与内容获客高频同音错字（如：货客→获客、生根→深耕、职业官→职业观、日常去世→日常趣事、私鱼→私域、流亮→流量、转话→转化等）；\n'
        '2. 保险、医疗、金融、家庭规划等专业词误听（如：米培/里赔→理赔、头发案例→投保案例、百万一聊显→百万医疗险、重及显→重疾险、免陪额→免赔额、等待其→等待期、现金加值→现金价值、核宝/健告→核保/健康告知、保额、保费、保证续保、年金险、增额终身寿、防癌险、癌症复发险、社保、医保目录等）；\n'
        '3. 口语表达中明显造成语意错乱的“的/地/得”或同音错字，并补齐自然易读的标点断句。\n'
        '严格铁律：\n'
        '1. 100% 保留说话人原始口播句式、语序、口语口吻与完整篇幅，严禁润色改写文风、严禁摘要缩写、严禁删减句子或凭空添加原文没有的信息；\n'
        '2. 保留原有数字、金额、年龄与专有名词，原本通顺无误的词语必须原样保留；\n'
        '3. 直接输出纠错后的简体中文纯文本，不要输出任何解释、标题、前缀或 Markdown 代码块标记。'
    )
    title_clean = ' '.join(str(title or '').split()).strip()[:100]
    desc_clean = ' '.join(str(description or '').split()).strip()[:220]
    chunks = _split_proofread_chunks(base_text, max_chars=2200)
    if not chunks:
        return base_text, False, False

    ref_header = ''
    if title_clean:
        ref_header += f'原视频标题参考：{title_clean}\n'
    if desc_clean and desc_clean != title_clean:
        ref_header += f'原作品简介参考（仅供核对专有名词，切勿混入逐字稿）：{desc_clean}\n'
    if ref_header:
        ref_header += '\n'

    polished_parts: list[str] = []
    any_chunk_applied = False
    try:
        own_client = http_client is None
        c = client(app, timeout=30, target_url=model_cfg['base_url']) if own_client else http_client
        try:
            for chunk in chunks:
                user_msg = f'{ref_header}待校验纠错的原始口播逐字稿：\n{chunk}'
                resp = post_chat_completions(
                    app,
                    base_url=model_cfg['base_url'],
                    api_key=api_key,
                    model=model_cfg['model'],
                    payload={
                        'model': model_cfg['model'],
                        'temperature': 0.1,
                        'max_tokens': min(4096, max(512, int(len(chunk) * 1.85))),
                        'messages': [
                            {'role': 'system', 'content': sys_prompt},
                            {'role': 'user', 'content': user_msg},
                        ],
                    },
                    client=c,
                    action_key='non_billable_transcript_proofread',
                )
                if not resp.is_success:
                    if raise_on_unavailable:
                        raise HTTPException(502, f'AI 错别字校验服务响应异常（HTTP {resp.status_code}），请稍后重试')
                    return base_text, False, False
                fixed = (model_body(resp) or '').strip()
                if fixed.startswith('```'):
                    fixed = re.sub(r'^```[a-zA-Z0-9_-]*\s*|\s*```$', '', fixed).strip()
                # Safety guard: reject hallucinations / over-truncation / summaries
                if not fixed or not (0.72 * len(chunk) <= len(fixed) <= 1.38 * len(chunk)):
                    polished_parts.append(chunk)
                else:
                    polished_parts.append(fixed)
                    any_chunk_applied = True
        finally:
            if own_client:
                c.close()
    except HTTPException:
        raise
    except Exception as exc:
        LOGGER.warning('ASR LLM proofreading skipped due to %s: %s', type(exc).__name__, exc)
        if raise_on_unavailable:
            raise HTTPException(502, 'AI 错别字校验连接超时或网络波动，请稍后重试') from None
        return base_text, False, False

    merged = '\n'.join(p for p in polished_parts if p).strip()
    final_text = transcript_text(merged) if merged else base_text
    return final_text, any_chunk_applied, (final_text != base_text)


def polish_asr_transcript(
    app,
    raw_text: str,
    *,
    title: str = '',
    description: str = '',
    http_client=None,
) -> str:
    """Fix obvious ASR homophone/industry-term typos via enabled LLM while strictly preserving original meaning."""
    final_text, _, _ = polish_asr_transcript_with_meta(
        app,
        raw_text,
        title=title,
        description=description,
        http_client=http_client,
        raise_on_unavailable=False,
    )
    return final_text


def execute_transcript(app, key, prepared, audit):
    collection, settings, whisper, token = prepared
    stage = '读取视频来源'
    last_db_percent = -1
    last_db_stage = ''
    last_db_at = 0.0

    def progress(percent, label):
        nonlocal stage, last_db_percent, last_db_stage, last_db_at
        stage = label
        now_mono = time.monotonic()
        if (
            label == last_db_stage
            and percent < 100
            and (percent - last_db_percent) < 5
            and (now_mono - last_db_at) < 2.5
        ):
            return
        with app.state.Session() as db:
            db.connection().exec_driver_sql('BEGIN IMMEDIATE')
            row = db.get(Record, key)
            if not row or row.payload.get('token') != token:
                raise HTTPException(409, '转写任务已变更，请重新提取')
            row.payload = {**row.payload, 'progress': max(row.payload['progress'], percent), 'stage': stage,
                           'lease_until': time.time() + TRANSCRIPT_LEASE_SECONDS}
            db.commit()
        last_db_percent = percent
        last_db_stage = label
        last_db_at = now_mono

    def _transcribe_single_audio(http, audio_path: Path, work_dir: Path, pct_callback, stage_cb):
        if whisper:
            from scripts.whisper_lock import whisper_lock_dir
            try:
                with whisper_lock_dir(app.state.data_dir):
                    if whisper[0] == 'faster-whisper':
                        return transcribe_locally(
                            whisper, audio_path, work_dir, pct_callback,
                            model_dir=app.state.data_dir / 'whisper-models',
                            stage_progress=stage_cb,
                        )
                    return transcribe_locally(whisper, audio_path, work_dir, pct_callback)
            except RetryableTranscriptError:
                raise
            except IntegrationError:
                if not settings:
                    raise
                stage_cb(65, '使用云端服务识别语音')
                return transcribe_remotely(http, app, settings, audio_path)
        return transcribe_remotely(http, app, settings, audio_path)

    cache_dir = transcript_cache_dir(app, key)
    keep_cache = False
    credits_svc = getattr(app.state, 'credits', None)
    credits_op_id = None
    op_cm = None
    try:
        prune_stale_transcript_caches(app)
        with app.state.Session() as db:
            row = db.get(Record, key)
            user_id, material_id = row.owner_id, row.payload['material_id']
            _, material_row, identity = authorized_material(db, user_id, material_id, key)
            saved_urls = cached_material_media_urls(material_row.payload)
            material_title = (material_row.payload.get('title') or '视频素材')[:60]
            material_desc = str(material_row.payload.get('body') or '')[:220]
            retries_so_far = int(row.payload.get('retries') or 0)
            credits_op_id = row.payload.get('credits_op_id')
            if not credits_op_id and credits_svc is not None:
                owner_user = db.get(User, user_id)
                hold = credits_svc.reserve_credits(
                    user_id=user_id,
                    user_role=owner_user.role if owner_user else 'member',
                    team_id=owner_user.team_id if owner_user else None,
                    action_key='biz_transcript_extract',
                    ref_kind='material',
                    ref_id=str(material_id),
                )
                credits_op_id = hold.op_id
                row.payload = {**row.payload, 'credits_op_id': credits_op_id}
                db.commit()
        if credits_svc is not None and credits_op_id:
            op_state = credits_svc.recorder.bind_op_id(credits_op_id)
            if op_state is not None:
                op_cm = credits_svc.recorder.use_op(op_state)
                op_cm.__enter__()
        with client(app) as http:
            ckpt = load_checkpoint(cache_dir)
            audio_target = cache_dir / 'audio.wav'
            resumed_audio = has_resumable_audio_checkpoint(app, key)
            seg_seconds = AUDIO_SEGMENT_SECONDS if whisper else MAX_CLOUD_AUDIO_SECONDS
            seg_threshold = LONG_VIDEO_SEGMENT_THRESHOLD if whisper else MAX_CLOUD_AUDIO_SECONDS
            if resumed_audio:
                audio = audio_target
                keep_cache = True
                progress(56, '复用本地音频断点，准备分段续传转写')
            else:
                media_path = cache_dir / 'original.media'
                audio = None
                if saved_urls:
                    try:
                        # Cached CDN links can expire; fail fast (<=25s, 10s/req) before refreshing fresh links from TikHub.
                        audio = read_platform_audio(
                            http,
                            saved_urls,
                            media_path,
                            audio_target,
                            progress,
                            platform=identity.platform,
                            transfer_seconds=25,
                            request_timeout=10.0,
                        )
                    except (IntegrationError, RetryableTranscriptError, MediaTooLarge, httpx.HTTPError):
                        # Saved CDN link may have expired or pointed to a video-only stream; clear stale files and refresh.
                        audio = None
                        media_path.unlink(missing_ok=True)
                        Path(str(media_path) + '.part').unlink(missing_ok=True)
                        Path(str(media_path) + '.url').unlink(missing_ok=True)
                        progress(15, '缓存直链已过期，正在刷新原视频下载线路')
                if audio is None:
                    if not collection.get('enabled') or not collection.get('api_key_encrypted'):
                        raise HTTPException(409, '视频直链已过期且未启用采集服务，请管理员配置后再试或手工补充逐字稿')
                    with app.state.Session() as db:
                        db.connection().exec_driver_sql('BEGIN IMMEDIATE')
                        reserve_transcript_link_budget(
                            db,
                            collection,
                            user_id,
                            feature=f'逐字稿直链刷新（第 {retries_so_far} 次重试）' if retries_so_far > 0 else '逐字稿直链刷新',
                            api_path=identity.path,
                            target_id=material_id,
                            target_label=material_title,
                        )
                        db.commit()
                    urls = response_media(
                        http,
                        identity,
                        app.state.secrets.decrypt(collection['api_key_encrypted']),
                        base_url=tikhub.resolve_base(collection),
                    )
                    if urls:
                        with app.state.Session() as db:
                            db.connection().exec_driver_sql('BEGIN IMMEDIATE')
                            fresh_mat = db.get(Record, material_id)
                            if fresh_mat and fresh_mat.kind == 'materials':
                                fresh_mat.payload = {**fresh_mat.payload, 'media_urls': urls[:6]}
                                fresh_mat.updated_at = now()
                                db.commit()
                    audio = read_platform_audio(http, urls, media_path, audio_target, progress, platform=identity.platform)
                duration = wav_duration_seconds(audio)
                if duration > seg_threshold:
                    # Persist normalized audio.wav & checkpoint for long videos; remove raw video immediately to save disk.
                    if audio != audio_target:
                        shutil.copyfile(audio, audio_target)
                        audio = audio_target
                    media_path.unlink(missing_ok=True)
                    Path(str(media_path) + '.part').unlink(missing_ok=True)
                    Path(str(media_path) + '.url').unlink(missing_ok=True)
                    same_plan = (
                        abs(float(ckpt.get('duration') or 0) - duration) < 2.0
                        and int(ckpt.get('chunk_seconds') or 0) == seg_seconds
                    )
                    prev_chunks = ckpt.get('completed_chunks') if same_plan else {}
                    ckpt = {
                        'segmented': True,
                        'audio_done': True,
                        'duration': round(duration, 2),
                        'chunk_seconds': seg_seconds,
                        'completed_chunks': prev_chunks if isinstance(prev_chunks, dict) else {},
                    }
                    save_checkpoint(cache_dir, ckpt)
                    keep_cache = True

            duration = wav_duration_seconds(audio)
            if duration > seg_threshold:
                keep_cache = True
                chunks = split_wav_segments(audio, cache_dir, seg_seconds)
                total_chunks = len(chunks)
                completed_chunks: dict[str, str] = dict(ckpt.get('completed_chunks') or {})
                ckpt['total_chunks'] = total_chunks
                save_checkpoint(cache_dir, ckpt)
                prior_done = sum(1 for i in range(total_chunks) if str(i) in completed_chunks)
                for idx, chunk_path in enumerate(chunks):
                    if str(idx) in completed_chunks:
                        continue
                    seg_base = 60 + (idx * 35) // total_chunks
                    seg_span = max(1, 35 // total_chunks)
                    seg_label = f'分段转写 {idx + 1}/{total_chunks}' + ('（断点续传）' if prior_done > 0 else '')
                    progress(seg_base, seg_label)
                    try:
                        chunk_text = _transcribe_single_audio(
                            http,
                            chunk_path,
                            cache_dir,
                            lambda pct, b=seg_base, sp=seg_span, lb=seg_label: progress(b + pct * sp // 100, lb),
                            lambda _p, lb, b=seg_base, i=idx, tot=total_chunks: progress(b, f'分段 {i + 1}/{tot} · {lb}'),
                        )
                    except IntegrationError as exc:
                        # Allow silent BGM-only tail/intro segments without failing the entire long video.
                        if '没有返回可用文字' in str(exc):
                            chunk_text = ''
                        else:
                            raise
                    completed_chunks[str(idx)] = chunk_text
                    ckpt['completed_chunks'] = completed_chunks
                    save_checkpoint(cache_dir, ckpt)
                    progress(60 + ((idx + 1) * 35) // total_chunks, f'已保存分段 {idx + 1}/{total_chunks}')
                merged = '\n'.join(completed_chunks.get(str(i), '').strip() for i in range(total_chunks) if completed_chunks.get(str(i), '').strip())
                text = transcript_text(merged)
            else:
                progress(60, '识别语音')
                text = _transcribe_single_audio(
                    http,
                    audio,
                    cache_dir,
                    lambda percent: progress(60 + percent * 35 // 100, '识别语音'),
                    progress,
                )
        raw_asr_text = text
        cleaned_text, glossary_fixes = apply_asr_glossary_fixes(raw_asr_text)
        with app.state.Session() as db:
            db.connection().exec_driver_sql('BEGIN IMMEDIATE')
            user, _, _ = authorized_material(db, user_id, material_id, key)
            row = db.get(Record, key)
            if not row or row.payload.get('token') != token:
                raise HTTPException(409, '转写任务已变更，请重新提取')
            row.payload = {'material_id': material_id, 'status': 'completed', 'progress': 100,
                           'stage': '逐字稿已保存',
                           'text': cleaned_text,
                           'raw_asr_text': raw_asr_text,
                           'glossary_fixes': glossary_fixes,
                           'proofread': False,
                           'proofread_changed': False,
                           'feishu': {'status': 'pending', 'message': '等待同步逐字稿'}}
            row.updated_at = now()
            audit(db, user, '提取素材逐字稿', material_id)
            db.commit()
        cleanup_transcript_cache(app, key)
        if op_cm is not None:
            op_cm.__exit__(None, None, None)
            op_cm = None
        if credits_svc is not None and credits_op_id:
            credits_svc.settle_by_op_id(credits_op_id, success=True)
    except Exception as exc:
        if op_cm is not None:
            op_cm.__exit__(None, None, None)
            op_cm = None
        if isinstance(exc, HTTPException):
            error = exc
        elif isinstance(exc, IntegrationError):
            error = HTTPException(502, str(exc))
        elif isinstance(exc, httpx.HTTPError):
            error = HTTPException(502, f'{stage}时连接失败或超时，请重试提取')
        elif isinstance(exc, (KeyError, AttributeError, TypeError, ValueError)):
            error = HTTPException(502, f'{stage}时返回的数据无法解析，请重试提取')
        else:
            LOGGER.warning('Unexpected transcript failure for %s at %s (%s)', key, stage, type(exc).__name__)
            error = HTTPException(502, f'{stage}失败，请重试提取或手工补充逐字稿')
        has_partial_download = (cache_dir / 'original.media.part').is_file()
        final_failed = True
        owned_run = False
        with app.state.Session() as db:
            db.connection().exec_driver_sql('BEGIN IMMEDIATE')
            row = db.get(Record, key)
            if row and row.payload.get('token') == token:
                owned_run = True
                err_msg = str(error.detail.get('message') if isinstance(error.detail, dict) else error.detail or '')
                record_failure(row, err_msg, retryable=error.status_code >= 500)
                final_failed = row.payload.get('status') == 'failed'
                db.commit()
        if owned_run and not (keep_cache or (has_partial_download and error.status_code >= 500)):
            cleanup_transcript_cache(app, key)
        if final_failed and credits_svc is not None and credits_op_id:
            err_msg = str(error.detail.get('message') if isinstance(error.detail, dict) else error.detail or '')
            credits_svc.settle_by_op_id(credits_op_id, success=False, error_message=err_msg)
        raise error from None
    return text, user_id


def run_next_transcript(app):
    jobs = select(Record).where(Record.kind == 'material_transcript').order_by(Record.created_at, Record.id)
    with app.state.Session() as db:
        current = time.time()
        retry = db.scalar(jobs.where(Record.payload['status'].as_string() == 'completed',
                                     Record.payload['feishu']['status'].as_string() == 'pending',
                                     func.coalesce(Record.payload['sync_until'].as_float(), 0) <= current,
                                     func.coalesce(Record.payload['sync_retry_at'].as_float(), 0) <= current).limit(1))
    if retry:
        sync_transcript(app, retry.id, retry.owner_id, retry.payload['material_id'], automatic=True)
        return True
    # Lock-free read pre-check using literal json_extract expression so SQLite hits ix_records_kind_status (<0.1ms).
    with app.state.Session() as probe_db:
        has_work = probe_db.scalar(
            select(Record.id)
            .where(
                Record.kind == 'material_transcript',
                text("json_extract(payload, '$.status') IN ('queued', 'running')"),
            )
            .limit(1)
        )
    if not has_work:
        return False
    with app.state.Session() as db:
        db.connection().exec_driver_sql('BEGIN IMMEDIATE')
        current_ts = time.time()
        stale_running = list(db.scalars(jobs.where(
            Record.payload['status'].as_string() == 'running',
            func.coalesce(Record.payload['lease_until'].as_float(), 0) <= current_ts,
        )))
        for stale in stale_running:
            record_failure(stale, '转写任务已中断，请重试提取', retryable=True)
        if stale_running:
            db.flush()
        active_search_owners = set(db.scalars(select(Record.owner_id).where(
            Record.kind == 'collection_runs', Record.payload['task'].as_string() == 'collection',
            Record.payload['status'].as_string().in_(('queued', 'running')),
            Record.payload['options']['keywords_list'].as_string().is_not(None),
        )))
        candidates = db.scalars(jobs.where(Record.payload['status'].as_string() == 'queued',
                                           func.coalesce(Record.payload['retry_at'].as_float(), 0) <= current_ts))
        # Only defer transcripts owned by a user with an active search so their own budget serves search first.
        row = next((item for item in candidates if item.owner_id not in active_search_owners), None)
        if not row:
            if stale_running:
                db.commit()
            return False
        key, material_id = row.id, row.payload['material_id']
        try:
            prepared = prepare_transcript(db, row, app=app)
        except HTTPException as exc:
            record_failure(row, exc.detail)
            db.commit()
            return True
        db.commit()

    def audit(db, user, action, material_id):
        db.add(Record(kind='audit', owner_id=user.id,
                      payload={'actor': user.name, 'action': action, 'object_id': material_id}))

    try:
        _, user_id = execute_transcript(app, key, prepared, audit)
        sync_transcript(app, key, user_id, material_id, automatic=True)
    except HTTPException:
        pass  # The status endpoint retains the precise failure.
    return True


def register(app, audit, authenticated_user):
    @app.get('/api/materials/{key}/transcript')
    def transcript_status(key: str, request: Request):
        model_ready = _is_model_proofread_ready(app)
        with app.state.Session() as db:
            user = authenticated_user(request, db)
            material = require_material(db, user, key)
            identity = supported_identity(material.payload)
            row = db.get(Record, transcript_key(material.id, identity)) if identity else None
            if row is None:
                row = db.get(Record, manual_transcript_key(material.id))
            return progress_view(
                row.payload if row else {},
                include_text=True,
                include_feishu=True,
                model_ready=model_ready,
            )

    @app.post('/api/materials/{key}/transcript/manual')
    async def save_manual_transcript(key: str, request: Request):
        """Fallback solution for failed/oversize/encrypted videos: save pasted transcript or transcribe uploaded local audio/video."""
        content_type = (request.headers.get('content-type') or '').lower()
        pasted_text = ''
        upload_bytes: bytes | None = None
        upload_filename = ''
        source_mode = ''
        original_size_bytes = 0
        if 'multipart/form-data' in content_type:
            form = await request.form()
            pasted_text = str(form.get('text') or '').strip()
            source_mode = str(form.get('source_mode') or '').strip()
            try:
                original_size_bytes = int(form.get('original_size_bytes') or 0)
            except (TypeError, ValueError):
                original_size_bytes = 0
            upload = form.get('file')
            if upload is not None and hasattr(upload, 'read'):
                upload_filename = str(getattr(upload, 'filename', '') or 'upload.mp4')
                upload_bytes = await upload.read(MAX_MANUAL_UPLOAD_BYTES + 1)
                if len(upload_bytes) > MAX_MANUAL_UPLOAD_BYTES:
                    raise HTTPException(422, '上传音视频文件不能超过 200 MB，建议先转为 MP3/M4A 音频再上传')
        else:
            try:
                body = await request.json()
            except Exception:
                body = {}
            if isinstance(body, dict):
                pasted_text = str(body.get('text') or '').strip()

        if not pasted_text and not upload_bytes:
            raise HTTPException(422, '请粘贴逐字稿内容，或上传本地音视频/字幕文件')

        with app.state.Session() as db:
            user = authenticated_user(request, db)
            material = require_material(db, user, key, write=True)
            t_key = resolve_transcript_key(material.id, material.payload)
            mat_ip = material.ip_id
            user_id = user.id

        source_kind = 'manual'
        if upload_bytes:
            try:
                final_text = transcribe_uploaded_media_file(app, upload_bytes, upload_filename)
            except IntegrationError as exc:
                raise HTTPException(502, str(exc)) from None
            source_kind = 'local_extracted_audio' if source_mode == 'local_extracted_audio' else 'uploaded_media'
        else:
            final_text = transcript_text(_clean_subtitle_text(pasted_text) if '-->' in pasted_text else pasted_text)

        if source_kind == 'local_extracted_audio':
            if original_size_bytes > 0 and upload_bytes:
                orig_mb = original_size_bytes / (1024 * 1024)
                aud_mb = len(upload_bytes) / (1024 * 1024)
                saved_pct = max(0.0, (1.0 - len(upload_bytes) / max(1, original_size_bytes)) * 100.0)
                stage_text = f'本机零上传抽轨转写完成（原视频 {orig_mb:.1f} MB → 音频 {aud_mb:.2f} MB，节省 {saved_pct:.1f}% 流量）'
            else:
                stage_text = '已通过本机零上传抽轨音频完成转写并保存逐字稿'
        else:
            stage_text = '已通过本地文件转写保存逐字稿' if source_kind == 'uploaded_media' else '已手工补录并保存逐字稿'
        with app.state.Session() as db:
            db.connection().exec_driver_sql('BEGIN IMMEDIATE')
            user = authenticated_user(request, db)
            material = require_material(db, user, key, write=True)
            row = db.get(Record, t_key)
            new_payload = {
                'material_id': material.id,
                'status': 'completed',
                'progress': 100,
                'stage': stage_text,
                'text': final_text,
                'raw_asr_text': final_text,
                'source': source_kind,
                'proofread': False,
                'proofread_changed': False,
                'error': None,
                'feishu': {'status': 'pending', 'message': '等待同步逐字稿'},
            }
            if row:
                row.payload = new_payload
                row.owner_id = user_id
                row.updated_at = now()
            else:
                db.add(Record(id=t_key, kind='material_transcript', ip_id=mat_ip, owner_id=user_id, payload=new_payload))
            audit(db, user, '补录素材逐字稿', material.id)
            db.commit()

        return {
            'status': 'completed',
            'progress': 100,
            'stage': stage_text,
            'text': final_text,
            'has_text': True,
            'source': source_kind,
            'cached': False,
        }

    @app.post('/api/materials/{key}/transcript')
    def material_transcript(key: str, request: Request, background: bool = False):
        model_ready = _is_model_proofread_ready(app)
        with app.state.Session() as db:
            db.connection().exec_driver_sql('BEGIN IMMEDIATE')
            user = authenticated_user(request, db)
            material = require_material(db, user, key)
            if not video_identity(material.payload):
                raise HTTPException(422, '素材缺少支持的公开视频来源，请手工补充对标逐字稿')
            identity = supported_identity(material.payload)
            if not identity:
                raise HTTPException(422, SUPPORTED_AUDIO_ERROR)
            row = db.get(Record, transcript_key(material.id, identity))
            status = progress_view(
                row.payload if row else {},
                include_text=True,
                include_feishu=True,
                model_ready=model_ready,
            )
            if status['status'] == 'completed':
                return {**status, 'source': 'speech_recognition'}
            if status['status'] in ('running', 'queued'):
                if background:
                    return JSONResponse(status, status_code=202)
                raise HTTPException(409, '此视频正在提取逐字稿，请稍后查看')
            require_record(db, user, material, write=True)
            cache_id_probe = transcript_key(material.id, identity)
            has_free_source = (
                has_resumable_audio_checkpoint(app, cache_id_probe)
                or bool(cached_material_media_urls(material.payload))
            )
            if background:
                checked_settings(db, local_whisper(), require_collection=not has_free_source)
            row = enqueue_transcript(db, material, user.id, retry=True)
            credits_svc = getattr(app.state, 'credits', None)
            if row and credits_svc is not None and not row.payload.get('credits_op_id'):
                hold = credits_svc.reserve_credits(
                    user_id=user.id,
                    user_role=user.role,
                    team_id=user.team_id,
                    action_key='biz_transcript_extract',
                    ref_kind='material',
                    ref_id=key,
                )
                row.payload = {**row.payload, 'credits_op_id': hold.op_id}
            cache_id = row.id
            if background:
                db.commit()
                return JSONResponse(
                    progress_view(row.payload, include_text=False, include_feishu=True, model_ready=model_ready),
                    status_code=202,
                )
            prepared = prepare_transcript(db, row, app=app)
            db.commit()
        text, user_id = execute_transcript(app, cache_id, prepared, audit)
        feishu = sync_transcript(app, cache_id, user_id, key, automatic=True)
        with app.state.Session() as db:
            done_row = db.get(Record, cache_id)
            proofread_done = bool((done_row.payload or {}).get('proofread')) if done_row else False
            proofread_changed = bool((done_row.payload or {}).get('proofread_changed')) if done_row else False
        return {
            'status': 'completed',
            'progress': 100,
            'stage': '逐字稿已保存（已完成 AI 错别字校验）' if proofread_done else '逐字稿已保存',
            'text': text,
            'has_text': bool(text),
            'proofread': proofread_done,
            'proofread_changed': proofread_changed,
            'model_proofread_available': model_ready,
            'source': 'speech_recognition',
            'cached': False,
            'feishu': feishu,
        }

    @app.post('/api/materials/{key}/transcript/proofread')
    async def proofread_material_transcript(key: str, request: Request):
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        custom_text = str(body.get('text') or '').strip()
        manual = bool(body.get('manual', True))
        persist_cache = bool(body.get('persist', True))

        with app.state.Session() as db:
            user = authenticated_user(request, db)
            material = require_material(db, user, key)
            can_write = can_record(db, user, material, write=True)
            mat_title = str((material.payload or {}).get('title') or '')[:100]
            mat_desc = str((material.payload or {}).get('body') or '')[:220]
            identity = supported_identity(material.payload)
            t_id = transcript_key(material.id, identity) if identity else None
            t_row = db.get(Record, t_id) if t_id else None
            cached_text = str((t_row.payload or {}).get('text') or '').strip() if t_row else ''

        source_text = custom_text or cached_text
        if not source_text:
            raise HTTPException(422, '当前暂无可校验的逐字稿内容')

        fixed_text, applied, changed = polish_asr_transcript_with_meta(
            app,
            source_text,
            title=mat_title,
            description=mat_desc,
            raise_on_unavailable=manual,
        )

        if applied and persist_cache and can_write and t_id and (not custom_text or custom_text == cached_text):
            with app.state.Session() as db:
                db.connection().exec_driver_sql('BEGIN IMMEDIATE')
                row = db.get(Record, t_id)
                if row and (row.payload or {}).get('status') == 'completed':
                    prev = dict(row.payload or {})
                    row.payload = {
                        **prev,
                        'text': fixed_text,
                        'raw_asr_text': prev.get('raw_asr_text') or prev.get('text') or source_text,
                        'proofread': True,
                        'proofread_changed': bool(prev.get('proofread_changed') or changed),
                        'stage': '逐字稿已保存（已完成 AI 错别字校验）',
                    }
                    row.updated_at = now()
                    db.commit()

        return {
            'ok': applied,
            'proofread': applied,
            'changed': changed,
            'text': fixed_text,
        }

    @app.post('/api/transcripts/proofread')
    async def proofread_raw_transcript(request: Request):
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        with app.state.Session() as db:
            authenticated_user(request, db)
        raw_text = str(body.get('text') or '').strip()
        if not raw_text:
            raise HTTPException(422, '请先输入或提取待校验的逐字稿文案')
        if len(raw_text) > 20000:
            raise HTTPException(422, '逐字稿内容不能超过 20000 字')
        title = str(body.get('title') or '').strip()[:100]
        fixed_text, applied, changed = polish_asr_transcript_with_meta(
            app,
            raw_text,
            title=title,
            raise_on_unavailable=True,
        )
        return {
            'ok': applied,
            'proofread': applied,
            'changed': changed,
            'text': fixed_text,
        }

    @app.post('/api/materials/{key}/transcript/feishu')
    def retry_transcript_sync(key: str, request: Request):
        with app.state.Session() as db:
            user = authenticated_user(request, db)
            material = require_material(db, user, key, write=True)
            identity = supported_identity(material.payload)
            if not identity:
                raise HTTPException(422, '素材来源不可用')
            user_id, cache_id = user.id, transcript_key(material.id, identity)
        return sync_transcript(app, cache_id, user_id, key)
