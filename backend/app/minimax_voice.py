"""Per-user MiniMax voice cloning (strictly isolated) and admin overview/check endpoints."""
from pathlib import Path
import re
from uuid import uuid4

from fastapi import Depends, File, Form, HTTPException, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select

from .db import Record, User, live_record, now
from .integrations.common import IntegrationError
from .integrations.minimax_tts import (
    CLONE_AUDIO_LIMIT,
    CLONE_MIME_TYPES,
    DEFAULT_BASE_URL,
    DEFAULT_MODEL,
    MiniMaxTTSClient,
    configured_api_key,
    minimax_ready,
    validate_base_url,
    validate_voice_id,
)
from .security import admin_only

VOICE_KIND = 'user_minimax_voice'
MAX_VOICES_PER_USER = 20
PREVIEW_SAMPLE_TEXT = '你好，这是我的专属克隆音色试听效果。'


def minimax_settings(db) -> dict:
    row = db.get(Record, 'system-settings')
    return dict((row.payload or {}).get('minimax_tts') or {}) if row else {}


def _voice_view(row: Record) -> dict:
    p = row.payload or {}
    vid = (p.get('voice_id') or '').strip()
    return {
        'id': row.id,
        'voice_id': vid,
        'voice_name': (p.get('voice_name') or '').strip() or vid,
        'is_default': bool(p.get('is_default')),
        'source': p.get('source') or 'cloned',
        'owner_id': row.owner_id,
        'created_at': row.created_at,
        'updated_at': row.updated_at,
    }


def _user_voice_rows(db, owner_id: str) -> list[Record]:
    rows = [
        r for r in db.scalars(select(Record).where(Record.kind == VOICE_KIND, Record.owner_id == owner_id))
        if live_record(r, VOICE_KIND) and (r.payload or {}).get('voice_id')
    ]
    rows.sort(
        key=lambda r: (
            0 if (r.payload or {}).get('is_default') else 1,
            str(r.updated_at or ''),
            str(r.created_at or ''),
        ),
    )
    # Keep default first, others newest-first
    defaults = [r for r in rows if (r.payload or {}).get('is_default')]
    others = [r for r in rows if not (r.payload or {}).get('is_default')]
    defaults.sort(key=lambda r: (str(r.updated_at or ''), str(r.created_at or '')), reverse=True)
    others.sort(key=lambda r: (str(r.updated_at or ''), str(r.created_at or '')), reverse=True)
    return defaults + others


def list_user_voices(db, user: User, *, include_admin_legacy: bool = True) -> list[dict]:
    """Return ONLY this user's own cloned voices.

    Non-admin users NEVER see or inherit admin/system cloned voices or other users' voices.
    """
    rows = _user_voice_rows(db, user.id)
    voices = [_voice_view(r) for r in rows]
    if include_admin_legacy and user.role == 'admin' and not voices:
        cfg = minimax_settings(db)
        legacy_vid = (cfg.get('voice_id') or '').strip()
        if legacy_vid:
            legacy_name = (cfg.get('voice_name') or '').strip() or legacy_vid
            voices.append({
                'id': 'legacy-admin',
                'voice_id': legacy_vid,
                'voice_name': legacy_name,
                'is_default': True,
                'source': 'legacy_system',
                'owner_id': user.id,
                'created_at': None,
                'updated_at': None,
            })
    return voices


def default_user_voice(db, user: User) -> dict | None:
    voices = list_user_voices(db, user)
    if not voices:
        return None
    for v in voices:
        if v.get('is_default'):
            return v
    return voices[0]


def resolve_voice_for_user(db, user: User, record_id: str | None = None) -> dict | None:
    """Resolve a cloned voice strictly belonging to `user`.

    Raises 403 if a user attempts to reference another user's voice record.
    """
    cleaned_id = (record_id or '').strip()
    if not cleaned_id:
        return default_user_voice(db, user)
    if cleaned_id == 'legacy-admin':
        if user.role != 'admin':
            raise HTTPException(403, '无权使用其他用户的克隆声音')
        return default_user_voice(db, user)
    row = db.get(Record, cleaned_id)
    if not live_record(row, VOICE_KIND):
        raise HTTPException(404, '所选克隆音色不存在或已被删除')
    if row.owner_id != user.id:
        raise HTTPException(403, '无权使用其他用户的克隆声音')
    return _voice_view(row)


