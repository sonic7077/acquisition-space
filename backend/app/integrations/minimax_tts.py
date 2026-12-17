"""Server-side client for MiniMax Voice Cloning and T2A v2 speech synthesis."""
from __future__ import annotations

import ipaddress
import json
import math
import os
from pathlib import Path
import re
import socket
import subprocess
from tempfile import TemporaryDirectory
import time
from urllib.parse import unquote, urlsplit
import wave

from cryptography.fernet import InvalidToken
import httpx

from .common import IntegrationError
from .transcript import ffmpeg_executable
from scripts.pixel_narration import MAX_AUDIO_SECONDS, split_narration
from scripts.video_schemes import NARRATION_SPEED


DEFAULT_BASE_URL = 'https://api.minimaxi.com/v1'
DEFAULT_MODEL = 'speech-2.8-hd'
DEFAULT_SYSTEM_VOICES = {
    'male': 'male-qn-qingse',
    'female': 'female-shaonv',
}


def default_system_voice(gender: str) -> str:
    if gender == 'female':
        return (os.environ.get('MINIMAX_DEFAULT_FEMALE_VOICE') or '').strip() or DEFAULT_SYSTEM_VOICES['female']
    return (os.environ.get('MINIMAX_DEFAULT_MALE_VOICE') or '').strip() or DEFAULT_SYSTEM_VOICES['male']
SUPPORTED_MODELS = (
    'speech-2.8-hd',
    'speech-2.8-turbo',
    'speech-02-hd',
    'speech-02-turbo',
    'speech-2.6-hd',
    'speech-2.6-turbo',
)
CLONE_AUDIO_LIMIT = 20 * 1024 * 1024
CLONE_MIME_TYPES = {
    '.mp3': 'audio/mpeg',
    '.m4a': 'audio/mp4',
    '.wav': 'audio/wav',
}
SAMPLE_RATE = 24000
CHUNK_MAX_CHARS = 85
VOICE_ID_PATTERN = re.compile(r'^[A-Za-z][A-Za-z0-9_-]{6,254}[A-Za-z0-9]$')
EXISTING_VOICE_ID_PATTERN = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}$')
RETRYABLE_HTTP_STATUS = {408, 429, 500, 502, 503, 504}
RETRY_DELAYS = (2, 4, 8)


def _is_forbidden_host(hostname: str) -> bool:
    host = (hostname or '').strip().lower().rstrip('.')
    if not host:
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_link_local or ip.is_multicast or ip.is_unspecified or ip.is_reserved
    except ValueError:
        return False


def validate_base_url(base_url: str | None) -> str:
    raw = (base_url or '').strip().rstrip('/') or DEFAULT_BASE_URL
    parts = urlsplit(raw)
    if (parts.scheme != 'https' or not parts.hostname or parts.username or parts.password
            or parts.query or parts.fragment or parts.port not in (None, 443)):
        raise ValueError('音频服务地址必须是有效的 HTTPS 地址')
    if _is_forbidden_host(parts.hostname):
        raise ValueError('音频服务地址不在允许的网络范围内')
    if not parts.path:
        raw += '/v1'
    return raw


def validate_voice_id(voice_id: str | None, *, for_clone: bool = False) -> str:
    cleaned = (voice_id or '').strip()
    if not cleaned:
        return ''
    pattern = VOICE_ID_PATTERN if for_clone else EXISTING_VOICE_ID_PATTERN
    if not pattern.fullmatch(cleaned):
        if for_clone:
            raise ValueError('克隆音色 ID 须为 8–256 位，以字母开头，仅含字母、数字、- 和 _，且不能以 - 或 _ 结尾')
        raise ValueError('音频音色 ID 格式无效')
    return cleaned


def configured_api_key(config: dict | None, secrets) -> str:
    cfg = config or {}
    encrypted = cfg.get('api_key_encrypted')
    if not encrypted:
        return ''
    try:
        return (secrets.decrypt(encrypted) or '').strip()
    except (InvalidToken, TypeError, ValueError) as exc:
        raise IntegrationError('音频服务 API Key 无法解密，请在系统设置重新填写并保存') from exc


def minimax_ready(config: dict | None, secrets) -> bool:
    cfg = config or {}
    if not cfg.get('enabled'):
        return False
    try:
        validate_base_url(cfg.get('base_url'))
        return bool(configured_api_key(cfg, secrets))
    except (ValueError, IntegrationError):
        return False


def _chunk_sentences(sentences: list[str], max_chars: int = CHUNK_MAX_CHARS) -> list[list[str]]:
    chunks: list[list[str]] = []
    current: list[str] = []
    current_len = 0
    for sentence in sentences:
        if current and current_len + len(sentence) > max_chars:
            chunks.append(current)
            current = [sentence]
            current_len = len(sentence)
        else:
            current.append(sentence)
            current_len += len(sentence)
    if current:
        chunks.append(current)
    return chunks


