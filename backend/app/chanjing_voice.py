"""Chanjing audio verification, voice catalog, and bindings unified with Digital Human config."""
import hashlib
import json
import logging
from pathlib import Path
import struct
import subprocess
import threading
import time
from typing import Literal
from urllib.parse import parse_qsl, unquote, urlsplit

from fastapi import Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
import httpx
from pydantic import BaseModel, Field

from .chanjing_person import (
    USER_CHANJING_KIND,
    effective_chanjing_settings,
    get_user_chanjing_config,
    user_chanjing_key,
)
from .db import Record, now
from .integrations.chanjing import (
    ChanjingClient,
    ChanjingError,
    configured_credentials,
    error_message,
    object_data,
)
from .net_proxy import system_proxy_url
from .security import admin_only

LOG = logging.getLogger(__name__)
_PREVIEW_CACHE_DIR = 'chanjing-preview-cache'
_PREVIEW_CACHE_VERSION = 'v2'
_PREVIEW_CACHE_TTL_SECONDS = 24 * 3600
_PREVIEW_MAX_BYTES = 15 * 1024 * 1024
_PREWARM_LOCK = threading.Lock()
_PREWARM_INFLIGHT: set[str] = set()


AUDIO_VERIFY_KEYS = (
    'audio_verified',
    'audio_verified_app_id',
    'audio_common_count',
    'audio_custom_count',
    'audio_verified_at',
)


def binding_key(user_id):
    return f'chanjing-voice:{user_id}'


def _decrypt_creds(cfg: dict, secrets, *, fallback: bool = False):
    try:
        creds = configured_credentials(cfg, secrets, fallback=fallback)
    except (ChanjingError, OSError):
        return ()
    return creds if creds and all(creds) else ()


def _is_audio_verified_for_creds(cfg: dict, creds: tuple[str, str] | tuple[()]) -> bool:
    if not creds or not cfg.get('audio_verified'):
        return False
    verified_app = str(cfg.get('audio_verified_app_id') or '').strip()
    if verified_app and verified_app != creds[0]:
        return False
    total_voices = int(cfg.get('audio_common_count') or 0) + int(cfg.get('audio_custom_count') or 0)
    return total_voices > 0


def record_user_chanjing_audio_verified(
    db,
    user_id: str,
    app_id: str,
    *,
    common_count: int,
    custom_count: int,
) -> bool:
    """Persist API-verified Chanjing Audio availability on `user-chanjing-settings:{user_id}`."""
    if not user_id:
        return False
    total = int(common_count or 0) + int(custom_count or 0)
    verified = total > 0
    key = user_chanjing_key(user_id)
    row = db.get(Record, key)
    if row is None or not isinstance(row.payload, dict):
        return verified
    row.payload = {
        **row.payload,
        'audio_verified': verified,
        'audio_verified_app_id': app_id if verified else '',
        'audio_common_count': int(common_count or 0),
        'audio_custom_count': int(custom_count or 0),
        'audio_verified_at': now() if verified else '',
    }
    row.updated_at = now()
    return verified


def record_system_chanjing_audio_verified(db, app_id: str, *, common_count: int, custom_count: int) -> bool:
    """Persist API-verified Chanjing Audio availability directly on unified `framevideo` settings."""
    total = int(common_count or 0) + int(custom_count or 0)
    row = db.get(Record, 'system-settings')
    payload = dict(row.payload or {}) if row else {}
    frame = dict(payload.get('framevideo') or {})
    verified = total > 0
    frame.update({
        'audio_verified': verified,
        'audio_verified_app_id': app_id if verified else '',
        'audio_common_count': int(common_count or 0),
        'audio_custom_count': int(custom_count or 0),
        'audio_verified_at': now() if verified else '',
    })
    payload['framevideo'] = frame
    if row is None:
        db.add(Record(id='system-settings', kind='settings', payload=payload))
    else:
        row.payload = payload
        row.updated_at = now()
    return verified


