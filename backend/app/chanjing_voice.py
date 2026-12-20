"""Chanjing audio configuration, voice catalog, and per-user personal voice bindings."""
from fastapi import Depends, HTTPException, Query
from pydantic import BaseModel, Field

from .chanjing_person import effective_chanjing_settings, get_user_chanjing_config
from .db import Record, now
from .integrations.chanjing import (
    ChanjingClient,
    ChanjingError,
    configured_credentials,
    error_message,
    object_data,
)
from .security import admin_only


def binding_key(user_id):
    return f'chanjing-voice:{user_id}'


def chanjing_audio_settings(db) -> dict:
    row = db.get(Record, 'system-settings')
    return dict((row.payload or {}).get('chanjing_audio') or {}) if row else {}


def _decrypt_creds(cfg: dict, secrets, *, fallback: bool = False):
    try:
        creds = configured_credentials(cfg, secrets, fallback=fallback)
    except (ChanjingError, OSError):
        return ()
    return creds if creds and all(creds) else ()


def chanjing_audio_credentials_for_admin(db, secrets) -> tuple[tuple[str, str] | tuple[()], str]:
    """Resolve credentials for admin Chanjing Audio testing/browsing: own creds first, else Digital Human creds."""
    from .pixel_media import framevideo_credentials_for_config, framevideo_settings

    sys_audio = chanjing_audio_settings(db)
    if sys_audio.get('app_id') and sys_audio.get('secret_key_encrypted'):
        creds = _decrypt_creds(sys_audio, secrets, fallback=False)
        if creds:
            return creds, 'chanjing_audio'
    fv_creds = framevideo_credentials_for_config(secrets, framevideo_settings(db))
    if fv_creds:
        return fv_creds, 'framevideo'
    return (), 'none'


def effective_chanjing_audio_settings(db, user, secrets):
    """Resolve effective Chanjing Audio config/credentials for video generation.

    Priority:
    1. User's personal Chanjing config when personal `audio_enabled` is True and personal creds are valid.
    2. System `chanjing_audio` config when `enabled` is True (using its own creds, or falling back to
       user's personal Chanjing creds, or system Digital Human `framevideo` creds).
    """
    from .pixel_media import framevideo_credentials_for_config, framevideo_settings

    if user is not None:
        personal = get_user_chanjing_config(db, getattr(user, 'id', None))
        if personal.get('audio_enabled') and personal.get('app_id') and personal.get('secret_key_encrypted'):
            creds = _decrypt_creds(personal, secrets, fallback=False)
            if creds:
                return {
                    'enabled': True,
                    'voice_id': str(personal.get('voice_id') or '').strip(),
                    'voice_name': str(personal.get('voice_name') or '').strip(),
                    'voice_source': 1 if int(personal.get('voice_source') or 0) == 1 else 0,
                }, creds, 'personal'

    sys_audio = chanjing_audio_settings(db)
    if sys_audio.get('enabled'):
        if sys_audio.get('app_id') and sys_audio.get('secret_key_encrypted'):
            creds = _decrypt_creds(sys_audio, secrets, fallback=False)
            if creds:
                return sys_audio, creds, 'chanjing_audio'
        if user is not None:
            personal = get_user_chanjing_config(db, getattr(user, 'id', None))
            if personal.get('enabled') and personal.get('app_id') and personal.get('secret_key_encrypted'):
                creds = _decrypt_creds(personal, secrets, fallback=False)
                if creds:
                    return sys_audio, creds, 'personal'
        fv_creds = framevideo_credentials_for_config(secrets, framevideo_settings(db))
        if fv_creds:
            return sys_audio, fv_creds, 'framevideo'

    return sys_audio, (), 'none'


def resolve_chanjing_audio_credentials_for_job(db, user_id: str | None, scope: str | None, secrets):
    """Resolve Chanjing Audio credentials inside the background worker matching the job's credential scope."""
    from .pixel_media import framevideo_credentials_for_config, framevideo_settings

    if scope == 'personal' and user_id:
        personal = get_user_chanjing_config(db, user_id)
        if (personal.get('audio_enabled') or personal.get('enabled')) and personal.get('app_id') and personal.get('secret_key_encrypted'):
            creds = _decrypt_creds(personal, secrets, fallback=False)
            if creds:
                return creds
        return ()

    sys_audio = chanjing_audio_settings(db)
    if not sys_audio.get('enabled'):
        return ()
    if scope == 'chanjing_audio' or (sys_audio.get('app_id') and sys_audio.get('secret_key_encrypted')):
        creds = _decrypt_creds(sys_audio, secrets, fallback=False)
        if creds:
            return creds
    return framevideo_credentials_for_config(secrets, framevideo_settings(db))


