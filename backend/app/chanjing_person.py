"""Per-user bindings to personal avatars certified on the Chanjing site."""
from fastapi import Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select

from .db import Record, User, now
from .integrations.chanjing import ChanjingClient, ChanjingError, error_message, object_data
from .security import admin_only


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
    if user and user.role == 'admin':
        row = db.get(Record, binding_key(user.id))
        if row and row.payload.get('app_id') == credentials[0]:
            return {key: row.payload[key] for key in ('id', 'name')}
        if allow_system_fallback:
            return system_person_binding(db, credentials)
        return None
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