def effective_chanjing_audio_settings(db, user, secrets):
    """Resolve effective Chanjing Audio from unified Digital Human config ONLY after API test verifies voices.

    Priority:
    1. User's personal Chanjing Digital Human config (enabled + API-verified with available voices),
       applying the user's own bound Chanjing voice (`chanjing-voice:{user.id}`) first.
    2. System unified `framevideo` Digital Human config (enabled + API-verified with available voices),
       applying THIS user's own bound Chanjing voice (`chanjing-voice:{user.id}`) when bound for the
       same App ID (strictly isolated per user), otherwise falling back to system default voice.
    """
    from .pixel_media import framevideo_credentials_for_config, framevideo_settings

    if user is not None:
        personal = get_user_chanjing_config(db, getattr(user, 'id', None))
        if personal.get('enabled') and personal.get('app_id') and personal.get('secret_key_encrypted'):
            creds = _decrypt_creds(personal, secrets, fallback=False)
            if _is_audio_verified_for_creds(personal, creds):
                bound = voice_binding(db, user, creds)
                voice_id = bound['id'] if bound else str(personal.get('voice_id') or '').strip()
                voice_name = bound['name'] if bound else str(personal.get('voice_name') or '').strip()
                voice_source = (
                    (1 if int(bound.get('source', 1)) == 1 else 0)
                    if bound
                    else (1 if int(personal.get('voice_source') or 0) == 1 else 0)
                )
                return {
                    'enabled': True,
                    'audio_verified': True,
                    'voice_id': voice_id,
                    'voice_name': voice_name,
                    'voice_source': voice_source,
                    'voice_preview_url': str((bound or {}).get('preview_url') or personal.get('voice_preview_url') or '').strip(),
                    'personal_voice_bound': bool(bound),
                    'audio_common_count': int(personal.get('audio_common_count') or 0),
                    'audio_custom_count': int(personal.get('audio_custom_count') or 0),
                }, creds, 'personal'

    direct_sys = framevideo_settings(db)
    agent_sys = framevideo_settings(db, agent=True)
    if direct_sys.get('enabled') or agent_sys.get('enabled'):
        fv_creds = framevideo_credentials_for_config(secrets, direct_sys)
        if _is_audio_verified_for_creds(direct_sys, fv_creds):
            resolved = dict(direct_sys)
            bound = voice_binding(db, user, fv_creds) if user is not None else None
            if bound:
                resolved['voice_id'] = bound['id']
                resolved['voice_name'] = bound['name']
                resolved['voice_source'] = 1 if int(bound.get('source', 1)) == 1 else 0
                resolved['voice_preview_url'] = str(bound.get('preview_url') or '').strip()
                resolved['personal_voice_bound'] = True
            else:
                resolved['voice_preview_url'] = str(resolved.get('voice_preview_url') or '').strip()
                resolved['personal_voice_bound'] = False
            return resolved, fv_creds, 'framevideo'

    return direct_sys, (), 'none'


def resolve_chanjing_audio_credentials_for_job(db, user_id: str | None, scope: str | None, secrets):
    """Resolve Chanjing Audio credentials inside the background worker matching the job's credential scope.

    Supports explicit `'personal'`, explicit `'system'`/`'framevideo'`, and `'auto'` (prefer verified
    personal credentials, then fall back to system `framevideo` credentials, matching
    `effective_chanjing_audio_settings`).
    """
    from .pixel_media import framevideo_credentials_for_config, framevideo_settings

    norm_scope = str(scope or 'auto').strip().lower()
    if norm_scope in ('personal', 'auto') and user_id:
        personal = get_user_chanjing_config(db, user_id)
        if personal.get('enabled') and personal.get('app_id') and personal.get('secret_key_encrypted'):
            creds = _decrypt_creds(personal, secrets, fallback=False)
            if _is_audio_verified_for_creds(personal, creds):
                return creds
        if norm_scope == 'personal':
            return ()

    direct_sys = framevideo_settings(db)
    agent_sys = framevideo_settings(db, agent=True)
    if not (direct_sys.get('enabled') or agent_sys.get('enabled')):
        return ()
    fv_creds = framevideo_credentials_for_config(secrets, direct_sys)
    return fv_creds if _is_audio_verified_for_creds(direct_sys, fv_creds) else ()


def voice_binding(db, user, credentials):
    if user is None or not credentials:
        return None
    row = db.get(Record, binding_key(user.id))
    if row and row.payload.get('app_id') == credentials[0]:
        src = 1 if int(row.payload.get('source', 1)) == 1 else 0
        return {
            'id': row.payload['id'],
            'name': row.payload['name'],
            'source': src,
            'voice_channel': row.payload.get('voice_channel') or ('main_site' if src == 1 else ('openapi' if str(row.payload['id']).startswith('C-') else 'common')),
            **({'preview_url': row.payload['preview_url']} if row.payload.get('preview_url') else {}),
        }
    return None


def ready_voice(item):
    return type(item.get('status')) is int and item['status'] == 2


def public_voice(service, item):
    preview_url = None
    raw_url = item.get('audio_path') or item.get('preview_url')
    if isinstance(raw_url, str) and raw_url.strip():
        try:
            preview_url = service._verify_url(raw_url.strip())
        except ChanjingError:
            preview_url = None
    src = 1 if int(item.get('source', 1)) == 1 else 0
    return {
        'id': item['id'],
        'name': service._safe(item.get('name')) or '本人声音',
        'status': item.get('status'),
        'ready': ready_voice(item),
        'reason': service._safe(item.get('err_msg') or item.get('err_reason') or item.get('reason')),
        'source': src,
        **({'preview_url': preview_url} if preview_url else {}),
    }


def official_voice(service, voice_id, *, source=1):
    path = '/customised_audio'
    params = {'id': voice_id, 'source': source} if source else {'id': voice_id}
    data, _ = service._call('GET', path, params=params)
    voice = object_data(data, path)
    if voice.get('id') != voice_id or not ready_voice(voice):
        raise ChanjingError(
            '本人声音尚未完成制作或已停用',
            path=path,
            status=service._safe(voice.get('status')),
            msg=service._safe(voice.get('err_msg') or voice.get('reason')),
        )
    return {**voice, 'source': source}


class VoiceInput(BaseModel):
    voice_id: str = Field(min_length=1, max_length=120, pattern=r'^[A-Za-z0-9_-]+$')
    confirmed: bool


class MyChanjingVoiceInput(BaseModel):
    voice_id: str = Field(min_length=1, max_length=120, pattern=r'^[A-Za-z0-9_.:-]+$')
    voice_source: Literal[0, 1] = 1
    voice_channel: Literal['common', 'openapi', 'main_site'] | None = None
    confirmed: bool = True