def _check_voice_id_available(db, voice_id: str, owner_id: str, *, allow_system_match: bool = False) -> None:
    for r in db.scalars(select(Record).where(Record.kind == VOICE_KIND)):
        if not live_record(r, VOICE_KIND):
            continue
        if (r.payload or {}).get('voice_id') == voice_id and r.owner_id != owner_id:
            raise HTTPException(409, '该音色 ID 已被其他用户占用，请更换其他 ID 或留空自动生成')
    if not allow_system_match:
        sys_vid = (minimax_settings(db).get('voice_id') or '').strip()
        if sys_vid and sys_vid == voice_id:
            raise HTTPException(409, '该音色 ID 已被系统占用，请更换其他 ID 或留空自动生成')


def upsert_user_voice(
    db,
    owner: User,
    voice_id: str,
    voice_name: str,
    *,
    set_default: bool = True,
    source: str = 'cloned',
) -> Record:
    _check_voice_id_available(db, voice_id, owner.id, allow_system_match=(owner.role == 'admin'))
    own_rows = _user_voice_rows(db, owner.id)
    existing = next((r for r in own_rows if (r.payload or {}).get('voice_id') == voice_id), None)
    if existing is None and len(own_rows) >= MAX_VOICES_PER_USER:
        raise HTTPException(409, f'每个账号最多保存 {MAX_VOICES_PER_USER} 个克隆声音，请先删除不再使用的音色')

    make_default = set_default or not own_rows
    if make_default:
        for r in own_rows:
            if existing is not None and r.id == existing.id:
                continue
            if (r.payload or {}).get('is_default'):
                r.payload = {**(r.payload or {}), 'is_default': False}
                r.updated_at = now()

    cleaned_name = (voice_name or '').strip()[:80] or voice_id
    if existing is not None:
        existing.payload = {
            **(existing.payload or {}),
            'voice_id': voice_id,
            'voice_name': cleaned_name,
            'is_default': make_default or bool((existing.payload or {}).get('is_default')),
            'source': source or (existing.payload or {}).get('source') or 'cloned',
        }
        existing.updated_at = now()
        return existing

    rec = Record(
        id=f'umv_{uuid4().hex[:20]}',
        kind=VOICE_KIND,
        owner_id=owner.id,
        payload={
            'voice_id': voice_id,
            'voice_name': cleaned_name,
            'is_default': make_default,
            'source': source,
        },
    )
    db.add(rec)
    db.flush()
    return rec


def _sync_admin_system_voice(db, voice_id: str | None, voice_name: str | None) -> None:
    row = db.get(Record, 'system-settings')
    payload = dict(row.payload or {}) if row else {}
    section = dict(payload.get('minimax_tts') or {})
    if voice_id:
        section['voice_id'] = voice_id
        section['voice_name'] = (voice_name or '').strip() or voice_id
    else:
        section.pop('voice_id', None)
        section.pop('voice_name', None)
    payload['minimax_tts'] = section
    if row is None:
        db.add(Record(id='system-settings', kind='settings', payload=payload))
    else:
        row.payload = payload
        row.updated_at = now()


def _generate_personal_voice_id(user_id: str) -> str:
    prefix = re.sub(r'[^A-Za-z0-9]', '', str(user_id or ''))[:8] or 'usr'
    return f'u{prefix}_{uuid4().hex[:12]}'


