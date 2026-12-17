"""Multi-account personal WeChat Official Account settings (strict per-user isolation)."""
from __future__ import annotations

from typing import Any

from fastapi import Depends, HTTPException
from sqlalchemy import select

from .db import PlatformAccount, Record, User, now, uid

MAX_PERSONAL_WECHAT_ACCOUNTS = 20
MAX_MINIPROGRAMS_PER_ACCOUNT = 10


def _normalize_miniprograms(raw: Any) -> list[dict[str, str]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise HTTPException(422, '关联小程序列表格式无效')
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for entry in raw[:MAX_MINIPROGRAMS_PER_ACCOUNT]:
        if not isinstance(entry, dict):
            continue
        mp_appid = str(entry.get('app_id') or '').strip()[:64]
        mp_nick = str(entry.get('nickname') or '').strip()[:60]
        mp_path = str(entry.get('default_path') or '').strip()[:200]
        if not mp_appid:
            continue
        if not mp_appid.startswith('wx') or len(mp_appid) < 8:
            raise HTTPException(422, f'小程序 AppID 格式无效：{mp_appid}（应以 wx 开头）')
        if mp_appid in seen:
            continue
        seen.add(mp_appid)
        out.append({
            'app_id': mp_appid,
            'nickname': mp_nick or mp_appid,
            'default_path': mp_path or 'pages/index/index',
        })
    return out


def _migrate_legacy_payload(payload: dict[str, Any]) -> tuple[list[dict[str, Any]], str | None]:
    """Normalize `user-wechat-{user.id}` payload into `(items, default_id)` with seamless legacy migration."""
    if isinstance(payload.get('items'), list):
        items = [dict(x) for x in payload['items'] if isinstance(x, dict)]
        for it in items:
            if not it.get('id'):
                it['id'] = uid()
            it.setdefault('enabled', True)
            it.setdefault('enable_freepublish', False)
            it.setdefault('need_open_comment', False)
            if not isinstance(it.get('miniprograms'), list):
                it['miniprograms'] = []
        default_id = str(payload.get('default_id') or '').strip() or None
        valid_ids = {str(it['id']) for it in items}
        if default_id not in valid_ids:
            default_id = next((str(it['id']) for it in items if it.get('enabled', True)), items[0]['id'] if items else None)
        return items, default_id

    # Legacy single-item object -> wrap into 1-element list if it holds any meaningful data
    has_legacy = any(
        payload.get(k)
        for k in ('nickname', 'app_id', 'app_secret_encrypted', 'account_id', 'author')
    )
    if not has_legacy:
        return [], None
    item_id = str(payload.get('id') or 'legacy-default')
    item = {
        'id': item_id,
        'enabled': bool(payload.get('enabled', True)),
        'nickname': str(payload.get('nickname') or ''),
        'app_id': str(payload.get('app_id') or ''),
        'author': str(payload.get('author') or ''),
        'enable_freepublish': bool(payload.get('enable_freepublish', False)),
        'need_open_comment': bool(payload.get('need_open_comment', False)),
        'account_id': payload.get('account_id'),
        'last_verified_at': payload.get('last_verified_at'),
        'verify_summary': payload.get('verify_summary') or {},
        'miniprograms': list(payload.get('miniprograms') or []),
        'created_at': payload.get('created_at') or now(),
        'updated_at': payload.get('updated_at') or now(),
    }
    if payload.get('app_secret_encrypted'):
        item['app_secret_encrypted'] = payload['app_secret_encrypted']
    return [item], item_id


def _compose_store_payload(items: list[dict[str, Any]], default_id: str | None) -> dict[str, Any]:
    """Build persisted payload carrying multi-item list PLUS legacy top-level mirror of the default item."""
    valid_ids = {str(it['id']) for it in items}
    if default_id not in valid_ids:
        default_id = next((str(it['id']) for it in items if it.get('enabled', True)), items[0]['id'] if items else None)
    default_item = next((it for it in items if str(it['id']) == default_id), None)
    out: dict[str, Any] = {
        'schema_version': 2,
        'default_id': default_id,
        'items': items,
    }
    # Mirror default item at top level so legacy readers continue to work seamlessly
    if default_item:
        for k in (
            'enabled',
            'nickname',
            'app_id',
            'app_secret_encrypted',
            'author',
            'enable_freepublish',
            'need_open_comment',
            'account_id',
            'last_verified_at',
            'verify_summary',
            'miniprograms',
        ):
            if k in default_item:
                out[k] = default_item[k]
    return out


def _serialize_item(db, user: User, item: dict[str, Any], *, is_default: bool) -> dict[str, Any]:
    acc_id = item.get('account_id')
    acc = db.get(PlatformAccount, acc_id) if acc_id else None
    if acc and (not acc.active or acc.owner_user_id != user.id or acc.platform != 'GongZhongHao'):
        acc = None
    app_id = str(item.get('app_id') or '').strip()
    has_secret = bool(item.get('app_secret_encrypted'))
    configured = bool(app_id and has_secret)
    enabled = bool(item.get('enabled', True))
    return {
        'id': str(item.get('id') or ''),
        'is_default': bool(is_default),
        'enabled': enabled,
        'nickname': str(item.get('nickname') or ''),
        'app_id': app_id,
        'app_secret_configured': has_secret,
        'configured': configured,
        'author': str(item.get('author') or ''),
        'enable_freepublish': bool(item.get('enable_freepublish', False)),
        'need_open_comment': bool(item.get('need_open_comment', False)),
        'miniprograms': list(item.get('miniprograms') or []),
        'account_id': acc.id if acc else None,
        'account_nickname': acc.nickname if acc else str(item.get('nickname') or ''),
        'login_status': (
            '已停用'
            if not enabled
            else (acc.login_status if acc else ('已配置待测' if configured else '待配置密钥'))
        ),
        'is_verified': bool(acc.is_verified) if acc else False,
        'last_verified_at': (acc.last_verified_at if acc else None) or item.get('last_verified_at'),
        'verify_summary': (acc.verify_summary_json if acc else None) or (item.get('verify_summary') or {}),
        'created_at': item.get('created_at'),
        'updated_at': item.get('updated_at'),
    }


def _personal_wechat_view(db, user: User) -> dict[str, Any]:
    rec = db.get(Record, f'user-wechat-{user.id}')
    p = (rec.payload or {}) if (rec and isinstance(rec.payload, dict)) else {}
    items, default_id = _migrate_legacy_payload(p)
    views = [_serialize_item(db, user, it, is_default=(str(it['id']) == default_id)) for it in items]
    # Keep default item first for predictable presentation
    views.sort(key=lambda x: (not x['is_default'], not x['enabled'], x.get('created_at') or ''))
    primary = next((v for v in views if v['is_default']), views[0] if views else None)
    if primary:
        base = dict(primary)
    else:
        base = {
            'id': '',
            'is_default': False,
            'enabled': True,
            'nickname': '',
            'app_id': '',
            'app_secret_configured': False,
            'configured': False,
            'author': '',
            'enable_freepublish': False,
            'need_open_comment': False,
            'miniprograms': [],
            'account_id': None,
            'account_nickname': '',
            'login_status': '待配置密钥',
            'is_verified': False,
            'last_verified_at': None,
            'verify_summary': {},
        }
    return {
        **base,
        'default_id': default_id,
        'items': views,
        'total_count': len(views),
        'enabled_count': sum(1 for v in views if v['enabled']),
        'owner_user_id': user.id,
        'owner_name': user.name or user.username,
    }


def get_user_default_wechat_account_id(db, user_id: str) -> str | None:
    rec = db.get(Record, f'user-wechat-{user_id}')
    if not rec or not isinstance(rec.payload, dict):
        return None
    items, default_id = _migrate_legacy_payload(rec.payload)
    hit = next((it for it in items if str(it.get('id')) == default_id and it.get('enabled', True)), None)
    if not hit:
        hit = next((it for it in items if it.get('enabled', True)), None)
    return str(hit['account_id']) if (hit and hit.get('account_id')) else None


def resolve_user_wechat_item_for_account(db, owner_id: str, account_id: str | None) -> dict[str, Any] | None:
    """Find the matching personal WeChat config item for a given account_id (falling back to enabled default)."""
    rec = db.get(Record, f'user-wechat-{owner_id}')
    if not rec or not isinstance(rec.payload, dict):
        return None
    items, default_id = _migrate_legacy_payload(rec.payload)
    if account_id:
        exact = next((it for it in items if it.get('account_id') == account_id), None)
        if exact is not None:
            return exact
    default_item = next((it for it in items if str(it.get('id')) == default_id), None)
    return default_item or (items[0] if items else None)


def list_user_miniprograms(db, user: User) -> list[dict[str, Any]]:
    """Return deduplicated list of linked Mini Programs configured across the user's enabled personal OAs."""
    rec = db.get(Record, f'user-wechat-{user.id}')
    if not rec or not isinstance(rec.payload, dict):
        return []
    items, _ = _migrate_legacy_payload(rec.payload)
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for it in items:
        if not it.get('enabled', True):
            continue
        oa_name = str(it.get('nickname') or '')
        for mp in (it.get('miniprograms') or []):
            if not isinstance(mp, dict) or not mp.get('app_id'):
                continue
            aid = str(mp['app_id']).strip()
            if aid in seen:
                continue
            seen.add(aid)
            out.append({
                'app_id': aid,
                'nickname': str(mp.get('nickname') or aid),
                'default_path': str(mp.get('default_path') or 'pages/index/index'),
                'oa_nickname': oa_name,
            })
    return out


def _apply_item_fields(app, item: dict[str, Any], data: dict[str, Any]) -> bool:
    """Validate and apply incoming fields onto `item`. Returns True if caller requested `is_default=True`."""
    if not isinstance(data, dict):
        raise HTTPException(422, '配置格式无效')
    allowed = {
        'enabled',
        'nickname',
        'app_id',
        'app_secret',
        'author',
        'enable_freepublish',
        'need_open_comment',
        'is_default',
        'miniprograms',
    }
    unknown = set(data.keys()) - allowed
    if unknown:
        raise HTTPException(422, '包含未知配置字段')

    want_default = False
    for key, val in data.items():
        if key == 'is_default':
            if not isinstance(val, bool):
                raise HTTPException(422, '默认开关必须为布尔值')
            want_default = val
        elif key in ('enabled', 'enable_freepublish', 'need_open_comment'):
            if not isinstance(val, bool):
                raise HTTPException(422, '开关字段必须为布尔值')
            item[key] = val
        elif key == 'miniprograms':
            item['miniprograms'] = _normalize_miniprograms(val)
        elif key == 'app_secret':
            if val is None:
                item.pop('app_secret_encrypted', None)
            elif isinstance(val, str):
                if val.strip():
                    item['app_secret_encrypted'] = app.state.secrets.encrypt(val.strip())
            else:
                raise HTTPException(422, 'AppSecret 格式无效')
        else:
            if val is not None and (not isinstance(val, str) or len(val) > 200):
                raise HTTPException(422, '文本配置字段长度不能超过 200 字符')
            clean_v = (val or '').strip()
            if key == 'author':
                clean_v = clean_v[:8]
            elif key == 'nickname':
                clean_v = clean_v[:80]
            elif key == 'app_id':
                clean_v = clean_v[:64]
            item[key] = clean_v

    item.setdefault('enabled', True)
    item.setdefault('enable_freepublish', False)
    item.setdefault('need_open_comment', False)
    item.setdefault('miniprograms', [])
    item['updated_at'] = now()
    item.setdefault('created_at', item['updated_at'])
    return want_default


def _sync_item_platform_account(
    db,
    user: User,
    item: dict[str, Any],
    *,
    allow_reuse_unbound: bool = False,
) -> PlatformAccount | None:
    """Sync one personal WeChat item 1:1 with its dedicated PlatformAccount and encrypted credential record."""
    nickname = str(item.get('nickname') or '').strip()
    app_id = str(item.get('app_id') or '').strip()
    has_secret = bool(item.get('app_secret_encrypted'))
    enabled = bool(item.get('enabled', True))

    acc_id = item.get('account_id')
    acc = db.get(PlatformAccount, acc_id) if acc_id else None
    if acc and (not acc.active or acc.owner_user_id != user.id or acc.platform != 'GongZhongHao'):
        acc = None

    if not acc and allow_reuse_unbound and (nickname or app_id):
        existing_wx = db.scalars(
            select(PlatformAccount).where(
                PlatformAccount.owner_user_id == user.id,
                PlatformAccount.platform == 'GongZhongHao',
                PlatformAccount.active.is_(True),
            )
        ).all()
        acc = next((row for row in existing_wx if row.source == 'user_wechat_settings'), None)
        if not acc and app_id:
            acc = next((row for row in existing_wx if (row.vendor_uid or '').strip() == app_id), None)
        if acc:
            acc.node_id = None
            acc.source = 'user_wechat_settings'
            item['account_id'] = acc.id

    if not acc and (nickname or app_id):
        acc = PlatformAccount(
            id=uid(),
            node_id=None,
            promoter_account_id=None,
            owner_user_id=user.id,
            vendor_uid=app_id or f'wxpersonal_{user.id[:8]}_{str(item["id"])[:6]}',
            platform='GongZhongHao',
            platform_name='公众号',
            nickname=nickname or f'{user.name or user.username}的公众号',
            source='user_wechat_settings',
            remark='个人配置自动绑定',
            team_id=user.team_id,
            ip_id=None,
            bound_by=user.id,
            login_status='已配置待测' if (app_id and has_secret) else '待配置密钥',
            account_status='active' if enabled else 'disabled',
            active=True,
        )
        db.add(acc)
        db.flush()
        item['account_id'] = acc.id
    elif acc:
        acc.node_id = None
        acc.active = True
        acc.deleted_at = None
        acc.account_status = 'active' if enabled else 'disabled'
        acc.disabled_at = None if enabled else now()
        if nickname:
            acc.nickname = nickname
        if app_id:
            acc.vendor_uid = app_id
        if not (app_id and has_secret):
            acc.login_status = '待配置密钥'
            acc.is_verified = False
        elif acc.login_status != 'API已连通':
            acc.login_status = '已配置待测'
        acc.updated_at = now()

    if acc:
        cred_id = f'wechat-cred-{acc.id}'
        cred_row = db.get(Record, cred_id)
        cred_payload: dict[str, Any] = {
            'account_id': acc.id,
            'app_id': app_id,
            'author': str(item.get('author') or ''),
            'certified': bool(item.get('enable_freepublish', False)),
            'need_open_comment': bool(item.get('need_open_comment', False)),
            'enabled': enabled,
            'personal_owner_id': user.id,
            'personal_item_id': str(item['id']),
        }
        if item.get('app_secret_encrypted'):
            cred_payload['app_secret_encrypted'] = item['app_secret_encrypted']
        if cred_row:
            cred_row.payload = cred_payload
            cred_row.updated_at = now()
        else:
            db.add(Record(id=cred_id, kind='wechat_account_creds', owner_id=user.id, payload=cred_payload))
        norm_nick = (acc.nickname or '').strip().lower()
        if norm_nick:
            stale_dups = db.scalars(
                select(PlatformAccount).where(
                    PlatformAccount.owner_user_id == user.id,
                    PlatformAccount.platform == 'GongZhongHao',
                    PlatformAccount.active.is_(True),
                    PlatformAccount.id != acc.id,
                )
            ).all()
            for dup in stale_dups:
                if (
                    dup.source not in ('user_wechat_settings', 'wechat_api')
                    and (dup.nickname or '').strip().lower() == norm_nick
                ):
                    dup.active = False
                    dup.account_status = 'removed'
                    dup.removed_at = now()
                    dup.updated_at = now()
    return acc


def _save_store(db, user: User, rec: Record | None, items: list[dict[str, Any]], default_id: str | None) -> None:
    rec_id = f'user-wechat-{user.id}'
    payload = _compose_store_payload(items, default_id)
    if rec:
        rec.payload = payload
        rec.updated_at = now()
    else:
        db.add(Record(id=rec_id, kind='user_wechat_settings', owner_id=user.id, payload=payload))


def register(app, get_db, current, audit):
    @app.get('/api/my/wechat-settings')
    def get_my_wechat_settings(user=Depends(current), db=Depends(get_db)):
        return _personal_wechat_view(db, user)

    @app.post('/api/my/wechat-settings/items', status_code=201)
    def create_my_wechat_item(data: dict, user=Depends(current), db=Depends(get_db)):
        rec_id = f'user-wechat-{user.id}'
        rec = db.get(Record, rec_id)
        p = dict(rec.payload or {}) if (rec and isinstance(rec.payload, dict)) else {}
        items, default_id = _migrate_legacy_payload(p)
        if len(items) >= MAX_PERSONAL_WECHAT_ACCOUNTS:
            raise HTTPException(422, f'单个账号最多配置 {MAX_PERSONAL_WECHAT_ACCOUNTS} 个个人微信公众号')

        item: dict[str, Any] = {'id': uid()}
        want_default = _apply_item_fields(app, item, data)
        if not str(item.get('nickname') or '').strip():
            raise HTTPException(422, '请填写公众号名称')
        new_app_id = str(item.get('app_id') or '').strip()
        if new_app_id and any(str(x.get('app_id') or '').strip() == new_app_id for x in items):
            raise HTTPException(409, f'AppID（{new_app_id}）已在你的个人公众号配置中，请直接编辑对应条目')

        _sync_item_platform_account(db, user, item, allow_reuse_unbound=False)
        items.append(item)
        if want_default or not default_id:
            default_id = str(item['id'])
        _save_store(db, user, rec, items, default_id)
        audit(db, user, '新增个人微信公众号配置', f'{rec_id}:{item["id"]}')
        db.commit()
        return _personal_wechat_view(db, user)

    @app.put('/api/my/wechat-settings/items/{item_id}')
    def update_my_wechat_item(item_id: str, data: dict, user=Depends(current), db=Depends(get_db)):
        rec_id = f'user-wechat-{user.id}'
        rec = db.get(Record, rec_id)
        p = dict(rec.payload or {}) if (rec and isinstance(rec.payload, dict)) else {}
        items, default_id = _migrate_legacy_payload(p)
        item = next((x for x in items if str(x.get('id')) == item_id), None)
        if item is None:
            raise HTTPException(404, '个人公众号配置不存在')

        want_default = _apply_item_fields(app, item, data)
        new_app_id = str(item.get('app_id') or '').strip()
        if new_app_id and any(str(x.get('id')) != item_id and str(x.get('app_id') or '').strip() == new_app_id for x in items):
            raise HTTPException(409, f'AppID（{new_app_id}）已被另一个个人公众号占用')

        _sync_item_platform_account(db, user, item, allow_reuse_unbound=False)
        if want_default:
            default_id = str(item['id'])
        _save_store(db, user, rec, items, default_id)
        audit(db, user, '更新个人微信公众号配置', f'{rec_id}:{item_id}')
        db.commit()
        return _personal_wechat_view(db, user)

    @app.post('/api/my/wechat-settings/items/{item_id}/default')
    def set_default_my_wechat_item(item_id: str, user=Depends(current), db=Depends(get_db)):
        rec_id = f'user-wechat-{user.id}'
        rec = db.get(Record, rec_id)
        p = dict(rec.payload or {}) if (rec and isinstance(rec.payload, dict)) else {}
        items, _ = _migrate_legacy_payload(p)
        item = next((x for x in items if str(x.get('id')) == item_id), None)
        if item is None:
            raise HTTPException(404, '个人公众号配置不存在')
        _save_store(db, user, rec, items, str(item['id']))
        audit(db, user, '切换默认个人微信公众号', f'{rec_id}:{item_id}')
        db.commit()
        return _personal_wechat_view(db, user)

    @app.delete('/api/my/wechat-settings/items/{item_id}/secret')
    def clear_my_wechat_item_secret(item_id: str, user=Depends(current), db=Depends(get_db)):
        rec_id = f'user-wechat-{user.id}'
        rec = db.get(Record, rec_id)
        p = dict(rec.payload or {}) if (rec and isinstance(rec.payload, dict)) else {}
        items, default_id = _migrate_legacy_payload(p)
        item = next((x for x in items if str(x.get('id')) == item_id), None)
        if item is None:
            raise HTTPException(404, '个人公众号配置不存在')
        item.pop('app_secret_encrypted', None)
        item['updated_at'] = now()
        acc_id = item.get('account_id')
        acc = db.get(PlatformAccount, acc_id) if acc_id else None
        if acc and acc.owner_user_id == user.id and acc.platform == 'GongZhongHao':
            acc.login_status = '待配置密钥'
            acc.is_verified = False
            acc.updated_at = now()
            cred_row = db.get(Record, f'wechat-cred-{acc.id}')
            if cred_row and isinstance(cred_row.payload, dict):
                cp = dict(cred_row.payload)
                cp.pop('app_secret_encrypted', None)
                cred_row.payload = cp
                cred_row.updated_at = now()
        _save_store(db, user, rec, items, default_id)
        audit(db, user, '清除个人微信公众号密钥', f'{rec_id}:{item_id}')
        db.commit()
        return _personal_wechat_view(db, user)

    @app.delete('/api/my/wechat-settings/items/{item_id}')
    def delete_my_wechat_item(item_id: str, user=Depends(current), db=Depends(get_db)):
        rec_id = f'user-wechat-{user.id}'
        rec = db.get(Record, rec_id)
        p = dict(rec.payload or {}) if (rec and isinstance(rec.payload, dict)) else {}
        items, default_id = _migrate_legacy_payload(p)
        item = next((x for x in items if str(x.get('id')) == item_id), None)
        if item is None:
            raise HTTPException(404, '个人公众号配置不存在')

        ts = now()
        acc_id = item.get('account_id')
        acc = db.get(PlatformAccount, acc_id) if acc_id else None
        if acc and acc.owner_user_id == user.id and acc.platform == 'GongZhongHao':
            acc.active = False
            acc.account_status = 'deleted'
            acc.deleted_at = ts
            acc.updated_at = ts
            cred_row = db.get(Record, f'wechat-cred-{acc.id}')
            if cred_row and isinstance(cred_row.payload, dict):
                cp = dict(cred_row.payload)
                cp.pop('app_secret_encrypted', None)
                cp['enabled'] = False
                cred_row.payload = cp
                cred_row.updated_at = ts

        items = [x for x in items if str(x.get('id')) != item_id]
        if default_id == item_id:
            default_id = next((str(x['id']) for x in items if x.get('enabled', True)), items[0]['id'] if items else None)
        _save_store(db, user, rec, items, default_id)
        audit(db, user, '删除个人微信公众号配置', f'{rec_id}:{item_id}')
        db.commit()
        return _personal_wechat_view(db, user)

    def _run_check_for_item(item_id: str | None, data: dict | None, user: User, db):
        from .operations.wechat_draft import verify_official_account
        payload = data or {}
        rec_id = f'user-wechat-{user.id}'
        rec = db.get(Record, rec_id)
        p = dict(rec.payload or {}) if (rec and isinstance(rec.payload, dict)) else {}
        items, default_id = _migrate_legacy_payload(p)
        target_id = item_id or str(payload.get('item_id') or '').strip() or default_id
        item = next((x for x in items if str(x.get('id')) == target_id), None) if target_id else None
        if item_id and item is None:
            raise HTTPException(404, '个人公众号配置不存在')

        app_id = str(payload.get('app_id') or (item.get('app_id') if item else '') or '').strip()
        raw_secret = str(payload.get('app_secret') or '').strip()
        app_secret = raw_secret or app.state.secrets.decrypt((item.get('app_secret_encrypted') if item else '') or '')
        has_item = item is not None
        db.rollback()
        res = verify_official_account(app_id=app_id, app_secret=app_secret)
        ts = now()
        if has_item and target_id:
            db.connection().exec_driver_sql('BEGIN IMMEDIATE')
            rec = db.get(Record, rec_id)
            if rec and isinstance(rec.payload, dict):
                items, default_id = _migrate_legacy_payload(dict(rec.payload))
                item = next((x for x in items if str(x.get('id')) == target_id), None)
                if item is not None:
                    summary = (
                        {'ok': True, 'draft_count': res.draft_count}
                        if res.ok
                        else {'ok': False, 'error': res.error_message, 'ip_hint': res.ip_hint}
                    )
                    item['last_verified_at'] = ts
                    item['verify_summary'] = summary
                    item['updated_at'] = ts
                    acc_id = item.get('account_id')
                    acc = db.get(PlatformAccount, acc_id) if acc_id else None
                    if acc and acc.owner_user_id == user.id and acc.platform == 'GongZhongHao':
                        acc.last_verified_at = ts
                        acc.login_status = 'API已连通' if res.ok else 'API异常'
                        acc.is_verified = bool(res.ok)
                        acc.verify_summary_json = summary
                        acc.updated_at = ts
                    _save_store(db, user, rec, items, default_id)
                    db.commit()
        if not res.ok:
            raise HTTPException(502, res.error_message or '个人微信公众号接口连通校验失败')
        if item_id:
            return {'ok': True, 'draft_count': res.draft_count, 'item_id': target_id}
        return {'ok': True, 'draft_count': res.draft_count}

    @app.post('/api/my/wechat-settings/items/{item_id}/check')
    def check_my_wechat_item(item_id: str, data: dict | None = None, user=Depends(current), db=Depends(get_db)):
        return _run_check_for_item(item_id, data, user, db)

    # --- Backward-compatible legacy single-account endpoints (operate on default item) ---
    @app.put('/api/my/wechat-settings')
    def update_my_wechat_settings(data: dict, user=Depends(current), db=Depends(get_db)):
        rec_id = f'user-wechat-{user.id}'
        rec = db.get(Record, rec_id)
        p = dict(rec.payload or {}) if (rec and isinstance(rec.payload, dict)) else {}
        items, default_id = _migrate_legacy_payload(p)
        item = next((x for x in items if str(x.get('id')) == default_id), None)
        creating = item is None
        if creating:
            item = {'id': uid()}
        want_default = _apply_item_fields(app, item, data)
        _sync_item_platform_account(db, user, item, allow_reuse_unbound=creating)
        if creating:
            items.append(item)
            default_id = str(item['id'])
        elif want_default:
            default_id = str(item['id'])
        _save_store(db, user, rec, items, default_id)
        audit(db, user, '更新个人微信公众号配置', rec_id)
        db.commit()
        return _personal_wechat_view(db, user)

    @app.delete('/api/my/wechat-settings/secret')
    def clear_my_wechat_secret(user=Depends(current), db=Depends(get_db)):
        rec_id = f'user-wechat-{user.id}'
        rec = db.get(Record, rec_id)
        if rec and isinstance(rec.payload, dict):
            items, default_id = _migrate_legacy_payload(dict(rec.payload))
            if default_id:
                return clear_my_wechat_item_secret(default_id, user=user, db=db)
        return _personal_wechat_view(db, user)

    @app.post('/api/my/wechat-settings/check')
    def check_my_wechat_settings(data: dict | None = None, user=Depends(current), db=Depends(get_db)):
        return _run_check_for_item(None, data, user, db)
