from datetime import datetime, timedelta, timezone
import os
from threading import get_ident
import httpx
from sqlalchemy import select, text
from ..db import Record, User, uid, now, as_record, business_today
from ..net_proxy import system_proxy_url
from ..security import can_record
from ..permissions import has_feature


class IntegrationError(Exception):
    """Only deliberately sanitized messages may be exposed to the user."""


def config(app, section):
    with app.state.Session() as db:
        row = db.get(Record, 'system-settings')
        return dict(row.payload.get(section, {})) if row else {}


def client(app, *, timeout=50, target_url: str = ''):
    transport = getattr(app.state, 'integration_transport', None)
    # Integration client primarily talks to CN-accelerated TikHub (api.tikhub.dev), domestic video CDNs,
    # and Feishu; stay direct unless an explicit overseas target_url is supplied or ACQUISITION_HTTP_PROXY is set.
    proxy = None if (transport is not None or not target_url) else system_proxy_url(target_url)
    return httpx.Client(
        transport=transport,
        proxy=proxy,
        timeout=httpx.Timeout(float(timeout), connect=15.0),
        follow_redirects=False,
        trust_env=False,
    )


def queue(db, owner_id, ip_id, task, options):
    row = Record(kind='collection_runs', ip_id=ip_id, owner_id=owner_id,
                 payload={'task': task, 'options': options, 'status': 'queued', 'calls': 0,
                          'processed': 0, 'materials': 0, 'authors': 0, 'comments': 0,
                          'estimated_calls': options.get('estimated_calls', 0)})
    db.add(row)
    db.flush()
    return as_record(row)


def authorized(db, row):
    user = db.get(User, row.owner_id) if row else None
    return user and user.active and has_feature(db, user, 'materials') and can_record(db, user, row)


def claim(app, key, task):
    with app.state.Session() as db:
        db.connection().exec_driver_sql('BEGIN IMMEDIATE')
        row = db.get(Record, key)
        if not row or row.kind != 'collection_runs' or row.payload.get('task') != task or row.payload.get('status') != 'queued':
            return None
        if not authorized(db, row):
            row.payload = {**row.payload, 'status': 'failed', 'error': '提交者权限已变更，任务已取消'}
            db.commit()
            return None
        row.payload = {**row.payload, 'status': 'running', 'started_at': now(), 'lease_until': lease()}
        db.commit()
        return {**as_record(row), 'owner_id': row.owner_id}


def lease():
    return (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()


def update(app, key, **patch):
    target = app.state.data_dir / 'worker-heartbeat'
    tmp = app.state.data_dir / f'.worker-heartbeat.{os.getpid()}.{get_ident()}.tmp'
    try:
        tmp.write_text(now(), encoding='utf-8')
        tmp.replace(target)
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
    with app.state.Session() as db:
        db.connection().exec_driver_sql('BEGIN IMMEDIATE')
        row = db.get(Record, key)
        row.payload = {**row.payload, **patch, 'lease_until': lease()}
        row.updated_at = now()
        db.commit()


def finish(app, key, error=None, uncertain=False):
    with app.state.Session() as db:
        row = db.get(Record, key)
        partial = uncertain or row.payload.get('processed', 0) > 0
    update(app, key, status=('partial' if partial else 'failed') if error else 'completed',
           error=error, finished_at=now())


MAX_BUDGET_EVENTS = 200


def tikhub_budget_key(user_id, budget_date=None):
    day = budget_date or business_today()
    return f'tikhub-budget-{day}:{user_id}' if user_id else f'tikhub-budget-{day}'


def tikhub_budget_calls(db, user_id, budget_date=None):
    ledger = db.get(Record, tikhub_budget_key(user_id, budget_date))
    return ledger.payload.get('calls', 0) if ledger else 0


def classify_tikhub_path(path: str) -> str:
    low = (path or '').lower()
    if 'comment' in low:
        return '作品评论采集'
    if 'suggest' in low:
        return '平台搜索联想词'
    if 'search' in low:
        return '关键词搜索采集'
    if 'profile' in low or 'user' in low or 'author' in low:
        return '博主详情采集'
    if 'detail' in low or 'feed' in low or 'video' in low or 'note' in low:
        return '作品详情采集'
    return '内容采集接口'


def append_tikhub_event(payload: dict | None, *, user_id, feature: str, api_path: str,
                        target_id=None, target_label: str = '', delta: int = 1) -> list[dict]:
    events = list((payload or {}).get('events') or [])
    events.append({
        'at': now(),
        'user_id': user_id,
        'feature': feature,
        'api_path': api_path,
        'target_id': target_id,
        'target_label': str(target_label or '')[:80],
        'delta': delta,
    })
    return events[-MAX_BUDGET_EVENTS:]


def pending(app):
    with app.state.Session() as db:
        db.connection().exec_driver_sql('BEGIN IMMEDIATE')
        rows = list(db.scalars(select(Record).where(Record.kind == 'collection_runs').order_by(Record.created_at)))
        for row in rows:
            if row.payload.get('status') == 'running' and row.payload.get('lease_until', '') < now():
                row.payload = {**row.payload, 'status': 'partial', 'error': '执行中断，请核对后手动重试；已完成的数据保留'}
        item = next((as_record(r) for r in rows if r.payload.get('status') == 'queued'), None)
        db.commit()
        return item


def claim_next(app):
    """Atomically reap expired integration runs and claim the next queued run for concurrent workers."""
    # Lock-free read pre-check using literal json_extract expression so SQLite hits ix_records_kind_status (<0.1ms).
    with app.state.Session() as probe_db:
        has_work = probe_db.scalar(
            select(Record.id)
            .where(
                Record.kind == 'collection_runs',
                text("json_extract(payload, '$.status') IN ('queued', 'running')"),
            )
            .limit(1)
        )
    if not has_work:
        return None
    with app.state.Session() as db:
        db.connection().exec_driver_sql('BEGIN IMMEDIATE')
        current_ts = now()
        rows = list(
            db.scalars(
                select(Record)
                .where(Record.kind == 'collection_runs')
                .order_by(Record.created_at, Record.id)
            )
        )
        for row in rows:
            if row.payload.get('status') == 'running' and row.payload.get('lease_until', '') < current_ts:
                row.payload = {**row.payload, 'status': 'partial', 'error': '执行中断，请核对后手动重试；已完成的数据保留'}
                row.updated_at = current_ts
        claimed = None
        for row in rows:
            if row.payload.get('status') != 'queued':
                continue
            if not authorized(db, row):
                row.payload = {**row.payload, 'status': 'failed', 'error': '提交者权限已变更，任务已取消'}
                row.updated_at = current_ts
                continue
            row.payload = {**row.payload, 'status': 'running', 'started_at': current_ts, 'lease_until': lease()}
            row.updated_at = current_ts
            claimed = {**as_record(row), 'owner_id': row.owner_id}
            break
        db.commit()
        return claimed
