"""Per-user bindings to personal avatars certified on the Chanjing site."""
from fastapi import Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select

from .db import Record, User, now
from .integrations.chanjing import ChanjingClient, ChanjingError, configured_credentials, error_message, object_data
from .security import admin_only


USER_CHANJING_KIND = 'user_chanjing_settings'


def user_chanjing_key(user_id: str) -> str:
    return f'user-chanjing-settings:{user_id}'


def get_user_chanjing_config(db, user_id: str | None) -> dict:
    if not user_id:
        return {}
    row = db.get(Record, user_chanjing_key(user_id))
    if not row or not isinstance(row.payload, dict):
        return {}
    return dict(row.payload)


def mask_user_chanjing_config(cfg: dict) -> dict:
    verified = bool(
        cfg.get('audio_verified')
        and str(cfg.get('audio_verified_app_id') or '').strip() == str(cfg.get('app_id') or '').strip()
        and (int(cfg.get('audio_common_count') or 0) + int(cfg.get('audio_custom_count') or 0)) > 0
    )
    return {
        'app_id': str(cfg.get('app_id') or '').strip(),
        'secret_key_configured': bool(cfg.get('secret_key_encrypted')),
        'enabled': bool(cfg.get('enabled', False)),
        'audio_verified': verified,
        'audio_common_count': int(cfg.get('audio_common_count') or 0) if verified else 0,
        'audio_custom_count': int(cfg.get('audio_custom_count') or 0) if verified else 0,
        'voice_id': str(cfg.get('voice_id') or '').strip(),
        'voice_name': str(cfg.get('voice_name') or '').strip(),
        'voice_source': 1 if int(cfg.get('voice_source') or 0) == 1 else 0,
    }


def effective_chanjing_settings(db, user, secrets, *, agent: bool = False):
    """Resolve effective Chanjing config/credentials for `user`: personal isolated config first, then system fallback."""
    from .pixel_media import framevideo_credentials_for_config, framevideo_settings

    if user is not None:
        personal = get_user_chanjing_config(db, getattr(user, 'id', None))
        if personal.get('enabled') and personal.get('app_id') and personal.get('secret_key_encrypted'):
            try:
                creds = configured_credentials(personal, secrets, fallback=False)
            except (ChanjingError, OSError):
                creds = ()
            if creds and all(creds):
                return personal, creds, 'personal'

    # System fallback (admin-configured digital human)
    direct_sys = framevideo_settings(db)
    agent_sys = framevideo_settings(db, agent=True)
    sys_cfg = agent_sys if agent else direct_sys
    sys_enabled = bool(direct_sys.get('enabled') or agent_sys.get('enabled'))
    if sys_enabled:
        creds = framevideo_credentials_for_config(secrets, sys_cfg, agent=agent)
        if creds and all(creds):
            return sys_cfg, creds, 'system'
    return sys_cfg, (), 'none'


def binding_key(user_id):
    return f'chanjing-person:{user_id}'


def system_person_binding(db, credentials):
    """Return an active admin's bound digital human for system-level sharing with non-admin users."""
    if not credentials:
        return None
    admin_ids = set(db.scalars(select(User.id).where(User.role == 'admin', User.active.is_(True))))
    if not admin_ids:
        return None
    rows = list(db.scalars(
        select(Record).where(Record.kind == 'chanjing_person').order_by(Record.updated_at.desc())
    ))
    for row in rows:
        if row.owner_id in admin_ids and row.payload.get('app_id') == credentials[0]:
            return {key: row.payload[key] for key in ('id', 'name')}
    return None


def person_binding(db, user, credentials, *, allow_system_fallback=False):
    if not credentials:
        return None
    if user is not None:
        row = db.get(Record, binding_key(user.id))
        if row and row.payload.get('app_id') == credentials[0]:
            return {key: row.payload[key] for key in ('id', 'name')}
    if allow_system_fallback:
        return system_person_binding(db, credentials)
    return None


def ready_person(item):
    return (type(item.get('status')) is int and item['status'] == 2
            and type(item.get('is_open')) is int and item['is_open'] == 1
            and all(type(item.get(key)) is int and item[key] >= 2 for key in ('width', 'height')))


def public_person(service, item):
    return {'id': item['id'], 'name': service._safe(item.get('name')) or '本人数字人',
            'status': item.get('status'), 'ready': ready_person(item),
            'reason': service._safe(item.get('err_reason') or item.get('reason'))}