def list_all_voices_for_admin(db, admin_user: User) -> list[dict]:
    users_by_id = {u.id: u for u in db.scalars(select(User))}
    teams_by_id = {
        t.id: str((t.payload or {}).get('name') or '')
        for t in db.scalars(select(Record).where(Record.kind == 'teams'))
    }
    rows = [
        r for r in db.scalars(select(Record).where(Record.kind == VOICE_KIND))
        if live_record(r, VOICE_KIND) and (r.payload or {}).get('voice_id')
    ]
    seen_vids: set[str] = set()
    items: list[dict] = []
    for r in rows:
        base = _voice_view(r)
        seen_vids.add(base['voice_id'])
        owner = users_by_id.get(r.owner_id)
        items.append({
            **base,
            'owner_name': (owner.name if owner else '已删除用户') or (owner.username if owner else '未知'),
            'owner_username': owner.username if owner else '',
            'owner_role': owner.role if owner else 'unknown',
            'team_name': teams_by_id.get(owner.team_id, '') if owner and owner.team_id else '',
            'is_self': r.owner_id == admin_user.id,
        })

    # Include legacy system-settings default voice (if any) attributed to admin when not yet stored as a record
    cfg = minimax_settings(db)
    legacy_vid = (cfg.get('voice_id') or '').strip()
    if legacy_vid and legacy_vid not in seen_vids:
        legacy_name = (cfg.get('voice_name') or '').strip() or legacy_vid
        items.append({
            'id': 'legacy-admin',
            'voice_id': legacy_vid,
            'voice_name': legacy_name,
            'is_default': True,
            'source': 'legacy_system',
            'owner_id': admin_user.id,
            'owner_name': admin_user.name or admin_user.username,
            'owner_username': admin_user.username,
            'owner_role': admin_user.role,
            'team_name': teams_by_id.get(admin_user.team_id, '') if admin_user.team_id else '',
            'is_self': True,
            'created_at': None,
            'updated_at': None,
        })

    items.sort(
        key=lambda it: (
            0 if it['is_self'] else 1,
            str(it.get('owner_name') or ''),
            0 if it.get('is_default') else 1,
            str(it.get('updated_at') or ''),
        ),
    )
    return items


class VoicePatchInput(BaseModel):
    voice_name: str | None = Field(default=None, max_length=80)
    is_default: bool | None = None


class VoicePreviewInput(BaseModel):
    text: str | None = Field(default=None, max_length=120)


