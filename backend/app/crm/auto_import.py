"""Scheduled CRM jobs for WeChat chats:

1. Auto-import: every day at a configured time, read the local WorkBuddy export folder, keep ONLY
   WeChat-tagged personal customers, and incrementally import new chats by day (skipping unchanged folders).
   - Local deployment: the server can read the folder directly and runs the job itself.
   - Online deployment: the folder lives on the user's computer, so the local agent scheduler asks
     `/api/crm/bot/auto-import`, reads the folder, and pushes it to `/api/crm/bot/auto-import/run`.
2. WorkBuddy rule dispatch: turn due `workbuddy_mcp` schedules into queued commands so the WorkBuddy
   polling automation actually executes them.
"""
from __future__ import annotations

from datetime import datetime, timedelta
import hashlib
import logging
import os
from pathlib import Path
import re
import threading
import time
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select

from ..db import Record, User, live_record, now

LOG = logging.getLogger(__name__)
TZ = ZoneInfo('Asia/Shanghai')
DEFAULT_AUTO_IMPORT_TIME = '09:30'
_HHMM_RE = re.compile(r'^([01]\d|2[0-3]):([0-5]\d)$')
SYNC_CONFIG_KIND = 'crm_wechat_sync_config'


def _now_local(now_dt: datetime | None = None) -> datetime:
    if now_dt is None:
        return datetime.now(TZ)
    return now_dt if now_dt.tzinfo else now_dt.replace(tzinfo=TZ)


def normalize_hhmm(raw: Any, default: str = DEFAULT_AUTO_IMPORT_TIME) -> str:
    s = str(raw or '').strip()
    return s if _HHMM_RE.match(s) else default


def auto_import_settings(cfg: dict[str, Any]) -> dict[str, Any]:
    return {
        'enabled': bool(cfg.get('auto_import_enabled')),
        'run_time': normalize_hhmm(cfg.get('auto_import_time')),
        'dir': str(cfg.get('local_export_dir') or '').strip(),
        'last_date': str(cfg.get('last_auto_import_date') or ''),
        'last_at': cfg.get('last_auto_import_at'),
        'last_status': cfg.get('last_auto_import_status'),
        'last_summary': cfg.get('last_auto_import_summary') or '',
        'last_trigger': cfg.get('last_auto_import_trigger') or '',
    }


def is_auto_import_due(cfg: dict[str, Any], now_dt: datetime | None = None) -> bool:
    s = auto_import_settings(cfg)
    if not s['enabled'] or not s['dir']:
        return False
    cur = _now_local(now_dt)
    if s['last_date'] == cur.date().isoformat():
        return False
    hh, mm = (int(x) for x in s['run_time'].split(':'))
    return cur >= cur.replace(hour=hh, minute=mm, second=0, microsecond=0)


def server_can_read_dir(dir_path: str) -> bool:
    if not dir_path:
        return False
    try:
        return Path(dir_path).expanduser().is_dir()
    except OSError:
        return False


def _conv_key(conv: dict[str, Any]) -> str:
    name = str(conv.get('wechat_name') or conv.get('contact_name') or conv.get('name') or '').strip()
    return (name or str(conv.get('file_name') or '')).lower()[:120]


def conv_fingerprint(conv: dict[str, Any]) -> str:
    h = hashlib.sha256()
    h.update(str(conv.get('raw_text') or conv.get('content') or conv.get('text') or '').encode('utf-8', errors='ignore'))
    media_sig: list[str] = []
    for m in conv.get('media_files') or []:
        rel = str(m.get('rel_path') or m.get('file_name') or '')
        size = 0
        if m.get('raw_bytes') is not None:
            size = len(m.get('raw_bytes') or b'')
        elif m.get('abs_path'):
            try:
                size = Path(str(m['abs_path'])).stat().st_size
            except OSError:
                size = 0
        media_sig.append(f'{rel}:{size}')
    for sig in sorted(media_sig):
        h.update(b'\n' + sig.encode('utf-8', errors='ignore'))
    return h.hexdigest()