def _spoken_weight(text: str) -> int:
    cleaned = re.sub(r'[\s，。！？!?；;、：:""\'\'（）()【】\[\]—…·,.]', '', text)
    return max(1, len(cleaned))


def _decode_audio_to_pcm(audio_bytes: bytes, input_format: str = 'mp3') -> bytes:
    if not audio_bytes:
        raise IntegrationError('音频服务未返回有效的音频数据')
    fmt = 'wav' if audio_bytes[:4] in (b'RIFF', b'RF64') else input_format
    ffmpeg = ffmpeg_executable()
    if ffmpeg:
        command = [
            ffmpeg, '-nostdin', '-hide_banner', '-loglevel', 'error',
            '-f', fmt, '-i', 'pipe:0',
            '-ac', '1', '-ar', str(SAMPLE_RATE), '-f', 's16le', 'pipe:1',
        ]
        try:
            completed = subprocess.run(command, input=audio_bytes, capture_output=True, check=True, timeout=60)
            pcm = completed.stdout
        except (subprocess.SubprocessError, OSError) as exc:
            raise IntegrationError('无法解码返回的音频，请检查音视频运行环境') from exc
    else:
        try:
            from scripts.pyav_media import decode_audio_to_pcm as _pyav_decode
            pcm = _pyav_decode(audio_bytes, sample_rate=SAMPLE_RATE, channels=1, input_format=fmt)
        except Exception as exc:
            raise IntegrationError('无法解码返回的音频，请检查音视频运行环境') from exc
    if not pcm or len(pcm) % 2:
        raise IntegrationError('音频解码结果为空或格式异常')
    return pcm