_ALLOWED_CLONE_EXTS = {'.mp3', '.wav', '.m4a'}
_MAX_CLONE_BYTES = 100 * 1024 * 1024


def _verify_chanjing_preview_url(raw_url: str) -> str:
    """Strictly allow only official Chanjing HTTPS CDN media URLs (SSRF-safe)."""
    value = str(raw_url or '').strip()
    if not value or len(value) > 1500:
        raise HTTPException(400, '无效的禅境音频试听地址')
    try:
        link = urlsplit(value)
    except ValueError:
        raise HTTPException(400, '无效的禅境音频试听地址') from None
    host = (link.hostname or '').strip().lower()
    if (
        link.scheme != 'https'
        or not host.endswith('.chanjing.cc')
        or host in ('open-api.chanjing.cc', 'openapi.chanjing.cc')
        or link.port not in (None, 443)
        or link.username is not None
        or link.password is not None
        or any(k.lower() in ('access_token', 'secret_key') for k, _ in parse_qsl(link.query))
    ):
        raise HTTPException(400, '仅支持代理禅境官方音频域名')
    return value


def _sniff_preview_audio(raw: bytes, url: str, header_ct: str = '') -> tuple[str, str, bool]:
    """Return `(content_type, file_ext, needs_transcode)` from audio magic bytes.

    Transcodes non-PCM WAV (e.g. IEEE-float fmt_tag=3 / ADPCM) or streaming-header WAVs
    into universal 44.1 kHz MPEG-1 Layer 3 MP3 so every browser decodes exact duration immediately.
    """
    head = raw[:32]
    if len(head) >= 12 and head[:4] in (b'RIFF', b'RF64') and head[8:12] == b'WAVE':
        needs_transcode = False
        riff_sz = struct.unpack('<I', raw[4:8])[0]
        if riff_sz in (0, 0xFFFFFFFF):
            needs_transcode = True
        fmt_idx = raw[:4096].find(b'fmt ')
        if fmt_idx != -1 and fmt_idx + 10 <= len(raw):
            fmt_tag = struct.unpack('<H', raw[fmt_idx + 8:fmt_idx + 10])[0]
            if fmt_tag != 1:
                needs_transcode = True
        else:
            needs_transcode = True
        data_idx = raw[:4096].find(b'data')
        if data_idx != -1 and data_idx + 8 <= len(raw):
            data_sz = struct.unpack('<I', raw[data_idx + 4:data_idx + 8])[0]
            if data_sz in (0, 0xFFFFFFFF):
                needs_transcode = True
        return 'audio/wav', '.wav', needs_transcode
    if head[:3] == b'ID3' or (len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0):
        return 'audio/mpeg', '.mp3', False
    if len(head) >= 8 and head[4:8] == b'ftyp':
        return 'audio/mp4', '.m4a', False
    if head[:4] == b'OggS':
        return 'audio/ogg', '.ogg', False
    if head[:4] == b'fLaC':
        return 'audio/flac', '.flac', False
    path_low = urlsplit(url).path.lower()
    if path_low.endswith('.mp3'):
        return 'audio/mpeg', '.mp3', False
    if path_low.endswith('.wav'):
        return 'audio/wav', '.wav', True
    if path_low.endswith('.m4a') or path_low.endswith('.mp4'):
        return 'audio/mp4', '.m4a', False
    if path_low.endswith('.ogg'):
        return 'audio/ogg', '.ogg', False
    ct_low = (header_ct or '').split(';', 1)[0].strip().lower()
    if ct_low.startswith('audio/'):
        return ct_low, '.mp3', False
    return 'audio/mpeg', '.mp3', True


def _transcode_preview_to_mp3(src_bytes: bytes, src_ext: str, cache_dir: Path, digest: str) -> bytes | None:
    """Best-effort transcode WAV/unusual audio containers into universal 44.1kHz MPEG-1 MP3."""
    try:
        from scripts.pixkit import find_ffmpeg
        ffmpeg_bin = find_ffmpeg()
    except Exception:
        ffmpeg_bin = None
    if not ffmpeg_bin:
        return None
    tmp_in = cache_dir / f'.tmp-in-{digest}{src_ext or ".bin"}'
    tmp_out = cache_dir / f'.tmp-out-{digest}.mp3'
    try:
        tmp_in.write_bytes(src_bytes)
        subprocess.run(
            [
                ffmpeg_bin, '-y', '-v', 'error', '-i', str(tmp_in),
                '-vn', '-ac', '1', '-ar', '44100', '-c:a', 'libmp3lame', '-b:a', '96k',
                str(tmp_out),
            ],
            check=True,
            timeout=25,
        )
        if tmp_out.is_file() and 64 <= tmp_out.stat().st_size <= _PREVIEW_MAX_BYTES:
            return tmp_out.read_bytes()
    except Exception as exc:
        LOG.warning('Chanjing preview audio transcode skipped: %s', exc)
    finally:
        tmp_in.unlink(missing_ok=True)
        tmp_out.unlink(missing_ok=True)
    return None