def _update_cfg(db, user, **fields: Any) -> dict[str, Any]:
    from .service import get_sync_config_row

    row = get_sync_config_row(db, user)
    p = {**(row.payload or {}), **fields}
    row.payload = p
    row.updated_at = now()
    db.flush()
    return p


def claim_auto_import(db, user, *, trigger: str, now_dt: datetime | None = None) -> None:
    """Mark today's auto-import as started so parallel workers / agent never double-run it."""
    _update_cfg(
        db,
        user,
        last_auto_import_date=_now_local(now_dt).date().isoformat(),
        last_auto_import_status='running',
        last_auto_import_trigger=trigger,
        last_auto_import_at=now(),
        last_auto_import_summary='正在读取聊天导出目录并导入…',
    )


def run_auto_import(
    app,
    db,
    user,
    *,
    convs: list[dict[str, Any]] | None = None,
    trigger: str = 'server_scheduler',
    force: bool = False,
    now_dt: datetime | None = None,
) -> dict[str, Any]:
    """Incrementally import tag-only customer chats from the export folder (or agent-pushed virtual files)."""
    from .ai_pipeline import normalize_conversation_item, scan_local_wechat_export_dir
    from .service import get_sync_config_row, ingest_wechat_daily_to_followups

    cfg = dict(get_sync_config_row(db, user).payload or {})
    today = _now_local(now_dt).date().isoformat()
    base_fields = {
        'last_auto_import_date': today,
        'last_auto_import_trigger': trigger,
        'last_auto_import_at': now(),
    }

    if convs is None:
        dir_path = str(cfg.get('local_export_dir') or '').strip()
        if not server_can_read_dir(dir_path):
            summary = f'保存目录 {dir_path or "（未设置）"} 在本机不可读，未执行导入'
            _update_cfg(db, user, **base_fields, last_auto_import_status='dir_missing', last_auto_import_summary=summary)
            return {'ok': False, 'status': 'dir_missing', 'summary': summary}
        convs, _ = scan_local_wechat_export_dir(dir_path, include_groups=False)

    prev_fps = dict(cfg.get('auto_import_fingerprints') or {})
    new_fps = dict(prev_fps)
    changed: list[dict[str, Any]] = []
    for item in convs:
        conv = normalize_conversation_item(item)
        key = _conv_key(conv)
        if not key or not conv.get('raw_text'):
            continue
        fp = conv_fingerprint({**item, **conv, 'media_files': item.get('media_files') or conv.get('media_files')})
        if force or prev_fps.get(key) != fp:
            changed.append(item)
        new_fps[key] = fp

    if not changed:
        summary = f'目录共 {len(convs)} 个会话，均无新增聊天或文件，本次跳过'
        _update_cfg(
            db,
            user,
            **base_fields,
            auto_import_fingerprints=new_fps,
            last_auto_import_status='no_changes',
            last_auto_import_summary=summary,
        )
        return {'ok': True, 'status': 'no_changes', 'summary': summary, 'scanned': len(convs), 'changed': 0}

    res = ingest_wechat_daily_to_followups(
        app,
        db,
        user,
        changed,
        channel='auto_import',
        strict_tag_only=True,
        force=False,
    )
    bits = [
        f'{len(changed)} 个会话有更新',
        f'导入打标签客户 {res.get("customers_synced", 0)} 位',
        f'新增 {res.get("days_created", 0)} 天 / 更新 {res.get("days_updated", 0)} 天跟进',
    ]
    if res.get('zip_unpacked_files'):
        bits.append(f'解压 {res["zip_unpacked_files"]} 份压缩包文件')
    if res.get('policies_imported'):
        bits.append(f'新增保单 {res["policies_imported"]} 条')
    if res.get('medical_reports_imported'):
        bits.append(f'新增体检报告 {res["medical_reports_imported"]} 份')
    summary = '自动导入完成：' + '，'.join(bits)
    _update_cfg(
        db,
        user,
        **base_fields,
        auto_import_fingerprints=new_fps,
        last_auto_import_status='succeeded',
        last_auto_import_summary=summary[:500],
    )
    return {
        'ok': True,
        'status': 'succeeded',
        'summary': summary,
        'scanned': len(convs),
        'changed': len(changed),
        'customers_synced': res.get('customers_synced', 0),
        'days_created': res.get('days_created', 0),
        'days_updated': res.get('days_updated', 0),
    }