def register(app, get_db, current, audit):
    def build_client(db, *, require_enabled: bool = False):
        cfg = minimax_settings(db)
        if require_enabled and not minimax_ready(cfg, app.state.secrets):
            raise HTTPException(409, '音频服务尚未启用或未配置，请联系管理员在「系统设置 → 音频配置」开启')
        try:
            api_key = configured_api_key(cfg, app.state.secrets)
            if not api_key:
                raise IntegrationError('请先保存音频服务 API Key')
            base_url = validate_base_url(cfg.get('base_url') or DEFAULT_BASE_URL)
        except (IntegrationError, ValueError) as exc:
            raise HTTPException(409, str(exc)) from None
        return MiniMaxTTSClient(
            api_key,
            base_url,
            group_id=cfg.get('group_id') or '',
            model=cfg.get('model') or DEFAULT_MODEL,
        )

    def _read_clone_upload(reference_audio: UploadFile, authorized: bool) -> tuple[str, bytes]:
        if not authorized:
            raise HTTPException(422, '请确认这是本人录音或已获得声音权利人授权')
        filename = reference_audio.filename or 'voice-sample.mp3'
        ext = Path(filename).suffix.lower()
        if ext not in CLONE_MIME_TYPES:
            raise HTTPException(422, '参考音频支持 MP3、M4A、WAV 格式')
        content = reference_audio.file.read(CLONE_AUDIO_LIMIT + 1)
        if not 0 < len(content) <= CLONE_AUDIO_LIMIT:
            raise HTTPException(422, '参考音频须大于 0 且不超过 20 MB')
        return filename, content

    # ---------- Personal per-user voice clone endpoints (strictly isolated) ----------

    @app.get('/api/my/voice-clone')
    def get_my_voice_clone(user=Depends(current), db=Depends(get_db)):
        cfg = minimax_settings(db)
        ready = minimax_ready(cfg, app.state.secrets)
        voices = list_user_voices(db, user)
        default_v = next((v for v in voices if v.get('is_default')), voices[0] if voices else None)
        return {
            'service_ready': ready,
            'enabled': bool(cfg.get('enabled')),
            'model': (cfg.get('model') or DEFAULT_MODEL) if ready else '',
            'max_voices': MAX_VOICES_PER_USER,
            'voices': voices,
            'default_voice': default_v,
        }

    @app.post('/api/my/voice-clone')
    def create_my_voice_clone(
        reference_audio: UploadFile = File(...),
        voice_name: str = Form('', max_length=80),
        voice_id: str = Form('', max_length=256),
        authorized: bool = Form(False),
        user=Depends(current),
        db=Depends(get_db),
    ):
        filename, content = _read_clone_upload(reference_audio, authorized)
        target_voice_id = (voice_id or '').strip() or _generate_personal_voice_id(user.id)
        try:
            target_voice_id = validate_voice_id(target_voice_id, for_clone=True)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

        # Pre-check availability and per-user cap before calling remote MiniMax API
        _check_voice_id_available(db, target_voice_id, user.id, allow_system_match=(user.role == 'admin'))
        own_rows = _user_voice_rows(db, user.id)
        is_existing = any((r.payload or {}).get('voice_id') == target_voice_id for r in own_rows)
        if not is_existing and len(own_rows) >= MAX_VOICES_PER_USER:
            raise HTTPException(409, f'每个账号最多保存 {MAX_VOICES_PER_USER} 个克隆声音，请先删除不再使用的音色')

        client = build_client(db, require_enabled=(user.role != 'admin'))
        db.commit()
        try:
            with client:
                file_id = client.upload_clone_audio(filename, content)
                client.clone_voice(file_id, target_voice_id)
        except IntegrationError as exc:
            raise HTTPException(502, str(exc)) from None

        cleaned_name = (voice_name or '').strip() or Path(filename).stem[:40] or target_voice_id
        db.connection().exec_driver_sql('BEGIN IMMEDIATE')
        db.refresh(user)
        if not user.active:
            raise HTTPException(403, '账号已停用')
        rec = upsert_user_voice(db, user, target_voice_id, cleaned_name, set_default=True, source='cloned')
        if user.role == 'admin':
            _sync_admin_system_voice(db, target_voice_id, cleaned_name)
        audit(db, user, '克隆并保存个人音频音色', target_voice_id)
        return _voice_view(rec)

    @app.patch('/api/my/voice-clone/{record_id}')
    def update_my_voice_clone(
        record_id: str,
        data: VoicePatchInput,
        user=Depends(current),
        db=Depends(get_db),
    ):
        row = db.get(Record, record_id)
        if not live_record(row, VOICE_KIND) or row.owner_id != user.id:
            raise HTTPException(404, '音色记录不存在')
        payload = dict(row.payload or {})
        if data.voice_name is not None:
            cleaned = data.voice_name.strip()
            if not cleaned:
                raise HTTPException(422, '音色名称不能为空')
            payload['voice_name'] = cleaned[:80]
        if data.is_default is True:
            for other in _user_voice_rows(db, user.id):
                if other.id != row.id and (other.payload or {}).get('is_default'):
                    other.payload = {**(other.payload or {}), 'is_default': False}
                    other.updated_at = now()
            payload['is_default'] = True
        row.payload = payload
        row.updated_at = now()
        if user.role == 'admin' and payload.get('is_default'):
            _sync_admin_system_voice(db, payload.get('voice_id'), payload.get('voice_name'))
        audit(db, user, '更新个人克隆音色', payload.get('voice_id') or record_id)
        return _voice_view(row)

    @app.delete('/api/my/voice-clone/{record_id}')
    def delete_my_voice_clone(
        record_id: str,
        user=Depends(current),
        db=Depends(get_db),
    ):
        if record_id == 'legacy-admin':
            admin_only(user)
            _sync_admin_system_voice(db, None, None)
            audit(db, user, '清除系统默认克隆音色', 'legacy-admin')
            return {'ok': True}
        row = db.get(Record, record_id)
        if not live_record(row, VOICE_KIND):
            raise HTTPException(404, '音色记录不存在')
        if row.owner_id != user.id and user.role != 'admin':
            raise HTTPException(404, '音色记录不存在')
        owner_id = row.owner_id
        was_default = bool((row.payload or {}).get('is_default'))
        deleted_vid = (row.payload or {}).get('voice_id') or record_id
        db.delete(row)
        db.flush()

        remaining = _user_voice_rows(db, owner_id)
        new_default = None
        if was_default and remaining:
            first = remaining[0]
            first.payload = {**(first.payload or {}), 'is_default': True}
            first.updated_at = now()
            new_default = first

        if owner_id == user.id and user.role == 'admin':
            sys_vid = (minimax_settings(db).get('voice_id') or '').strip()
            if sys_vid == deleted_vid:
                if new_default:
                    _sync_admin_system_voice(
                        db,
                        (new_default.payload or {}).get('voice_id'),
                        (new_default.payload or {}).get('voice_name'),
                    )
                else:
                    _sync_admin_system_voice(db, None, None)
        audit(db, user, '删除克隆音色', deleted_vid)
        return {'ok': True}

    @app.post('/api/my/voice-clone/{record_id}/preview')
    def preview_voice_clone(
        record_id: str,
        data: VoicePreviewInput | None = None,
        user=Depends(current),
        db=Depends(get_db),
    ):
        if record_id == 'legacy-admin':
            if user.role != 'admin':
                raise HTTPException(404, '音色记录不存在')
            target_vid = (minimax_settings(db).get('voice_id') or '').strip()
            if not target_vid:
                raise HTTPException(404, '音色记录不存在')
        else:
            row = db.get(Record, record_id)
            if not live_record(row, VOICE_KIND):
                raise HTTPException(404, '音色记录不存在')
            if row.owner_id != user.id and user.role != 'admin':
                raise HTTPException(404, '音色记录不存在')
            target_vid = ((row.payload or {}).get('voice_id') or '').strip()
            if not target_vid:
                raise HTTPException(404, '音色记录不存在')

        sample_text = ((data.text if data else None) or '').strip() or PREVIEW_SAMPLE_TEXT
        client = build_client(db, require_enabled=(user.role != 'admin'))
        db.commit()
        try:
            with client:
                mp3_bytes = client.synthesize_audio_bytes(sample_text, target_vid)
        except IntegrationError as exc:
            raise HTTPException(502, str(exc)) from None
        return Response(content=mp3_bytes, media_type='audio/mpeg')

    # ---------- Admin-only settings & all-users voice overview endpoints ----------

    @app.get('/api/settings/minimax-tts/voices')
    def list_all_minimax_voices(user=Depends(current), db=Depends(get_db)):
        admin_only(user)
        return {'voices': list_all_voices_for_admin(db, user)}

    @app.post('/api/settings/minimax-tts/check')
    def check_minimax_connection(user=Depends(current), db=Depends(get_db)):
        admin_only(user)
        client = build_client(db)
        db.commit()
        try:
            with client:
                result = client.check_connection()
        except IntegrationError as exc:
            raise HTTPException(502, str(exc)) from None
        return result

    @app.post('/api/settings/minimax-tts/clone')
    def clone_minimax_voice(
        reference_audio: UploadFile = File(...),
        voice_name: str = Form('', max_length=80),
        voice_id: str = Form('', max_length=256),
        authorized: bool = Form(False),
        user=Depends(current),
        db=Depends(get_db),
    ):
        admin_only(user)
        filename, content = _read_clone_upload(reference_audio, authorized)
        target_voice_id = (voice_id or '').strip() or f'acq_{uuid4().hex[:16]}'
        try:
            target_voice_id = validate_voice_id(target_voice_id, for_clone=True)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        _check_voice_id_available(db, target_voice_id, user.id, allow_system_match=True)
        client = build_client(db)
        db.commit()
        try:
            with client:
                file_id = client.upload_clone_audio(filename, content)
                client.clone_voice(file_id, target_voice_id)
        except IntegrationError as exc:
            raise HTTPException(502, str(exc)) from None

        cleaned_name = (voice_name or '').strip() or Path(filename).stem[:40] or target_voice_id
        db.connection().exec_driver_sql('BEGIN IMMEDIATE')
        db.refresh(user)
        admin_only(user)
        upsert_user_voice(db, user, target_voice_id, cleaned_name, set_default=True, source='cloned')
        _sync_admin_system_voice(db, target_voice_id, cleaned_name)
        audit(db, user, '克隆并保存音频音色', target_voice_id)
        return {'voice_id': target_voice_id, 'voice_name': cleaned_name}