def voice_binding(db, user, credentials):
    if user.role != 'admin' or not credentials:
        return None
    row = db.get(Record, binding_key(user.id))
    if row and row.payload.get('app_id') == credentials[0]:
        return {
            'id': row.payload['id'],
            'name': row.payload['name'],
            'source': row.payload.get('source', 1),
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
    return {
        'id': item['id'],
        'name': service._safe(item.get('name')) or '本人声音',
        'status': item.get('status'),
        'ready': ready_voice(item),
        'reason': service._safe(item.get('err_msg') or item.get('err_reason') or item.get('reason')),
        'source': 1,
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


def register(app, get_db, current, audit):
    from .pixel_media import framevideo_credentials, framevideo_settings

    def credentials_for(db, *, required=True):
        credentials = framevideo_credentials(app, framevideo_settings(db))
        if not credentials and required:
            raise HTTPException(409, '请先保存数字人的 App ID 和 Secret Key')
        return credentials

    @app.post('/api/settings/chanjing-audio/check')
    def check_chanjing_audio(user=Depends(current), db=Depends(get_db)):
        admin_only(user)
        creds, source = chanjing_audio_credentials_for_admin(db, app.state.secrets)
        if not creds:
            raise HTTPException(409, '请先填写并保存禅境音频的 App ID / Secret Key（或在「数字人」中配置禅境凭证）')
        db.commit()
        try:
            with ChanjingClient(*creds) as service:
                info = service.check_audio_connection()
                try:
                    custom_voices, _ = service.list_customised_voices(page=1, page_size=20)
                except ChanjingError:
                    custom_voices = []
        except ChanjingError as exc:
            raise HTTPException(502, error_message(exc)) from None
        return {
            'ok': True,
            'credential_source': source,
            'common_count': info.get('common_count', 0),
            'custom_count': len([v for v in custom_voices if v.get('ready')]),
        }

    @app.get('/api/settings/chanjing-audio/voices')
    def list_admin_chanjing_audio_voices(page: int = Query(1, ge=1), user=Depends(current), db=Depends(get_db)):
        admin_only(user)
        creds, source = chanjing_audio_credentials_for_admin(db, app.state.secrets)
        if not creds:
            raise HTTPException(409, '请先填写并保存禅境音频的 App ID / Secret Key（或在「数字人」中配置禅境凭证）')
        db.commit()
        try:
            with ChanjingClient(*creds) as service:
                common_voices = service.list_common_voices()
                try:
                    custom_voices, has_more_custom = service.list_customised_voices(page=page, page_size=20)
                except ChanjingError:
                    custom_voices, has_more_custom = [], False
        except ChanjingError as exc:
            raise HTTPException(502, error_message(exc)) from None
        return {
            'credential_source': source,
            'common_voices': common_voices,
            'custom_voices': custom_voices,
            'has_more_custom': has_more_custom,
        }

    @app.get('/api/my/chanjing-settings/voices')
    def list_my_chanjing_voices(page: int = Query(1, ge=1), user=Depends(current), db=Depends(get_db)):
        _, creds, source = effective_chanjing_settings(db, user, app.state.secrets)
        if not creds:
            _, creds, source = effective_chanjing_audio_settings(db, user, app.state.secrets)
        if not creds:
            raise HTTPException(409, '请先保存并启用个人禅境 App ID 与 Secret Key，或联系管理员配置禅境凭证')
        db.commit()
        try:
            with ChanjingClient(*creds) as service:
                common_voices = service.list_common_voices()
                try:
                    custom_voices, has_more_custom = service.list_customised_voices(page=page, page_size=20)
                except ChanjingError:
                    custom_voices, has_more_custom = [], False
        except ChanjingError as exc:
            raise HTTPException(502, error_message(exc)) from None
        return {
            'credential_source': source,
            'common_voices': common_voices,
            'custom_voices': custom_voices,
            'has_more_custom': has_more_custom,
        }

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