def record_auto_import_failure(app, user_id: str, *, trigger: str, error: str) -> None:
    try:
        with app.state.Session() as db:
            user = db.get(User, user_id)
            if user:
                _update_cfg(
                    db,
                    user,
                    last_auto_import_status='failed',
                    last_auto_import_trigger=trigger,
                    last_auto_import_at=now(),
                    last_auto_import_summary=f'自动导入失败：{error[:300]}',
                )
                db.commit()
    except Exception:
        LOG.exception('Failed to record CRM auto-import failure')


def run_auto_import_in_background(app, user_id: str, *, convs: list[dict[str, Any]] | None, trigger: str) -> None:
    def _worker() -> None:
        try:
            with app.state.Session() as db:
                user = db.get(User, user_id)
                if not user:
                    return
                run_auto_import(app, db, user, convs=convs, trigger=trigger)
                db.commit()
        except Exception as exc:
            LOG.exception('CRM auto-import job failed')
            record_auto_import_failure(app, user_id, trigger=trigger, error=str(exc))

    threading.Thread(target=_worker, daemon=True, name=f'crm-auto-import-{user_id[:8]}').start()


def run_due_auto_imports(app, *, now_dt: datetime | None = None, background: bool = False) -> int:
    """Run due auto-imports for every user whose export folder is readable by this server."""
    due: list[tuple[str, str]] = []
    with app.state.Session() as db:
        for row in db.scalars(select(Record).where(Record.kind == SYNC_CONFIG_KIND)):
            if not live_record(row, SYNC_CONFIG_KIND):
                continue
            p = row.payload or {}
            if is_auto_import_due(p, now_dt) and server_can_read_dir(str(p.get('local_export_dir') or '')):
                due.append((row.id, row.owner_id))

    started = 0
    for row_id, owner_id in due:
        try:
            with app.state.Session() as db:
                user = db.get(User, owner_id)
                row = db.get(Record, row_id)
                if not user or not live_record(row, SYNC_CONFIG_KIND) or not is_auto_import_due(row.payload or {}, now_dt):
                    continue
                claim_auto_import(db, user, trigger='server_scheduler', now_dt=now_dt)
                db.commit()
            started += 1
            if background:
                run_auto_import_in_background(app, owner_id, convs=None, trigger='server_scheduler')
            else:
                with app.state.Session() as db:
                    user = db.get(User, owner_id)
                    run_auto_import(app, db, user, trigger='server_scheduler', now_dt=now_dt)
                    db.commit()
        except Exception as exc:
            LOG.exception('CRM scheduled auto-import failed')
            record_auto_import_failure(app, owner_id, trigger='server_scheduler', error=str(exc))
    return started


def _schedule_dispatch_due(p: dict[str, Any], created_at: str | None, cur: datetime) -> bool:
    stype = str(p.get('schedule_type') or 'daily')
    if stype == 'daily':
        if p.get('last_dispatched_date') == cur.date().isoformat():
            return False
        hh, mm = (int(x) for x in normalize_hhmm(p.get('run_time'), '21:00').split(':'))
        target = cur.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if cur < target:
            return False
        if created_at:
            try:
                created = datetime.fromisoformat(str(created_at).replace('Z', '+00:00')).astimezone(TZ)
                if created > target + timedelta(minutes=1):
                    return False
            except ValueError:
                pass
        return True
    if stype == 'interval_hours':
        try:
            hours = max(1, min(168, int(p.get('interval_hours') or 6)))
        except (TypeError, ValueError):
            hours = 6
        last_ts = p.get('last_dispatched_ts')
        if last_ts is None:
            try:
                last_ts = datetime.fromisoformat(str(created_at).replace('Z', '+00:00')).timestamp() if created_at else cur.timestamp()
            except ValueError:
                last_ts = cur.timestamp()
        return (cur.timestamp() - float(last_ts)) >= hours * 3600
    return False


