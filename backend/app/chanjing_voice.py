"""Per-user bindings to personal cloned voices on the Chanjing site."""
from fastapi import Depends, HTTPException, Query
from pydantic import BaseModel, Field

from .db import Record, now
from .integrations.chanjing import ChanjingClient, ChanjingError, error_message, object_data
from .security import admin_only


def binding_key(user_id):
    return f'chanjing-voice:{user_id}'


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
        'name': service._safe(item.get('name')) or '蝉镜本人声音',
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
            '蝉镜本人声音尚未完成制作或已停用',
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
            raise HTTPException(409, '请先保存蝉镜数字人的 App ID 和 Secret Key')
        return credentials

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
                    raise ChanjingError('蝉镜未返回有效的定制音色列表', path=path)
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
            raise HTTPException(422, '请确认该音色为本人且已在蝉镜完成授权制作')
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
            raise HTTPException(409, '账号或蝉镜配置已变更，请重新查询')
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
        audit(db, user, '绑定蝉镜本人声音', voice['id'])
        return {'voice': voice}

    @app.delete('/api/settings/framevideo/voice')
    def unbind_voice(user=Depends(current), db=Depends(get_db)):
        admin_only(user)
        if row := db.get(Record, binding_key(user.id)):
            db.delete(row)
            audit(db, user, '解除蝉镜本人声音绑定', row.payload['id'])
        return {'voice': None}