class MiniMaxTTSClient:
    def __init__(
        self,
        api_key: str,
        base_url: str = DEFAULT_BASE_URL,
        *,
        group_id: str = '',
        model: str = DEFAULT_MODEL,
        transport=None,
        sleep=time.sleep,
    ):
        key = (api_key or '').strip()
        if not key:
            raise IntegrationError('请先在系统设置中配置音频服务 API Key')
        try:
            self.base_url = validate_base_url(base_url)
        except ValueError as exc:
            raise IntegrationError(str(exc)) from None
        self._api_key = key
        self.group_id = (group_id or '').strip()
        self.model = model if model in SUPPORTED_MODELS else DEFAULT_MODEL
        self._sleep = sleep
        self._http = httpx.Client(
            transport=transport,
            timeout=httpx.Timeout(90, connect=15),
            follow_redirects=False,
            trust_env=False,
        )

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self._http.close()

    def _safe(self, value: str | None) -> str:
        text = str(value or '')
        if self._api_key:
            text = text.replace(self._api_key, '[已脱敏]')
            if self._api_key in unquote(text):
                text = unquote(text).replace(self._api_key, '[已脱敏]')
        return text

    def _headers(self, *, json_body: bool = True) -> dict[str, str]:
        headers = {'Authorization': f'Bearer {self._api_key}'}
        if json_body:
            headers['Content-Type'] = 'application/json'
        return headers

    def _params(self) -> dict[str, str]:
        # New MiniMax sk-api-* keys encode group identity internally; passing a mismatched GroupId fails with 1004.
        if self._api_key.startswith('sk-api-'):
            return {}
        return {'GroupId': self.group_id} if self.group_id else {}

    def _request_json(self, method: str, path: str, *, json_body=None, data=None, files=None, retryable: bool = False) -> dict:
        from ..credits import record_provider_call
        url = f'{self.base_url}{path}'
        delays = (*RETRY_DELAYS, None) if retryable else (None,)
        last_error: IntegrationError | None = None
        cred_scope = getattr(self, 'credential_scope', 'system')
        for delay in delays:
            started = time.monotonic()
            status = 0
            trace_id = ''
            chars = 0
            try:
                response = self._http.request(
                    method,
                    url,
                    headers=self._headers(json_body=files is None),
                    params=self._params(),
                    json=json_body,
                    data=data,
                    files=files,
                )
                status = response.status_code
            except httpx.HTTPError as exc:
                record_provider_call(
                    None,
                    provider='minimax_tts',
                    endpoint=path,
                    model=self.model,
                    credential_scope=cred_scope,
                    units=0.0,
                    unit_type='calls',
                    http_status=502,
                    duration_ms=int((time.monotonic() - started) * 1000),
                )
                last_error = IntegrationError(f'音频服务请求连接失败（{type(exc).__name__}）')
                if delay is not None:
                    self._sleep(delay)
                    continue
                raise last_error from None
            envelope_for_log = None
            try:
                envelope_for_log = response.json()
                if isinstance(envelope_for_log, dict):
                    trace_id = str(envelope_for_log.get('trace_id') or '')
                    ei = envelope_for_log.get('extra_info')
                    if isinstance(ei, dict) and ei.get('usage_characters') is not None:
                        chars = int(ei.get('usage_characters') or 0)
            except Exception:
                envelope_for_log = None
            record_provider_call(
                None,
                provider='minimax_tts',
                endpoint=path,
                model=self.model,
                credential_scope=cred_scope,
                request_id=trace_id,
                units=float(chars) if chars > 0 else 1.0,
                unit_type='chars' if chars > 0 else 'calls',
                http_status=status,
                duration_ms=int((time.monotonic() - started) * 1000),
            )
            if response.status_code in RETRYABLE_HTTP_STATUS and delay is not None:
                self._sleep(delay)
                continue
            if response.status_code in (401, 403):
                raise IntegrationError('音频服务 API Key 认证失败，请核对密钥与权限')
            try:
                envelope = response.json()
            except ValueError:
                raise IntegrationError(f'音频服务返回了无效响应（HTTP {response.status_code}）') from None
            if not isinstance(envelope, dict):
                raise IntegrationError('音频服务响应结构异常')
            base_resp = envelope.get('base_resp') if isinstance(envelope.get('base_resp'), dict) else {}
            code = base_resp.get('status_code')
            msg = self._safe(base_resp.get('status_msg'))
            if code in (1002, 2038) and delay is not None:
                self._sleep(delay)
                continue
            if code not in (None, 0):
                if code in (1004, 2049):
                    if 'group' in msg.lower():
                        raise IntegrationError('分组 ID 与当前 API Key 不匹配，新版密钥请将分组 ID 留空')
                    raise IntegrationError('音频服务 API Key 无效或已过期，请核对配置')
                if code == 1008:
                    raise IntegrationError('音频服务账户余额不足，请充值后重试')
                if code in (1002, 2038):
                    raise IntegrationError('音频服务请求触发频率限制，请稍后重试')
                detail = f'（code={code}，{msg}）' if msg else f'（code={code}）'
                raise IntegrationError(f'音频接口调用失败{detail}')
            if not response.is_success:
                raise IntegrationError(f'音频服务 HTTP 请求失败（HTTP {response.status_code}）')
            return envelope
        raise last_error or IntegrationError('音频服务请求失败，请稍后重试')

    def check_connection(self) -> dict:
        data = self._request_json('POST', '/get_voice', json_body={'voice_type': 'all'}, retryable=True)
        cloned: list[dict[str, str]] = []
        seen: set[str] = set()
        for bucket in ('voice_cloning', 'voice_generation'):
            items = data.get(bucket)
            if not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, dict):
                    continue
                vid = (item.get('voice_id') or '').strip()
                if not vid or vid in seen:
                    continue
                seen.add(vid)
                vname = (item.get('voice_name') or item.get('description') or vid)
                if isinstance(vname, list):
                    vname = vname[0] if vname else vid
                cloned.append({'voice_id': vid, 'voice_name': self._safe(str(vname).strip() or vid)})
        return {'ok': True, 'cloned_voices': cloned}

    def upload_clone_audio(self, filename: str, content: bytes) -> str | int:
        ext = Path(filename or '').suffix.lower()
        mime = CLONE_MIME_TYPES.get(ext)
        if not mime:
            raise IntegrationError('参考音频支持 MP3、M4A、WAV 格式')
        if not 0 < len(content) <= CLONE_AUDIO_LIMIT:
            raise IntegrationError('参考音频须大于 0 且不超过 20 MB')
        safe_name = f'voice-sample{ext}'
        data = self._request_json(
            'POST',
            '/files/upload',
            data={'purpose': 'voice_clone'},
            files={'file': (safe_name, content, mime)},
        )
        file_obj = data.get('file') if isinstance(data.get('file'), dict) else {}
        file_id = file_obj.get('file_id')
        if not file_id:
            raise IntegrationError('音频服务未返回上传文件 ID')
        return file_id

    def clone_voice(
        self,
        file_id: str | int,
        voice_id: str,
        *,
        need_noise_reduction: bool = True,
        need_volume_normalization: bool = True,
        preview_text: str | None = None,
    ) -> dict:
        try:
            checked_id = validate_voice_id(voice_id, for_clone=True)
        except ValueError as exc:
            raise IntegrationError(str(exc)) from None
        body: dict = {
            'file_id': file_id,
            'voice_id': checked_id,
            'need_noise_reduction': need_noise_reduction,
            'need_volume_normalization': need_volume_normalization,
        }
        if preview_text:
            body['text'] = preview_text
            body['model'] = self.model
        data = self._request_json('POST', '/voice_clone', json_body=body)
        return {'voice_id': checked_id, 'raw': {'input_sensitive': data.get('input_sensitive')}}

    def synthesize_audio_bytes(self, text: str, voice_id: str, *, speed: float = NARRATION_SPEED) -> bytes:
        cleaned_text = (text or '').strip()
        if not cleaned_text:
            raise IntegrationError('请输入待合成的配音文本')
        try:
            checked_voice = validate_voice_id(voice_id, for_clone=False)
        except ValueError as exc:
            raise IntegrationError(str(exc)) from None
        if not checked_voice:
            raise IntegrationError('缺少音频音色 ID')
        bounded_speed = max(0.5, min(2.0, float(speed or NARRATION_SPEED)))
        from .writing_skills import prepare_tts_pronunciation
        pron = prepare_tts_pronunciation(cleaned_text)
        tone_rules = pron.get('minimax_tone_rules') or []
        payload = {
            'model': self.model,
            'text': cleaned_text,
            'stream': False,
            'language_boost': 'Chinese',
            'output_format': 'hex',
            'voice_setting': {
                'voice_id': checked_voice,
                'speed': bounded_speed,
                'vol': 1.0,
                'pitch': 0,
            },
            'audio_setting': {
                'sample_rate': SAMPLE_RATE,
                'bitrate': 128000,
                'format': 'mp3',
                'channel': 1,
            },
        }
        if tone_rules:
            payload['pronunciation_dict'] = {'tone': tone_rules}
        try:
            data = self._request_json('POST', '/t2a_v2', json_body=payload, retryable=True)
        except IntegrationError:
            if 'pronunciation_dict' not in payload:
                raise
            payload.pop('pronunciation_dict', None)
            data = self._request_json('POST', '/t2a_v2', json_body=payload, retryable=True)
        audio_hex = (data.get('data') or {}).get('audio') if isinstance(data.get('data'), dict) else None
        if not isinstance(audio_hex, str) or not audio_hex.strip():
            raise IntegrationError('音频服务未返回合成音频数据')
        try:
            return bytes.fromhex(audio_hex.strip())
        except ValueError as exc:
            raise IntegrationError('音频编码格式无效') from exc

    def synthesize_narration(
        self,
        work: Path,
        body: str,
        voice_id: str,
        *,
        speed: float = NARRATION_SPEED,
        on_progress=None,
    ) -> float:
        sentences = split_narration(body)
        if not sentences:
            raise IntegrationError('稿件没有可朗读的内容')
        chunks = _chunk_sentences(sentences)
        cursor = 0
        pause = round(SAMPLE_RATE / (5 * max(0.5, float(speed or NARRATION_SPEED))))
        captions: list[list] = []
        with TemporaryDirectory(prefix='.minimax-tts-', dir=work) as scratch:
            pending_wav = Path(scratch) / 'narration.wav'
            with wave.open(str(pending_wav), 'wb') as output:
                output.setparams((1, 2, SAMPLE_RATE, 0, 'NONE', 'not compressed'))
                total_chunks = len(chunks)
                for chunk_index, group in enumerate(chunks):
                    chunk_text = ''.join(group)
                    raw_audio = self.synthesize_audio_bytes(chunk_text, voice_id, speed=speed)
                    pcm = _decode_audio_to_pcm(raw_audio, 'mp3')
                    if chunk_index:
                        output.writeframes(b'\0\0' * pause)
                        cursor += pause
                    chunk_samples = len(pcm) // 2
                    end = cursor + chunk_samples
                    if end > SAMPLE_RATE * MAX_AUDIO_SECONDS:
                        raise IntegrationError('配音成品超出 5 分钟，请缩短正文')
                    output.writeframes(pcm)
                    if len(group) == 1:
                        captions.append([round(cursor / SAMPLE_RATE, 4), round(end / SAMPLE_RATE, 4), group[0]])
                    else:
                        weights = [_spoken_weight(item) for item in group]
                        total_weight = sum(weights)
                        sub_cursor = cursor
                        for idx, (sent, weight) in enumerate(zip(group, weights)):
                            if idx == len(group) - 1:
                                sub_end = end
                            else:
                                sub_end = min(end, sub_cursor + max(1, round(chunk_samples * weight / total_weight)))
                            if sub_end > sub_cursor:
                                captions.append([
                                    round(sub_cursor / SAMPLE_RATE, 4),
                                    round(sub_end / SAMPLE_RATE, 4),
                                    sent,
                                ])
                            sub_cursor = sub_end
                    cursor = end
                    if on_progress:
                        on_progress(chunk_index + 1, total_chunks)
            pending_wav.replace(work / 'narration.wav')
            pending_captions = Path(scratch) / 'captions.json'
            pending_captions.write_text(json.dumps(captions, ensure_ascii=False), encoding='utf-8')
            pending_captions.replace(work / 'captions.json')
        seconds = cursor / SAMPLE_RATE
        if not math.isfinite(seconds) or seconds <= 0:
            raise IntegrationError('音频合成时长无效')
        return round(seconds, 4)