def _download_chanjing_preview_bytes(url: str, *, transport=None) -> tuple[bytes, str]:
    """Fetch Chanjing preview audio trying direct connection first, with loopback proxy fallback on macOS."""
    fallback_proxy = None if transport is not None else (system_proxy_url(url) or system_proxy_url(''))
    proxy_candidates = [None] if fallback_proxy is None else [None, fallback_proxy]
    last_exc: Exception | None = None
    for px_url in proxy_candidates:
        try:
            with httpx.Client(
                transport=transport,
                proxy=px_url,
                http2=False,
                timeout=httpx.Timeout(18.0, connect=8.0),
                follow_redirects=False,
                trust_env=False,
            ) as client:
                with client.stream('GET', url, headers={'Accept-Encoding': 'identity'}) as resp:
                    if resp.status_code != 200:
                        raise HTTPException(502, f'禅境音频试听源文件返回 HTTP {resp.status_code}')
                    header_ct = resp.headers.get('content-type', '')
                    chunks: list[bytes] = []
                    total = 0
                    for chunk in resp.iter_bytes(65536):
                        total += len(chunk)
                        if total > _PREVIEW_MAX_BYTES:
                            raise HTTPException(502, '禅境试听音频超过大小限制')
                        chunks.append(chunk)
                    raw = b''.join(chunks)
                    if len(raw) < 16 or raw[:64].lstrip().lower().startswith((b'<!doctype', b'<html', b'<?xml')):
                        raise HTTPException(502, '禅境试听地址未返回有效音频数据')
                    return raw, header_ct
        except HTTPException:
            raise
        except httpx.HTTPError as exc:
            last_exc = exc
            LOG.warning('Chanjing preview download error (%s, proxy=%s): %s', type(exc).__name__, bool(px_url), str(exc)[:140])
            continue
    raise HTTPException(502, f'拉取禅境试听音频超时或连接失败（{type(last_exc).__name__ if last_exc else "NetworkError"}）')


def _preview_cache_digest(checked_url: str) -> str:
    return hashlib.sha256(f'{_PREVIEW_CACHE_VERSION}:{checked_url}'.encode('utf-8')).hexdigest()[:24]


def prewarm_chanjing_preview_async(data_dir: Path, raw_url: str) -> None:
    """Pre-download & transcode a bound Chanjing preview URL on a background daemon thread so UI playback is instant."""
    import os
    if os.environ.get('PYTEST_CURRENT_TEST'):
        return
    try:
        checked_url = _verify_chanjing_preview_url(raw_url)
    except HTTPException:
        return
    cache_dir = Path(data_dir) / _PREVIEW_CACHE_DIR
    digest = _preview_cache_digest(checked_url)
    meta_path = cache_dir / f'{digest}.json'
    if meta_path.is_file():
        try:
            meta = json.loads(meta_path.read_text(encoding='utf-8'))
            cached_file = cache_dir / str(meta.get('filename') or '')
            age = time.time() - float(meta.get('saved_at') or 0)
            if cached_file.is_file() and cached_file.stat().st_size >= 16 and age < _PREVIEW_CACHE_TTL_SECONDS:
                return
        except (OSError, ValueError, TypeError):
            pass
    with _PREWARM_LOCK:
        if digest in _PREWARM_INFLIGHT:
            return
        _PREWARM_INFLIGHT.add(digest)

    def _worker():
        try:
            cache_dir.mkdir(parents=True, exist_ok=True)
            raw, header_ct = _download_chanjing_preview_bytes(checked_url)
            content_type, ext, needs_transcode = _sniff_preview_audio(raw, checked_url, header_ct)
            if needs_transcode:
                mp3_bytes = _transcode_preview_to_mp3(raw, ext, cache_dir, digest)
                if mp3_bytes:
                    raw, content_type, ext = mp3_bytes, 'audio/mpeg', '.mp3'
            filename = f'{digest}{ext}'
            data_path = cache_dir / filename
            tmp_path = cache_dir / f'.tmp-{filename}'
            tmp_path.write_bytes(raw)
            tmp_path.replace(data_path)
            meta_path.write_text(
                json.dumps({'filename': filename, 'content_type': content_type, 'saved_at': time.time()}),
                encoding='utf-8',
            )
        except Exception as exc:
            LOG.debug('Chanjing preview prewarm skipped (%s): %s', type(exc).__name__, str(exc)[:100])
        finally:
            with _PREWARM_LOCK:
                _PREWARM_INFLIGHT.discard(digest)

    threading.Thread(target=_worker, name=f'chanjing-prewarm-{digest[:8]}', daemon=True).start()


def _refresh_live_chanjing_preview_url(db, user, secrets, voice_id: str, voice_source: int) -> str | None:
    """Query Chanjing live API to obtain an un-expired preview_url for `voice_id` and persist if bound."""
    if not voice_id:
        return None
    _, creds, src = effective_chanjing_audio_settings(db, user, secrets)
    if src == 'none' or not creds:
        _, creds, src = effective_chanjing_settings(db, user, secrets)
    if src == 'none' or not creds:
        return None
    fresh_url: str | None = None
    try:
        with ChanjingClient(*creds) as service:
            if voice_id.startswith('C-'):
                item = official_voice(service, voice_id, source=1 if voice_source == 1 else 0)
                raw = str(item.get('audio_path') or item.get('audition') or item.get('preview_url') or '').strip()
                if raw:
                    fresh_url = service._verify_url(raw)
            else:
                common = service.list_common_voices()
                hit = next((v for v in common if v.get('id') == voice_id and v.get('preview_url')), None)
                if hit:
                    fresh_url = service._verify_url(str(hit['preview_url']))
    except ChanjingError:
        return None
    if fresh_url and user is not None:
        row = db.get(Record, binding_key(user.id))
        if row and isinstance(row.payload, dict) and row.payload.get('id') == voice_id:
            if row.payload.get('preview_url') != fresh_url:
                row.payload = {**row.payload, 'preview_url': fresh_url}
                row.updated_at = now()
                db.commit()
    return fresh_url