def official_person(service, person_id):
    path = '/customised_person'
    data, _ = service._call('GET', path, params={'id': person_id, 'source': 1})
    person = object_data(data, path)
    if person.get('id') != person_id or not ready_person(person):
        raise ChanjingError('本人数字人尚未完成认证、制作或已停用', path=path,
                            status=service._safe(person.get('status')),
                            msg=service._safe(person.get('err_reason') or person.get('reason')))
    return person


class PersonInput(BaseModel):
    person_id: str = Field(min_length=1, max_length=100, pattern=r'^[A-Za-z0-9_-]+$')
    confirmed: bool


class PersonalChanjingSettingsInput(BaseModel):
    app_id: str = Field(default='', max_length=120)
    secret_key: str | None = Field(default=None, max_length=256)
    enabled: bool = True
    audio_enabled: bool | None = None
    voice_id: str | None = Field(default=None, max_length=120)
    voice_name: str | None = Field(default=None, max_length=80)
    voice_source: int | None = None


def register(app, get_db, current, audit):
    from .pixel_media import framevideo_credentials, framevideo_settings

    def credentials_for(db, *, required=True):
        credentials = framevideo_credentials(app, framevideo_settings(db))
        if not credentials and required:
            raise HTTPException(409, '请先保存数字人的 App ID 和 Secret Key')
        return credentials

    @app.get('/api/settings/framevideo/person')
    def get_binding(user=Depends(current), db=Depends(get_db)):
        admin_only(user)
        return {'person': person_binding(db, user, credentials_for(db, required=False))}

    @app.get('/api/settings/framevideo/person/catalog')
    def official_catalog(page: int = Query(1, ge=1), user=Depends(current), db=Depends(get_db)):
        admin_only(user)
        credentials = credentials_for(db)
        db.commit()
        path = '/list_customised_person'
        try:
            with ChanjingClient(*credentials) as service:
                data, _ = service._call('POST', path, json={'source': 1, 'page': page, 'page_size': 20})
                data = object_data(data, path)
                items = data.get('list')
                pagination = data.get('page_info')
                if not isinstance(items, list):
                    raise ChanjingError('数字人服务未返回有效的形象列表', path=path)
                people = [public_person(service, item) for item in items
                          if isinstance(item, dict) and isinstance(item.get('id'), str)]
                total_pages = pagination.get('total_page') if isinstance(pagination, dict) else None
        except ChanjingError as exc:
            raise HTTPException(502, error_message(exc)) from None
        return {'people': people, 'has_more': isinstance(total_pages, int) and page < total_pages}

    @app.put('/api/settings/framevideo/person')
    def bind_person(data: PersonInput, user=Depends(current), db=Depends(get_db)):
        admin_only(user)
        if not data.confirmed:
            raise HTTPException(422, '请确认形象为本人且已完成授权认证')
        credentials = credentials_for(db)
        db.commit()
        try:
            with ChanjingClient(*credentials) as service:
                item = public_person(service, official_person(service, data.person_id))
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
        person = {k: item[k] for k in ('id', 'name')}
        values = {**person, 'app_id': credentials[0]}
        if row is None:
            db.add(Record(id=key, kind='chanjing_person', owner_id=user.id, payload=values))
        else:
            row.payload = values
            row.updated_at = now()
        audit(db, user, '绑定本人数字人', person['id'])
        return {'person': person}

    @app.delete('/api/settings/framevideo/person')
    def unbind_person(user=Depends(current), db=Depends(get_db)):
        admin_only(user)
        if row := db.get(Record, binding_key(user.id)):
            db.delete(row)
            audit(db, user, '解除本人数字人绑定', row.payload['id'])
        return {'person': None}

    def _personal_state(db, user):
        from .chanjing_voice import _is_audio_verified_for_creds, voice_binding
        from .pixel_media import framevideo_credentials, framevideo_runtime_ready, framevideo_settings

        personal_raw = get_user_chanjing_config(db, user.id)
        _, eff_creds, cred_source = effective_chanjing_settings(db, user, app.state.secrets)
        direct_sys = framevideo_settings(db)
        agent_sys = framevideo_settings(db, agent=True)
        sys_ready = bool(
            (direct_sys.get('enabled') or agent_sys.get('enabled'))
            and framevideo_credentials(app, direct_sys)
        )
        # Personal page shows strictly the user's own bound avatar & voice matching their active credentials
        own_person = person_binding(db, user, eff_creds, allow_system_fallback=False) if eff_creds else None
        own_voice = voice_binding(db, user, eff_creds) if eff_creds else None
        if not own_voice and cred_source == 'personal' and str(personal_raw.get('voice_id') or '').strip():
            own_voice = {
                'id': str(personal_raw.get('voice_id') or '').strip(),
                'name': str(personal_raw.get('voice_name') or personal_raw.get('voice_id') or '').strip(),
                'source': 1 if int(personal_raw.get('voice_source') or 0) == 1 else 0,
            }
        active_audio_cfg = personal_raw if cred_source == 'personal' else direct_sys
        audio_verified = bool(eff_creds and _is_audio_verified_for_creds(active_audio_cfg, eff_creds))
        sys_default_voice = None
        if cred_source == 'system' and str(direct_sys.get('voice_id') or '').strip():
            sys_default_voice = {
                'id': str(direct_sys.get('voice_id') or '').strip(),
                'name': str(direct_sys.get('voice_name') or direct_sys.get('voice_id') or '').strip(),
                'source': 1 if int(direct_sys.get('voice_source') or 0) == 1 else 0,
            }
        return {
            'personal_config': mask_user_chanjing_config(personal_raw),
            'credential_source': cred_source,
            'system_ready': sys_ready,
            'runtime_ready': framevideo_runtime_ready(),
            'person': own_person,
            'voice': own_voice,
            'audio_status': {
                'verified': audio_verified,
                'common_count': int(active_audio_cfg.get('audio_common_count') or 0) if audio_verified else 0,
                'custom_count': int(active_audio_cfg.get('audio_custom_count') or 0) if audio_verified else 0,
                'credential_source': cred_source,
                'system_default_voice': sys_default_voice,
            },
        }

    @app.get('/api/my/chanjing-settings')
    def get_my_chanjing_settings(user=Depends(current), db=Depends(get_db)):
        return _personal_state(db, user)

    @app.put('/api/my/chanjing-settings')
    def save_my_chanjing_settings(data: PersonalChanjingSettingsInput, user=Depends(current), db=Depends(get_db)):
        key = user_chanjing_key(user.id)
        row = db.get(Record, key)
        existing = dict(row.payload) if row and isinstance(row.payload, dict) else {}
        creds_changed = (
            data.app_id.strip() != str(existing.get('app_id') or '').strip()
            or bool(data.secret_key and data.secret_key.strip())
        )
        merged = {
            **existing,
            'app_id': data.app_id.strip(),
            'enabled': bool(data.enabled),
        }
        if creds_changed:
            for k in ('audio_verified', 'audio_verified_app_id', 'audio_common_count', 'audio_custom_count', 'audio_verified_at'):
                merged.pop(k, None)
        if data.voice_id is not None:
            merged['voice_id'] = data.voice_id.strip()
        if data.voice_name is not None:
            merged['voice_name'] = data.voice_name.strip()
        if data.voice_source is not None:
            merged['voice_source'] = 1 if int(data.voice_source) == 1 else 0
        if data.secret_key is not None and data.secret_key.strip():
            merged['secret_key_encrypted'] = app.state.secrets.encrypt(data.secret_key.strip())
        if merged['enabled'] and (not merged.get('app_id') or not merged.get('secret_key_encrypted')):
            raise HTTPException(422, '启用个人禅境数字人配置时请填写完整的 App ID 和 Secret Key')
        ts = now()
        if row is None:
            db.add(Record(id=key, kind=USER_CHANJING_KIND, ip_id=None, owner_id=user.id, payload=merged))
        else:
            row.payload = merged
            row.updated_at = ts
        db.flush()
        audit(db, user, '更新个人禅境数字人配置（不记录密钥）', user.id)
        return _personal_state(db, user)

    @app.delete('/api/my/chanjing-settings/secret')
    def clear_my_chanjing_secret(user=Depends(current), db=Depends(get_db)):
        key = user_chanjing_key(user.id)
        row = db.get(Record, key)
        if row and isinstance(row.payload, dict):
            cleaned = {
                k: v for k, v in row.payload.items()
                if k not in ('secret_key_encrypted', 'audio_verified', 'audio_verified_app_id',
                             'audio_common_count', 'audio_custom_count', 'audio_verified_at', 'audio_enabled')
            }
            cleaned['enabled'] = False
            row.payload = cleaned
            row.updated_at = now()
            db.flush()
            audit(db, user, '清除个人禅境数字人密钥', user.id)
        return _personal_state(db, user)

    @app.post('/api/my/chanjing-settings/check')
    def check_my_chanjing_settings(user=Depends(current), db=Depends(get_db)):
        personal_raw = get_user_chanjing_config(db, user.id)
        if not personal_raw.get('app_id') or not personal_raw.get('secret_key_encrypted'):
            raise HTTPException(409, '请先保存你的个人禅境 App ID 和 Secret Key')
        try:
            creds = configured_credentials(personal_raw, app.state.secrets, fallback=False)
            if not all(creds):
                raise ChanjingError('请先保存你的个人禅境 App ID 和 Secret Key')
        except ChanjingError as exc:
            raise HTTPException(409, error_message(exc)) from exc
        db.commit()
        audio_info = None
        try:
            with ChanjingClient(*creds) as service:
                service.check_connection()
                audio_info = getattr(service, '_last_audio_check', None)
        except ChanjingError as exc:
            raise HTTPException(502, error_message(exc)) from exc
        if audio_info is None:
            return {'ok': True}
        common_count = int(audio_info.get('common_count') or 0)
        custom_count = int(audio_info.get('custom_count') or 0)
        audio_verified = (common_count + custom_count) > 0
        row = db.get(Record, user_chanjing_key(user.id))
        if row and isinstance(row.payload, dict):
            row.payload = {
                **row.payload,
                'audio_verified': audio_verified,
                'audio_verified_app_id': creds[0] if audio_verified else '',
                'audio_common_count': common_count,
                'audio_custom_count': custom_count,
                'audio_verified_at': now() if audio_verified else '',
            }
            row.updated_at = now()
            db.commit()
        return {
            'ok': True,
            'audio_verified': audio_verified,
            'common_count': common_count,
            'custom_count': custom_count,
        }

    def _my_effective_credentials(db, user):
        _, creds, _ = effective_chanjing_settings(db, user, app.state.secrets)
        if not creds:
            raise HTTPException(409, '请先保存并启用个人禅境 App ID 与 Secret Key，或联系管理员启用平台数字人')
        return creds

    @app.get('/api/my/chanjing-settings/person/catalog')
    def my_chanjing_catalog(page: int = Query(1, ge=1), user=Depends(current), db=Depends(get_db)):
        creds = _my_effective_credentials(db, user)
        db.commit()
        path = '/list_customised_person'
        try:
            with ChanjingClient(*creds) as service:
                data, _ = service._call('POST', path, json={'source': 1, 'page': page, 'page_size': 20})
                data = object_data(data, path)
                items = data.get('list')
                pagination = data.get('page_info')
                if not isinstance(items, list):
                    raise ChanjingError('数字人服务未返回有效的形象列表', path=path)
                people = [public_person(service, item) for item in items
                          if isinstance(item, dict) and isinstance(item.get('id'), str)]
                total_pages = pagination.get('total_page') if isinstance(pagination, dict) else None
        except ChanjingError as exc:
            raise HTTPException(502, error_message(exc)) from None
        return {'people': people, 'has_more': isinstance(total_pages, int) and page < total_pages}

    @app.put('/api/my/chanjing-settings/person')
    def bind_my_chanjing_person(data: PersonInput, user=Depends(current), db=Depends(get_db)):
        if not data.confirmed:
            raise HTTPException(422, '请确认形象为本人且已完成授权认证')
        creds = _my_effective_credentials(db, user)
        db.commit()
        try:
            with ChanjingClient(*creds) as service:
                item = public_person(service, official_person(service, data.person_id))
        except ChanjingError as exc:
            status = 409 if 'status' in exc.details else 502
            raise HTTPException(status, error_message(exc)) from None
        db.connection().exec_driver_sql('BEGIN IMMEDIATE')
        db.refresh(user)
        if not user.active or _my_effective_credentials(db, user) != creds:
            raise HTTPException(409, '账号或数字人配置已变更，请重新查询')
        key = binding_key(user.id)
        row = db.get(Record, key)
        person = {k: item[k] for k in ('id', 'name')}
        values = {**person, 'app_id': creds[0]}
        if row is None:
            db.add(Record(id=key, kind='chanjing_person', owner_id=user.id, payload=values))
        else:
            row.payload = values
            row.updated_at = now()
        audit(db, user, '绑定个人禅境数字人形象', person['id'])
        return {'person': person}

    @app.delete('/api/my/chanjing-settings/person')
    def unbind_my_chanjing_person(user=Depends(current), db=Depends(get_db)):
        if row := db.get(Record, binding_key(user.id)):
            db.delete(row)
            audit(db, user, '解除个人禅境数字人形象绑定', row.payload.get('id'))
        return {'person': None}