def dispatch_due_workbuddy_schedules(app, *, now_dt: datetime | None = None) -> int:
    """Queue commands for due `workbuddy_mcp` rules so the WorkBuddy polling automation executes them."""
    from .service import create_wb_command

    cur = _now_local(now_dt)
    dispatched = 0
    with app.state.Session() as db:
        rows = list(db.scalars(select(Record).where(Record.kind == 'crm_wb_schedule')))
        for row in rows:
            if not live_record(row, 'crm_wb_schedule'):
                continue
            p = dict(row.payload or {})
            if not p.get('enabled', True) or str(p.get('executor_mode') or 'local_agent') != 'workbuddy_mcp':
                continue
            created_at = row.created_at.isoformat() if hasattr(row.created_at, 'isoformat') else str(row.created_at or '')
            if not _schedule_dispatch_due(p, created_at, cur):
                continue
            user = db.get(User, row.owner_id)
            if not user:
                continue
            # Never stack duplicates while a previous dispatch from this rule is still waiting
            pending = any(
                live_record(c, 'crm_wb_command')
                and (c.payload or {}).get('schedule_id') == row.id
                and (c.payload or {}).get('status') in ('pending', 'running')
                for c in db.scalars(select(Record).where(Record.kind == 'crm_wb_command', Record.owner_id == row.owner_id))
            )
            p['last_dispatched_date'] = cur.date().isoformat()
            p['last_dispatched_ts'] = cur.timestamp()
            if not pending:
                lookback = int(p.get('lookback_days') or 0)
                since = (cur.date() - timedelta(days=lookback)).isoformat() if lookback > 0 else str(p.get('since_date') or '')
                create_wb_command(
                    db,
                    user,
                    {
                        'dispatch_via': 'workbuddy_mcp',
                        'target_mode': p.get('target_mode') or 'all',
                        'tags': p.get('tags') or [],
                        'contact_name': p.get('contact_name') or '',
                        'since_date': since,
                        'include_groups': False,
                        'save_dir': p.get('save_dir') or '',
                        'custom_prompt': p.get('custom_prompt') or '',
                        'schedule_id': row.id,
                        'schedule_name': p.get('name') or '',
                    },
                )
                p['last_status'] = 'dispatched'
                p['last_summary'] = f'{cur.strftime("%Y-%m-%d %H:%M")} 已下发给 WorkBuddy，等待其轮询执行'
                dispatched += 1
            row.payload = p
            row.updated_at = now()
        db.commit()
    return dispatched


def start_crm_auto_import_loop(app) -> None:
    """Background daemon checking CRM auto-import & WorkBuddy rule dispatch every 60s."""
    if os.environ.get('PYTEST_CURRENT_TEST') or os.environ.get('ACQ_DISABLE_CRM_SCHEDULER') == '1':
        return
    if getattr(app.state, '_crm_auto_import_started', False):
        return
    app.state._crm_auto_import_started = True

    def _loop() -> None:
        time.sleep(20)
        while True:
            try:
                run_due_auto_imports(app, background=True)
            except Exception:
                LOG.exception('CRM auto-import loop error')
            try:
                dispatch_due_workbuddy_schedules(app)
            except Exception:
                LOG.exception('CRM WorkBuddy schedule dispatch loop error')
            time.sleep(60)

    def _upgrade_once() -> None:
        time.sleep(8)
        try:
            from .service import upgrade_existing_customers_followups

            with app.state.Session() as db:
                res = upgrade_existing_customers_followups(
                    app,
                    db,
                    user=None,
                    force=False,
                    commit_each=True,
                )
                db.commit()
                if res.get('upgraded_customers') or res.get('failed_customers'):
                    LOG.info(
                        'CRM follow-up skill auto-upgrade done: version=%s upgraded_customers=%s upgraded_followups=%s filtered_chitchat=%s failed=%s',
                        res.get('skill_version'),
                        res.get('upgraded_customers'),
                        res.get('upgraded_followups'),
                        res.get('filtered_chitchat_days'),
                        res.get('failed_customers'),
                    )
        except Exception:
            LOG.exception('CRM follow-up skill startup auto-upgrade failed')

    threading.Thread(target=_loop, name='crm-auto-import-scheduler', daemon=True).start()
    threading.Thread(target=_upgrade_once, name='crm-followup-skill-upgrade', daemon=True).start()