def register(app, get_db, current, audit):
    from .pixel_media import framevideo_credentials, framevideo_settings

    def credentials_for(db, *, required=True):
        credentials = framevideo_credentials(app, framevideo_settings(db))
        if not credentials and required:
            raise HTTPException(409, '请先在「系统设置 → 数字人」保存 App ID 和 Secret Key')
        return credentials

    @app.post('/api/settings/chanjing-audio/check')
    def check_chanjing_audio(user=Depends(current), db=Depends(get_db)):
        admin_only(user)
        creds = credentials_for(db)
        db.commit()
        try:
            with ChanjingClient(*creds) as service:
                info = service.check_audio_connection()
        except ChanjingError as exc:
            raise HTTPException(502, error_message(exc)) from None
        common_count = int(info.get('common_count') or 0)
        custom_count = int(info.get('custom_count') or 0)
        verified = record_system_chanjing_audio_verified(
            db, creds[0], common_count=common_count, custom_count=custom_count,
        )
        audit(db, user, '测试并开通禅境音频', f'common={common_count},custom={custom_count}')
        db.commit()
        return {
            'ok': True,
            'audio_verified': verified,
            'common_count': common_count,
            'custom_count': custom_count,
        }

    @app.get('/api/settings/chanjing-audio/voices')
    def list_admin_chanjing_audio_voices(page: int = Query(1, ge=1), user=Depends(current), db=Depends(get_db)):
        admin_only(user)
        creds = credentials_for(db)
        db.commit()
        try:
            with ChanjingClient(*creds) as service:
                common_voices = service.list_common_voices()
                try:
                    custom_voices, has_more_custom = service.list_all_customised_voices(page=page, page_size=20)
                except ChanjingError:
                    custom_voices, has_more_custom = [], False
        except ChanjingError as exc:
            raise HTTPException(502, error_message(exc)) from None
        ready_custom_count = len([v for v in custom_voices if v.get('ready')])
        verified = record_system_chanjing_audio_verified(
            db, creds[0], common_count=len(common_voices), custom_count=ready_custom_count,
        )
        db.commit()
        return {
            'audio_verified': verified,
            'common_voices': common_voices,
            'custom_voices': custom_voices,
            'has_more_custom': has_more_custom,
        }

    @app.post('/api/settings/chanjing-audio/clone')
    async def clone_admin_chanjing_voice(
        voice_name: str = Form(default=''),
        model_type: str = Form(default='cicada2.0'),
        authorized: bool = Form(default=False),
        reference_audio: UploadFile = File(...),
        user=Depends(current),
        db=Depends(get_db),
    ):
        admin_only(user)
        if not authorized:
            raise HTTPException(422, '请确认录音为本人或已获得声音授权')
        creds = credentials_for(db)
        db.commit()
        raw = await reference_audio.read(_MAX_CLONE_BYTES + 1)
        if not raw or len(raw) > _MAX_CLONE_BYTES:
            raise HTTPException(422, '录音文件须大于 0 且不超过 100 MB')
        ext = Path(reference_audio.filename or '').suffix.lower()
        if ext not in _ALLOWED_CLONE_EXTS:
            raise HTTPException(422, '仅支持 MP3、WAV、M4A 格式音频（建议 30 秒至 5 分钟清晰人声）')
        clean_name = (voice_name or '').strip()[:40] or (Path(reference_audio.filename or '定制音色').stem[:40] or '定制音色')
        try:
            with ChanjingClient(*creds) as service:
                voice_id = service.upload_and_create_customised_voice(
                    reference_audio.filename or f'sample{ext}',
                    raw,
                    name=clean_name,
                    model_type=model_type,
                )
        except ChanjingError as exc:
            raise HTTPException(502, error_message(exc)) from None
        audit(db, user, '提交禅境 OpenAPI 声音克隆任务', voice_id)
        db.commit()
        return {
            'voice_id': voice_id,
            'voice_name': clean_name,
            'source': 0,
            'voice_channel': 'openapi',
            'status': 1,
            'message': f'已提交禅境 OpenAPI 定制音色「{clean_name}」（ID: {voice_id}），制作完成后刷新音色列表即可一键设为默认并用于全部视频方案。',
        }

    @app.post('/api/my/chanjing-settings/audio/check')
    def check_my_chanjing_audio(user=Depends(current), db=Depends(get_db)):
        _, creds, source = effective_chanjing_settings(db, user, app.state.secrets)
        if not creds:
            raise HTTPException(409, '请先保存并启用个人禅境 App ID 与 Secret Key，或联系管理员在「系统设置 → 数字人」启用数字人')
        db.commit()
        try:
            with ChanjingClient(*creds) as service:
                info = service.check_audio_connection()
        except ChanjingError as exc:
            raise HTTPException(502, error_message(exc)) from None
        common_count = int(info.get('common_count') or 0)
        custom_count = int(info.get('custom_count') or 0)
        if source == 'personal':
            verified = record_user_chanjing_audio_verified(
                db, user.id, creds[0], common_count=common_count, custom_count=custom_count,
            )
        else:
            verified = record_system_chanjing_audio_verified(
                db, creds[0], common_count=common_count, custom_count=custom_count,
            )
        audit(db, user, '测试并开通个人禅境音频', f'source={source},common={common_count},custom={custom_count}')
        db.commit()
        return {
            'ok': True,
            'credential_source': source,
            'audio_verified': verified,
            'common_count': common_count,
            'custom_count': custom_count,
        }

    @app.get('/api/my/chanjing-settings/voices')
    def list_my_chanjing_voices(page: int = Query(1, ge=1), user=Depends(current), db=Depends(get_db)):
        _, creds, source = effective_chanjing_settings(db, user, app.state.secrets)
        if not creds:
            raise HTTPException(409, '请先保存并启用个人禅境 App ID 与 Secret Key，或联系管理员配置数字人凭证')
        db.commit()
        try:
            with ChanjingClient(*creds) as service:
                common_voices = service.list_common_voices()
                try:
                    custom_voices, has_more_custom = service.list_all_customised_voices(page=page, page_size=20)
                except ChanjingError:
                    custom_voices, has_more_custom = [], False
        except ChanjingError as exc:
            raise HTTPException(502, error_message(exc)) from None
        ready_custom_count = len([v for v in custom_voices if v.get('ready')])
        if source == 'personal':
            verified = record_user_chanjing_audio_verified(
                db, user.id, creds[0], common_count=len(common_voices), custom_count=ready_custom_count,
            )
        else:
            verified = record_system_chanjing_audio_verified(
                db, creds[0], common_count=len(common_voices), custom_count=ready_custom_count,
            )
        db.commit()
        return {
            'credential_source': source,
            'audio_verified': verified,
            'common_voices': common_voices,
            'custom_voices': custom_voices,
            'has_more_custom': has_more_custom,
        }

    @app.post('/api/my/chanjing-settings/voice/clone')
    async def clone_my_chanjing_voice(
        voice_name: str = Form(default=''),
        model_type: str = Form(default='cicada2.0'),
        authorized: bool = Form(default=False),
        reference_audio: UploadFile = File(...),
        user=Depends(current),
        db=Depends(get_db),
    ):
        if not authorized:
            raise HTTPException(422, '请确认录音为本人或已获得声音授权')
        _, creds, source = effective_chanjing_settings(db, user, app.state.secrets)
        if not creds:
            raise HTTPException(409, '请先保存并启用个人禅境 App ID 与 Secret Key，或联系管理员启用平台数字人')
        db.commit()
        raw = await reference_audio.read(_MAX_CLONE_BYTES + 1)
        if not raw or len(raw) > _MAX_CLONE_BYTES:
            raise HTTPException(422, '录音文件须大于 0 且不超过 100 MB')
        ext = Path(reference_audio.filename or '').suffix.lower()
        if ext not in _ALLOWED_CLONE_EXTS:
            raise HTTPException(422, '仅支持 MP3、WAV、M4A 格式音频（建议 30 秒至 5 分钟清晰人声）')
        clean_name = (voice_name or '').strip()[:40] or f'{user.name or user.username}禅境音色'[:40]
        try:
            with ChanjingClient(*creds) as service:
                voice_id = service.upload_and_create_customised_voice(
                    reference_audio.filename or f'sample{ext}',
                    raw,
                    name=clean_name,
                    model_type=model_type,
                )
        except ChanjingError as exc:
            raise HTTPException(502, error_message(exc)) from None
        audit(db, user, '提交个人禅境 OpenAPI 声音克隆任务', f'source={source},id={voice_id}')
        db.commit()
        return {
            'voice_id': voice_id,
            'voice_name': clean_name,
            'source': 0,
            'voice_channel': 'openapi',
            'status': 1,
            'message': f'已提交禅境 OpenAPI 定制音色「{clean_name}」（ID: {voice_id}），制作完成后刷新音色列表即可一键绑定并用于全部视频方案。',
        }

    @app.put('/api/my/chanjing-settings/voice')
    def bind_my_chanjing_voice(data: MyChanjingVoiceInput, user=Depends(current), db=Depends(get_db)):
        channel = data.voice_channel or (
            'main_site' if data.voice_source == 1
            else ('openapi' if data.voice_id.startswith('C-') else 'common')
        )
        if channel in ('main_site', 'openapi') and not data.confirmed:
            raise HTTPException(422, '请确认该定制音色为本人或已获得声音授权')
        _, creds, source = effective_chanjing_settings(db, user, app.state.secrets)
        if not creds:
            raise HTTPException(409, '请先保存并启用个人禅境 App ID 与 Secret Key，或联系管理员启用平台数字人')
        db.commit()
        common_count = 0
        custom_count = 0
        try:
            with ChanjingClient(*creds) as service:
                if channel == 'main_site':
                    item = public_voice(service, official_voice(service, data.voice_id, source=1))
                    item['source'] = 1
                    item['voice_channel'] = 'main_site'
                    custom_count = 1
                elif channel == 'openapi':
                    item = public_voice(service, official_voice(service, data.voice_id, source=0))
                    item['source'] = 0
                    item['voice_channel'] = 'openapi'
                    custom_count = 1
                else:
                    common_list = service.list_common_voices()
                    common_count = len(common_list)
                    matched = next((v for v in common_list if v.get('id') == data.voice_id), None)
                    if not matched:
                        raise HTTPException(409, '未在当前禅境账号的公共音色列表中找到该音色，请刷新音色列表后重试')
                    item = {
                        'id': matched['id'],
                        'name': matched.get('name') or matched['id'],
                        'source': 0,
                        'voice_channel': 'common',
                        **({'preview_url': matched['preview_url']} if matched.get('preview_url') else {}),
                    }
        except HTTPException:
            raise
        except ChanjingError as exc:
            status = 409 if 'status' in exc.details else 502
            raise HTTPException(status, error_message(exc)) from None

        db.connection().exec_driver_sql('BEGIN IMMEDIATE')
        db.refresh(user)
        _, latest_creds, latest_source = effective_chanjing_settings(db, user, app.state.secrets)
        if not user.active or latest_creds != creds:
            raise HTTPException(409, '账号或数字人配置已变更，请重新查询音色')
        key = binding_key(user.id)
        row = db.get(Record, key)
        voice = {
            'id': item['id'],
            'name': item['name'],
            'source': 1 if int(item.get('source', 0)) == 1 else 0,
            'voice_channel': item.get('voice_channel') or channel,
            **({'preview_url': item['preview_url']} if item.get('preview_url') else {}),
        }
        values = {**voice, 'app_id': creds[0]}
        if row is None:
            db.add(Record(id=key, kind='chanjing_voice', owner_id=user.id, payload=values))
        else:
            row.payload = values
            row.updated_at = now()
        if latest_source == 'personal':
            cfg_row = db.get(Record, user_chanjing_key(user.id))
            if cfg_row and isinstance(cfg_row.payload, dict):
                next_payload = {
                    **cfg_row.payload,
                    'voice_id': voice['id'],
                    'voice_name': voice['name'],
                    'voice_source': voice['source'],
                }
                if not _is_audio_verified_for_creds(next_payload, creds):
                    next_payload.update({
                        'audio_verified': True,
                        'audio_verified_app_id': creds[0],
                        'audio_common_count': max(int(next_payload.get('audio_common_count') or 0), common_count),
                        'audio_custom_count': max(int(next_payload.get('audio_custom_count') or 0), custom_count),
                        'audio_verified_at': now(),
                    })
                cfg_row.payload = next_payload
                cfg_row.updated_at = now()
        else:
            sys_row = db.get(Record, 'system-settings')
            sys_frame = dict((sys_row.payload or {}).get('framevideo') or {}) if sys_row else {}
            if not _is_audio_verified_for_creds(sys_frame, creds):
                record_system_chanjing_audio_verified(
                    db,
                    creds[0],
                    common_count=max(int(sys_frame.get('audio_common_count') or 0), common_count),
                    custom_count=max(int(sys_frame.get('audio_custom_count') or 0), custom_count),
                )
        audit(db, user, '绑定个人禅境声音', voice['id'])
        db.commit()
        if voice.get('preview_url'):
            prewarm_chanjing_preview_async(app.state.data_dir, str(voice['preview_url']))
        return {'voice': voice}

    @app.delete('/api/my/chanjing-settings/voice')
    def unbind_my_chanjing_voice(user=Depends(current), db=Depends(get_db)):
        removed_id = None
        if row := db.get(Record, binding_key(user.id)):
            removed_id = (row.payload or {}).get('id')
            db.delete(row)
        cfg_row = db.get(Record, user_chanjing_key(user.id))
        if cfg_row and isinstance(cfg_row.payload, dict) and any(
            cfg_row.payload.get(k) for k in ('voice_id', 'voice_name', 'voice_source')
        ):
            cfg_row.payload = {
                **cfg_row.payload,
                'voice_id': '',
                'voice_name': '',
                'voice_source': 0,
            }
            cfg_row.updated_at = now()
        if removed_id:
            audit(db, user, '解除个人禅境声音绑定', removed_id)
        db.commit()
        return {'voice': None}

    @app.get('/api/settings/framevideo/voice')
    def get_voice_binding(user=Depends(current), db=Depends(get_db)):
        admin_only(user)
        return {'voice': voice_binding(db, user, credentials_for(db, required=False))}

    @app.get('/api/settings/framevideo/voice/catalog')
    def official_voice_catalog(page: int = Query(1, ge=1), user=Depends(current), db=Depends(get_db)):
        admin_only(user)
        credentials = credentials_for(db)
        db.commit()
        path = '/list_customised_audio'
        try:
            with ChanjingClient(*credentials) as service:
                data, _ = service._call('POST', path, json={'source': 1, 'page': page, 'page_size': 20})
                data = object_data(data, path)
                items = data.get('list')
                pagination = data.get('page_info')
                if not isinstance(items, list):
                    raise ChanjingError('数字人服务未返回有效的定制音色列表', path=path)
                voices = [
                    public_voice(service, item)
                    for item in items
                    if isinstance(item, dict) and isinstance(item.get('id'), str)
                ]
                total_pages = pagination.get('total_page') if isinstance(pagination, dict) else None
        except ChanjingError as exc:
            raise HTTPException(502, error_message(exc)) from None
        return {'voices': voices, 'has_more': isinstance(total_pages, int) and page < total_pages}

    @app.put('/api/settings/framevideo/voice')
    def bind_voice(data: VoiceInput, user=Depends(current), db=Depends(get_db)):
        admin_only(user)
        if not data.confirmed:
            raise HTTPException(422, '请确认该音色为本人且已完成授权制作')
        credentials = credentials_for(db)
        db.commit()
        try:
            with ChanjingClient(*credentials) as service:
                item = public_voice(service, official_voice(service, data.voice_id, source=1))
        except ChanjingError as exc:
            status = 409 if 'status' in exc.details else 502
            raise HTTPException(status, error_message(exc)) from None
        db.connection().exec_driver_sql('BEGIN IMMEDIATE')
        db.refresh(user)
        admin_only(user)
        if not user.active or credentials_for(db) != credentials:
            raise HTTPException(409, '账号或数字人配置已变更，请重新查询')
        key = binding_key(user.id)
        row = db.get(Record, key)
        voice = {
            'id': item['id'],
            'name': item['name'],
            'source': 1,
            **({'preview_url': item['preview_url']} if item.get('preview_url') else {}),
        }
        values = {**voice, 'app_id': credentials[0]}
        if row is None:
            db.add(Record(id=key, kind='chanjing_voice', owner_id=user.id, payload=values))
        else:
            row.payload = values
            row.updated_at = now()
        audit(db, user, '绑定数字人本人声音', voice['id'])
        return {'voice': voice}

    @app.delete('/api/settings/framevideo/voice')
    def unbind_voice(user=Depends(current), db=Depends(get_db)):
        admin_only(user)
        if row := db.get(Record, binding_key(user.id)):
            db.delete(row)
            audit(db, user, '解除数字人本人声音绑定', row.payload['id'])
        return {'voice': None}

    @app.get('/api/chanjing/preview-audio')
    def proxy_chanjing_preview_audio(
        url: str = Query(..., min_length=1, max_length=1500),
        voice_id: str = Query('', max_length=120),
        voice_source: int = Query(0),
        refresh: bool = Query(False),
        user=Depends(current),
        db=Depends(get_db),
    ):
        """Same-origin cached audio proxy for Chanjing voice samples with Range/Content-Type support and auto-refresh."""
        checked_url = _verify_chanjing_preview_url(url)
        cache_dir = Path(app.state.data_dir) / _PREVIEW_CACHE_DIR
        cache_dir.mkdir(parents=True, exist_ok=True)
        digest = _preview_cache_digest(checked_url)
        meta_path = cache_dir / f'{digest}.json'

        if not refresh and meta_path.is_file():
            try:
                meta = json.loads(meta_path.read_text(encoding='utf-8'))
                cached_file = cache_dir / str(meta.get('filename') or '')
                age = time.time() - float(meta.get('saved_at') or 0)
                if cached_file.is_file() and cached_file.stat().st_size >= 16 and age < _PREVIEW_CACHE_TTL_SECONDS:
                    return FileResponse(
                        cached_file,
                        media_type=str(meta.get('content_type') or 'audio/mpeg'),
                        headers={'Cache-Control': 'private, max-age=3600'},
                    )
            except (OSError, ValueError, TypeError):
                pass

        transport = getattr(app.state, 'chanjing_preview_transport', None)
        active_url = checked_url
        try:
            if refresh and voice_id:
                refreshed = _refresh_live_chanjing_preview_url(db, user, app.state.secrets, voice_id, voice_source)
                if refreshed:
                    active_url = refreshed
            raw, header_ct = _download_chanjing_preview_bytes(active_url, transport=transport)
        except HTTPException:
            if voice_id and active_url == checked_url:
                refreshed = _refresh_live_chanjing_preview_url(db, user, app.state.secrets, voice_id, voice_source)
                if refreshed and refreshed != checked_url:
                    raw, header_ct = _download_chanjing_preview_bytes(refreshed, transport=transport)
                    active_url = refreshed
                else:
                    raise
            else:
                raise

        content_type, ext, needs_transcode = _sniff_preview_audio(raw, active_url, header_ct)
        if needs_transcode:
            mp3_bytes = _transcode_preview_to_mp3(raw, ext, cache_dir, digest)
            if mp3_bytes:
                raw, content_type, ext = mp3_bytes, 'audio/mpeg', '.mp3'

        filename = f'{digest}{ext}'
        data_path = cache_dir / filename
        tmp_path = cache_dir / f'.tmp-{filename}'
        tmp_path.write_bytes(raw)
        tmp_path.replace(data_path)
        meta_path.write_text(
            json.dumps({
                'filename': filename,
                'content_type': content_type,
                'saved_at': time.time(),
            }),
            encoding='utf-8',
        )
        return FileResponse(
            data_path,
            media_type=content_type,
            headers={'Cache-Control': 'private, max-age=3600'},
        )
