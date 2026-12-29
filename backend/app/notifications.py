"""System notification feed, persistent read-state, and pending-publication counter."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import threading
import time
from fastapi import Depends
from pydantic import BaseModel, Field
from sqlalchemy import and_, func, or_, select

from .db import PublishTarget, PublishedPost, Record, live_record, now
from .pending_publication import approved, draft_media_state
from .permissions import has_feature
from .security import can_access_owner, can_ip, can_record

NOTIFICATION_STATE_PREFIX = 'notification-state-'
MAX_READ_IDS = 500
PLATFORM_LABELS = {'douyin': '抖音', 'xiaohongshu': '小红书', 'wechat_channels': '视频号'}
_LEGACY_SYNC_CACHE_TTL_SEC = 600.0
_LEGACY_SYNC_CACHE_MAX = 128
_LEGACY_SYNC_CACHE_LOCK = threading.Lock()


def _can_live_row_meta(db, user, kind: str, ip_id: str | None, owner_id: str | None) -> bool:
    if kind == 'import_batch':
        return user.role == 'admin' or owner_id == user.id
    if ip_id and not can_ip(db, user, ip_id):
        return False
    return can_access_owner(db, user, owner_id, write=False)


class ReadNotificationInput(BaseModel):
    ids: list[str] = Field(default_factory=list, max_length=200)
    all: bool = False


def _state_id(user_id: str) -> str:
    return NOTIFICATION_STATE_PREFIX + user_id


def _load_read_state(db, user_id: str) -> tuple[set[str], str]:
    row = db.get(Record, _state_id(user_id))
    if not row or not isinstance(row.payload, dict):
        return set(), ''
    return set(row.payload.get('read_ids') or []), str(row.payload.get('read_all_before') or '')


def pending_publish_summary(db, app, user) -> dict[str, int]:
    """Count approved drafts visible to user that have not yet finished publishing."""
    if not has_feature(db, user, 'assets'):
        return {'count': 0, 'need_media': 0, 'need_publish': 0}

    drafts = [
        row for row in db.scalars(select(Record).where(Record.kind == 'drafts'))
        if live_record(row, 'drafts') and approved(row) and can_record(db, user, row)
    ]
    if not drafts:
        return {'count': 0, 'need_media': 0, 'need_publish': 0}

    draft_ids = {row.id for row in drafts}
    published_versions: set[tuple[str, int | None]] = set()
    published_draft_ids: set[str] = set()

    for target in db.scalars(
        select(PublishTarget).where(
            PublishTarget.draft_id.in_(list(draft_ids)),
            PublishTarget.status == 'PUBLISHED',
        )
    ):
        published_versions.add((target.draft_id, target.draft_version))

    for post in db.scalars(
        select(PublishedPost).where(PublishedPost.draft_id.in_(list(draft_ids)))
    ):
        if post.draft_id:
            published_draft_ids.add(post.draft_id)

    for sched in db.scalars(select(Record).where(Record.kind == 'schedules')):
        if not live_record(sched, 'schedules'):
            continue
        p = sched.payload or {}
        if p.get('draft_id') in draft_ids and p.get('status') == 'published':
            published_draft_ids.add(p['draft_id'])

    media_types: dict[tuple[str, int | None], set[str]] = {}
    for asset in db.scalars(select(Record).where(Record.kind == 'assets')):
        if not live_record(asset, 'assets') or not can_record(db, user, asset):
            continue
        p = asset.payload or {}
        if p.get('draft_id') not in draft_ids:
            continue
        if p.get('source_type') != 'ai_generated' and app.state.ops_service._asset_record_available(asset):
            media_types.setdefault((p.get('draft_id'), p.get('draft_version')), set()).add(p.get('type'))

    approved_parent_versions = {
        row.id: row.payload.get('version')
        for row in drafts
        if not row.payload.get('publish_derivative')
    }
    parents_with_approved_children = {
        row.payload.get('parent_draft_id')
        for row in drafts
        if row.payload.get('publish_derivative')
        and row.payload.get('parent_draft_id') in approved_parent_versions
        and row.payload.get('parent_version') == approved_parent_versions.get(row.payload.get('parent_draft_id'))
    }

    need_media = 0
    need_publish = 0
    for row in drafts:
        version = row.payload.get('version')
        if row.id in published_draft_ids or (row.id, version) in published_versions:
            continue
        if not row.payload.get('publish_derivative') and row.id in parents_with_approved_children:
            continue
        media_status, _ = draft_media_state(db, app, user, row, media_types)
        has_media = media_status in ('complete', 'generated')
        if has_media:
            need_publish += 1
        else:
            need_media += 1

    return {'count': need_media, 'need_media': need_media, 'need_publish': need_publish}


def unread_dm_summary(db, user) -> dict[str, int | str]:
    """Return latest unread DM count from background/in-page heartbeat snapshot."""
    if not has_feature(db, user, 'ops-interactions'):
        return {'count': 0, 'sessions': 0, 'updated_at': ''}
    row = db.get(Record, f'ops-dm-snapshot-{user.id}')
    if not row or not isinstance(row.payload, dict):
        return {'count': 0, 'sessions': 0, 'updated_at': ''}
    return {
        'count': max(0, int(row.payload.get('unread_total') or 0)),
        'sessions': max(0, int(row.payload.get('unread_sessions') or 0)),
        'updated_at': str(row.payload.get('updated_at') or ''),
    }


def unread_comment_summary(db, user) -> dict[str, int | str]:
    """Return latest unread comment count from interaction snapshot."""
    if not has_feature(db, user, 'ops-interactions'):
        return {'count': 0, 'updated_at': ''}
    row = db.get(Record, f'ops-comment-snapshot-{user.id}')
    if not row or not isinstance(row.payload, dict):
        return {'count': 0, 'updated_at': ''}
    return {
        'count': max(0, int(row.payload.get('unread_total') or 0)),
        'updated_at': str(row.payload.get('updated_at') or ''),
    }


def unread_interactions_summary(db, user) -> dict[str, int | str]:
    """Combined unread interactions (comments + DMs) driving the left sidebar badge."""
    dm = unread_dm_summary(db, user)
    cm = unread_comment_summary(db, user)
    dm_cnt = int(dm.get('count') or 0)
    cm_cnt = int(cm.get('count') or 0)
    return {
        'count': dm_cnt + cm_cnt,
        'dm_count': dm_cnt,
        'dm_sessions': int(dm.get('sessions') or 0),
        'comment_count': cm_cnt,
        'updated_at': max(str(dm.get('updated_at') or ''), str(cm.get('updated_at') or '')),
    }


def transcript_queue_summary(db, user) -> dict:
    """Return active/queued/syncing transcript extraction progress visible to current user."""
    empty = {'active_count': 0, 'running_count': 0, 'queued_count': 0, 'syncing_count': 0, 'items': []}
    if not has_feature(db, user, 'materials'):
        return empty

    from .integrations.transcript import progress_view

    rows = list(
        db.scalars(
            select(Record)
            .where(
                Record.kind == 'material_transcript',
                func.json_extract(Record.payload, '$.deleted_at').is_(None),
                or_(
                    func.json_extract(Record.payload, '$.status').in_(('running', 'queued')),
                    and_(
                        func.json_extract(Record.payload, '$.status') == 'completed',
                        func.json_extract(Record.payload, '$.feishu.status') == 'pending',
                    ),
                ),
            )
            .order_by(Record.created_at.asc(), Record.id.asc())
        )
    )
    if not rows:
        return empty

    running_items: list[dict] = []
    queued_items: list[dict] = []
    syncing_items: list[dict] = []

    for row in rows:
        p = row.payload or {}
        material_id = str(p.get('material_id') or '').strip()
        if not material_id:
            continue
        material = db.get(Record, material_id)
        if not live_record(material, 'materials') or not can_record(db, user, material):
            continue
        state = progress_view(p)
        st = state.get('status')
        if st == 'running':
            item_status = 'running'
        elif st == 'queued':
            item_status = 'queued'
        elif st == 'completed' and (state.get('feishu') or {}).get('status') == 'pending':
            item_status = 'syncing'
        else:
            continue

        mp = material.payload or {}
        entry = {
            'id': row.id,
            'material_id': material.id,
            'title': str(mp.get('title') or '未命名视频素材')[:42],
            'platform': str(mp.get('platform') or ''),
            'status': item_status,
            'progress': max(0, min(100, int(state.get('progress') or (100 if item_status == 'syncing' else 0)))),
            'stage': (
                '正在同步逐字稿数据'
                if item_status == 'syncing'
                else str(state.get('stage') or ('正在提取逐字稿' if item_status == 'running' else '排队等待提取'))
            ),
            'retries': int(state.get('retries') or 0),
            'max_retries': int(state.get('max_retries') or 3),
            'queue_position': None,
            'page': 'pending-materials' if mp.get('status') == 'pending_rewrite' else 'materials',
            'updated_at': row.updated_at or row.created_at,
        }
        if item_status == 'running':
            running_items.append(entry)
        elif item_status == 'queued':
            queued_items.append(entry)
        else:
            syncing_items.append(entry)

    for idx, qitem in enumerate(queued_items, start=1):
        qitem['queue_position'] = idx

    ordered = [*running_items, *queued_items, *syncing_items]
    return {
        'active_count': len(ordered),
        'running_count': len(running_items),
        'queued_count': len(queued_items),
        'syncing_count': len(syncing_items),
        'items': ordered[:30],
    }


def _parse_iso_dt(value: str | None) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    except ValueError:
        return None


def _reconstruct_legacy_sync_counts(db, run_row: Record) -> tuple[dict[str, int], dict[str, int], bool]:
    """Reconstruct per-category breakdown for historical sync runs created before sync_counts existed."""
    from .integrations.feishu import KINDS, sync_rows

    p = run_row.payload or {}
    opts = p.get('options') if isinstance(p.get('options'), dict) else {}
    total = int(p.get('processed') or 0)
    if total <= 0:
        return {}, {}, False

    run_dict = {'id': run_row.id, 'ip_id': run_row.ip_id, 'owner_id': run_row.owner_id, 'options': opts}
    start_dt = _parse_iso_dt(p.get('started_at') or run_row.created_at)
    end_dt = _parse_iso_dt(p.get('finished_at') or run_row.updated_at or run_row.created_at)
    win_start = (start_dt - timedelta(seconds=15)) if start_dt else None
    win_end = (end_dt + timedelta(seconds=30)) if end_dt else None

    completed_tr_ids = {
        str((tr.payload or {}).get('material_id'))
        for tr in db.scalars(select(Record).where(Record.kind == 'material_transcript'))
        if (tr.payload or {}).get('material_id')
        and (tr.payload or {}).get('status') == 'completed'
        and str((tr.payload or {}).get('text') or '').strip()
    }

    def _in_window(ts_str: str | None) -> bool:
        dt = _parse_iso_dt(ts_str)
        if dt is None:
            return False
        if win_start and dt < win_start:
            return False
        if win_end and dt > win_end:
            return False
        return True

    def _existed_by_end(r: Record) -> bool:
        if not win_end:
            return True
        created = _parse_iso_dt(r.created_at)
        return created is None or created <= win_end

    # Pass 1: exact feishu_synced_at time window match
    win_counts = {'authors': 0, 'works': 0, 'comments': 0, 'transcripts': 0}
    scope_counts = {'authors': 0, 'works': 0, 'comments': 0, 'transcripts': 0}
    for name, kind in KINDS.items():
        for rec in sync_rows(db, kind, run_dict):
            rp = rec.payload or {}
            synced_at = rp.get('feishu_synced_at')
            if synced_at and _in_window(synced_at):
                win_counts[name] += 1
                if name == 'works' and rec.id in completed_tr_ids:
                    win_counts['transcripts'] += 1
            if (rp.get('feishu_record_id') or synced_at) and _existed_by_end(rec):
                scope_counts[name] += 1
                if name == 'works' and rec.id in completed_tr_ids:
                    scope_counts['transcripts'] += 1

    win_lib: dict[str, int] = {}
    scope_lib: dict[str, int] = {}
    if opts.get('include_library'):
        for lib_kind in ('knowledge', 'writers', 'drafts', 'ips'):
            win_lib[lib_kind] = 0
            scope_lib[lib_kind] = 0
            for rec in sync_rows(db, lib_kind, run_dict):
                rp = rec.payload or {}
                synced_at = rp.get('feishu_synced_at')
                if synced_at and _in_window(synced_at):
                    win_lib[lib_kind] += 1
                if (rp.get('feishu_record_id') or synced_at) and _existed_by_end(rec):
                    scope_lib[lib_kind] += 1

    win_total = win_counts['authors'] + win_counts['works'] + win_counts['comments'] + sum(win_lib.values())
    scope_total = scope_counts['authors'] + scope_counts['works'] + scope_counts['comments'] + sum(scope_lib.values())

    if win_total == total:
        return win_counts, win_lib, False
    if scope_total == total:
        return scope_counts, scope_lib, False
    if win_total > 0 and win_total >= scope_total:
        return win_counts, win_lib, True
    if scope_total > 0:
        return scope_counts, scope_lib, True
    return {}, {}, False


def _sync_notification_details(db, run_row: Record, app=None) -> tuple[str, list[dict[str, str]]]:
    payload = run_row.payload or {}
    total = int(payload.get('processed') or 0)
    sync_counts = payload.get('sync_counts') if isinstance(payload.get('sync_counts'), dict) else {}
    lib_counts = payload.get('library_counts') if isinstance(payload.get('library_counts'), dict) else {}
    opts = payload.get('options') if isinstance(payload.get('options'), dict) else {}
    reconstructed_approx = False
    if not sync_counts and total > 0:
        cache = None
        cache_key = (run_row.id, str(run_row.updated_at or ''), total)
        if app is not None:
            with _LEGACY_SYNC_CACHE_LOCK:
                cache = getattr(app.state, '_legacy_sync_counts_cache', None)
                if cache is None:
                    cache = {}
                    app.state._legacy_sync_counts_cache = cache
                cached = cache.get(cache_key)
                if cached and (time.monotonic() - cached[0]) < _LEGACY_SYNC_CACHE_TTL_SEC:
                    sync_counts, rec_lib, reconstructed_approx = cached[1]
                else:
                    cached = None
        else:
            cached = None
        if cached is None:
            sync_counts, rec_lib, reconstructed_approx = _reconstruct_legacy_sync_counts(db, run_row)
            if cache is not None:
                with _LEGACY_SYNC_CACHE_LOCK:
                    if len(cache) >= _LEGACY_SYNC_CACHE_MAX:
                        oldest_key = min(cache, key=lambda k: cache[k][0])
                        cache.pop(oldest_key, None)
                    cache[cache_key] = (time.monotonic(), (dict(sync_counts), dict(rec_lib), reconstructed_approx))
        if not lib_counts and rec_lib:
            lib_counts = rec_lib

    scope_label = '全量范围' if opts.get('all_scopes') else ('当前账号范围' if opts.get('writable_scopes') else '当前工作区')
    if sync_counts:
        authors_n = int(sync_counts.get('authors') or 0)
        works_n = int(sync_counts.get('works') or 0)
        comments_n = int(sync_counts.get('comments') or 0)
        transcripts_n = int(sync_counts.get('transcripts') or 0)
        lib_total = sum(int(lib_counts.get(k) or 0) for k in ('knowledge', 'writers', 'drafts', 'ips'))
        summed = authors_n + works_n + comments_n + lib_total
        metrics: list[dict[str, str]] = [
            {'label': '同步总计', 'value': f'{total} 条'},
            {'label': '对标博主', 'value': f'{authors_n} 位'},
            {'label': '爆款作品', 'value': f'{works_n} 条'},
            {'label': '客户评论', 'value': f'{comments_n} 条'},
        ]
        if transcripts_n > 0:
            metrics.append({'label': '含逐字稿', 'value': f'{transcripts_n} 条'})
        for key, lbl, unit in (
            ('knowledge', '知识库', '份'),
            ('writers', '写手规则', '个'),
            ('drafts', '改写稿件', '篇'),
            ('ips', 'IP账号', '个'),
        ):
            val = int(lib_counts.get(key) or 0)
            if val > 0:
                metrics.append({'label': lbl, 'value': f'{val} {unit}'})
        if reconstructed_approx and summed < total:
            metrics.append({'label': '其他/已清理', 'value': f'{total - summed} 条'})
        msg = f'共完成 {total} 条数据同步（博主 {authors_n} 位 · 作品 {works_n} 条 · 评论 {comments_n} 条）'
        return msg, metrics

    content_label = '博主 · 作品 · 评论 · 资料库' if opts.get('include_library') else '博主 · 作品 · 评论'
    metrics = [
        {'label': '同步总计', 'value': f'{total} 条'},
        {'label': '同步范围', 'value': scope_label},
        {'label': '数据类型', 'value': content_label},
        {'label': '同步状态', 'value': '已完成'},
    ]
    return f'共完成 {total} 条数据同步', metrics


def collect_notifications(db, app, user, limit: int = 40) -> list[dict]:
    items: list[dict] = []

    # 1. Completed collection & data sync runs (exclude partial/failed exception notices)
    if has_feature(db, user, 'materials'):
        runs = list(db.scalars(
            select(Record).where(Record.kind == 'collection_runs').order_by(Record.updated_at.desc()).limit(30)
        ))
        for row in runs:
            if not can_record(db, user, row):
                continue
            p = row.payload or {}
            status = p.get('status')
            if status != 'completed':
                continue
            is_sync = p.get('task') == 'feishu_sync'
            opts = p.get('options') if isinstance(p.get('options'), dict) else {}
            label = (
                '数据同步'
                if is_sync
                else (
                    '批量补采评论'
                    if opts.get('batch_material_ids')
                    else (opts.get('keywords') or ('作品补采评论' if opts.get('material_id') else '内容采集'))
                )
            )
            if is_sync:
                msg, metrics = _sync_notification_details(db, row, app=app)
            else:
                mats_n = int(p.get('materials') or 0)
                authors_n = int(p.get('authors') or 0)
                comments_n = int(p.get('comments') or 0)
                calls_n = int(p.get('calls') or 0)
                raw_fetched_n = int(p.get('raw_fetched') or 0)
                skipped_n = int(p.get('skipped_by_filter') or 0)
                skipped_time_n = int(p.get('skipped_by_time') or 0)
                skipped_rel_n = int(p.get('skipped_by_relevance') or 0)
                skipped_persona_n = int(p.get('skipped_by_persona') or 0)
                backup_used = str(p.get('used_backup_provider') or '').strip()
                cb = p.get('call_breakdown') if isinstance(p.get('call_breakdown'), dict) else {}
                plats = [PLATFORM_LABELS.get(str(x), str(x)) for x in (opts.get('platforms') or []) if x]
                metrics = [
                    {'label': '入库作品', 'value': f'{mats_n} 条'},
                    {'label': '入库评论', 'value': f'{comments_n} 条'},
                    {'label': '关联博主', 'value': f'{authors_n} 位'},
                    {'label': '实际调用', 'value': f'{calls_n} 次'},
                ]
                if cb:
                    parts = []
                    if cb.get('search'):
                        parts.append(f'搜索{int(cb["search"])}')
                    if cb.get('author'):
                        parts.append(f'博主{int(cb["author"])}')
                    if cb.get('comments'):
                        parts.append(f'评论{int(cb["comments"])}')
                    if cb.get('detail'):
                        parts.append(f'详情{int(cb["detail"])}')
                    if parts:
                        metrics.append({'label': '调用拆解', 'value': ' · '.join(parts)})
                if raw_fetched_n > 0 and (skipped_n or skipped_time_n or skipped_rel_n or skipped_persona_n):
                    metrics.append({'label': '平台返回', 'value': f'{raw_fetched_n} 条'})
                    filter_parts = []
                    if skipped_persona_n > 0:
                        filter_parts.append(f'人设{skipped_persona_n}')
                    if skipped_n > 0:
                        filter_parts.append(f'门槛{skipped_n}')
                    if skipped_time_n > 0:
                        filter_parts.append(f'时间{skipped_time_n}')
                    if skipped_rel_n > 0:
                        filter_parts.append(f'相关{skipped_rel_n}')
                    if filter_parts:
                        metrics.append({'label': '筛选过滤', 'value': ' · '.join(filter_parts)})
                elif skipped_n > 0:
                    metrics.append({'label': '门槛过滤', 'value': f'屏蔽 {skipped_n} 条'})
                if backup_used:
                    metrics.append({'label': '备源容灾', 'value': backup_used})
                if plats:
                    metrics.append({'label': '采集平台', 'value': ' · '.join(plats)})
                msg = f'入库 {mats_n} 条作品 / {comments_n} 条评论（实际调用 {calls_n} 次）'
            items.append({
                'id': f'run:{row.id}:{status}',
                'category': 'sync' if is_sync else 'collection',
                'level': 'success',
                'title': f'{label}已完成',
                'message': msg,
                'metrics': metrics,
                'created_at': p.get('finished_at') or row.updated_at or row.created_at,
                'page': 'materials',
                'target_id': None,
            })

    # 2. Completed AI writing & derivative generation jobs (lightweight SQL projection avoids loading multi-MB job payloads)
    job_rows = db.execute(
        select(
            Record.id,
            Record.ip_id,
            Record.owner_id,
            Record.created_at,
            Record.updated_at,
            func.json_extract(Record.payload, '$.context.topic'),
            func.json_extract(Record.payload, '$.context.publish_derivative'),
            func.json_extract(Record.payload, '$.analysis_id'),
            func.json_extract(Record.payload, '$.draft_id'),
        )
        .where(
            Record.kind == 'jobs',
            func.json_extract(Record.payload, '$.deleted_at').is_(None),
            func.json_extract(Record.payload, '$.status') == 'completed',
        )
        .order_by(Record.updated_at.desc())
        .limit(40)
    ).all()
    job_added = 0
    for j_id, j_ip, j_owner, j_created, j_updated, j_topic, j_deriv, j_analysis, j_draft_id in job_rows:
        if not _can_live_row_meta(db, user, 'jobs', j_ip, j_owner):
            continue
        topic = str(j_topic or 'AI 写作任务')[:24]
        is_deriv = bool(j_deriv)
        is_analysis = bool(j_analysis)
        page = 'assets' if is_deriv else ('writers' if is_analysis else 'drafts')
        target_id = j_draft_id if page in ('drafts', 'assets') else None
        items.append({
            'id': f'job:{j_id}:completed',
            'category': 'writing',
            'level': 'success',
            'title': f'{"待发布内容" if is_deriv else ("写手分析" if is_analysis else "待审稿件")}已生成：{topic}',
            'message': '点击前往查看结果并继续下一步流程',
            'created_at': j_updated or j_created,
            'page': page,
            'target_id': target_id,
        })
        job_added += 1
        if job_added >= 25:
            break

    # 3. Draft review reminders for approvers (admin / leader) — lightweight SQL projection avoids loading full draft bodies/history
    if user.role in ('admin', 'leader') and has_feature(db, user, 'drafts'):
        draft_rows = db.execute(
            select(
                Record.id,
                Record.ip_id,
                Record.owner_id,
                Record.created_at,
                Record.updated_at,
                func.json_extract(Record.payload, '$.title'),
                func.json_extract(Record.payload, '$.version'),
                func.json_extract(Record.payload, '$.approved_version'),
            )
            .where(
                Record.kind == 'drafts',
                func.json_extract(Record.payload, '$.deleted_at').is_(None),
                func.json_extract(Record.payload, '$.status') == 'pending',
            )
            .order_by(Record.updated_at.desc())
            .limit(40)
        ).all()
        draft_added = 0
        for d_id, d_ip, d_owner, d_created, d_updated, d_title, d_version, d_approved_ver in draft_rows:
            if not _can_live_row_meta(db, user, 'drafts', d_ip, d_owner):
                continue
            is_approved = bool(d_version) and d_approved_ver == d_version
            if not is_approved:
                title_text = str(d_title or '未命名稿件')[:24]
                items.append({
                    'id': f'draft-review:{d_id}:v{d_version or 1}',
                    'category': 'review',
                    'level': 'info',
                    'title': f'待审核稿件：{title_text}',
                    'message': '稿件等待审阅批准，通过后将流转至待发布任务',
                    'created_at': d_updated or d_created,
                    'page': 'drafts',
                    'target_id': d_id,
                })
                draft_added += 1
                if draft_added >= 20:
                    break

    # 4. Completed video generation jobs (pixel_media_jobs)
    if has_feature(db, user, 'assets'):
        media_jobs = list(db.scalars(
            select(Record).where(Record.kind == 'pixel_media_jobs').order_by(Record.updated_at.desc()).limit(20)
        ))
        for row in media_jobs:
            if not can_record(db, user, row):
                continue
            p = row.payload or {}
            if p.get('status') != 'completed':
                continue
            draft_id = p.get('draft_id')
            draft = db.get(Record, draft_id) if draft_id else None
            dtitle = ((draft.payload or {}).get('title') if draft else None) or '成片任务'
            items.append({
                'id': f'media-job:{row.id}:completed',
                'category': 'media',
                'level': 'success',
                'title': f'视频生成完成：{dtitle[:24]}',
                'message': '已生成视频资产并关联到稿件，可安排发布',
                'created_at': row.updated_at or row.created_at,
                'page': 'assets',
                'target_id': draft_id,
            })

    # 5. Published targets (success only)
    if has_feature(db, user, 'ops-tasks'):
        targets = list(db.scalars(
            select(PublishTarget).where(
                PublishTarget.status == 'PUBLISHED',
            ).order_by(PublishTarget.updated_at.desc()).limit(25)
        ))
        for target in targets:
            draft = db.get(Record, target.draft_id) if target.draft_id else None
            if target.created_by:
                if not can_access_owner(db, user, target.created_by):
                    continue
            elif user.role != 'admin' and not (draft and can_record(db, user, draft)):
                continue
            dtitle = ((draft.payload or {}).get('title') if draft else None) or target.platform
            items.append({
                'id': f'publish:{target.id}:PUBLISHED',
                'category': 'publish',
                'level': 'success',
                'title': f'发布成功：{dtitle[:24]}',
                'message': f'{target.platform} 已确认公开发布',
                'created_at': target.published_at_utc or target.updated_at or target.created_at,
                'page': 'ops-tasks',
                'target_id': target.schedule_id,
            })

    # 6. Unread DM notices from heartbeat snapshot
    if has_feature(db, user, 'ops-interactions'):
        dm_snap = db.get(Record, f'ops-dm-snapshot-{user.id}')
        if dm_snap and isinstance(dm_snap.payload, dict):
            snap_ts = str(dm_snap.payload.get('updated_at') or dm_snap.updated_at or dm_snap.created_at or '')
            for idx, entry in enumerate(dm_snap.payload.get('items') or []):
                if not isinstance(entry, dict):
                    continue
                unread_cnt = max(0, int(entry.get('unreadCount') or 0))
                if unread_cnt <= 0:
                    continue
                acc_id = str(entry.get('account_id') or '')
                sid = str(entry.get('sessionId') or idx)
                last_time = str(entry.get('lastTime') or '')
                peer = str(entry.get('peerNickname') or '私信用户')
                plat = str(entry.get('platform_name') or '平台')
                acc_nick = str(entry.get('account_nickname') or '')
                last_msg = str(entry.get('lastMessage') or '发来一条新消息')
                prefix = f'{plat} · {acc_nick}：' if acc_nick else f'{plat}：'
                items.append({
                    'id': f'dm-unread:{acc_id}:{sid}:{last_time}:{unread_cnt}',
                    'category': 'dm',
                    'level': 'info',
                    'title': f'新私信（{unread_cnt} 条未读）：{peer}',
                    'message': f'{prefix}{last_msg}'[:140],
                    'created_at': entry.get('updated_at') or snap_ts,
                    'page': 'ops-interactions',
                    'target_id': acc_id or None,
                })

    # 7. Active expired-account login reminders & precheck alerts (auto-cleared once account recovers)
    ops_service = getattr(app.state, 'ops_service', None)
    if ops_service is not None:
        try:
            health = ops_service.account_health_summary(user)
            expired_map = {
                str(a['id']): a
                for a in (health.get('accounts') or [])
                if a.get('availability_status') == 'platform_expired' and a.get('can_operate_node')
            }
            if expired_map:
                # Prefer precheck upcoming publish alert if exists for that account
                alerted_acc_ids: set[str] = set()
                for row in db.scalars(select(Record).where(Record.kind == 'account_login_alert')):
                    p = row.payload if isinstance(row.payload, dict) else {}
                    acc_id = str(p.get('account_id') or '')
                    if acc_id not in expired_map:
                        continue
                    acc_info = expired_map[acc_id]
                    alerted_acc_ids.add(acc_id)
                    exp_marker = str(p.get('expired_marker') or acc_info.get('login_expired_at') or '')
                    items.append({
                        'id': f'account-login-precheck:{row.id}:{exp_marker}',
                        'category': 'account_login',
                        'level': 'warn',
                        'title': f'排期前预警：{acc_info.get("nickname") or "业务账号"} 未登录',
                        'message': str(p.get('message') or f'{acc_info.get("platform_name")} 账号登录已失效，请尽快扫码重登'),
                        'created_at': row.updated_at or row.created_at,
                        'page': 'ops-accounts',
                        'target_id': acc_id,
                        'account_id': acc_id,
                        'account_nickname': acc_info.get('nickname') or '',
                        'platform_name': acc_info.get('platform_name') or '',
                        'can_operate_node': True,
                    })
                for acc_id, acc_info in expired_map.items():
                    if acc_id in alerted_acc_ids:
                        continue
                    exp_ts = str(acc_info.get('login_expired_at') or acc_info.get('login_checked_at') or now())
                    items.append({
                        'id': f'account-login-expired:{acc_id}:{exp_ts[:19]}',
                        'category': 'account_login',
                        'level': 'warn',
                        'title': f'业务账号未登录：{acc_info.get("nickname") or "未命名账号"}',
                        'message': f'{acc_info.get("platform_name") or "平台"} · {acc_info.get("login_status") or "登录失效"}，请点击「立即登录」扫码恢复',
                        'created_at': exp_ts,
                        'page': 'ops-accounts',
                        'target_id': acc_id,
                        'account_id': acc_id,
                        'account_nickname': acc_info.get('nickname') or '',
                        'platform_name': acc_info.get('platform_name') or '',
                        'can_operate_node': True,
                    })
        except Exception:
            pass

    # 8. Customer corrections on default-skill outputs (strictly admin-only notifications)
    if user.role == 'admin':
        try:
            from .customer_corrections import KIND as CORR_KIND, notification_id_for_correction
            corr_rows = db.scalars(
                select(Record)
                .where(Record.kind == CORR_KIND)
                .order_by(Record.updated_at.desc())
                .limit(25)
            ).all()
            for r in corr_rows:
                if not live_record(r, CORR_KIND):
                    continue
                cp = r.payload if isinstance(r.payload, dict) else {}
                actor = str(cp.get('user_name') or cp.get('username') or '客户')
                mod_label = str(cp.get('module_label') or '内容')
                sk_name = str(cp.get('skill_name') or '默认 Skill')
                t_title = str(cp.get('target_title') or '未命名内容')
                summary_txt = str(cp.get('summary') or cp.get('action_label') or '进行了手动改造')
                items.append({
                    'id': notification_id_for_correction(r),
                    'correction_id': r.id,
                    'category': 'customer_correction',
                    'level': 'info',
                    'title': f'客户纠错：{actor} 改造了{mod_label}',
                    'message': f'【{sk_name}】《{t_title}》— {summary_txt}',
                    'created_at': cp.get('updated_at') or r.updated_at or r.created_at,
                    'page': 'ops-corrections',
                    'target_id': r.id,
                    'admin_read_by': cp.get('admin_read_by') or [],
                })
        except Exception:
            pass

    items.sort(key=lambda item: str(item.get('created_at') or ''), reverse=True)
    return items[:limit]


def register(app, get_db, current):
    @app.get('/api/assets/pending-count')
    def pending_count(user=Depends(current), db=Depends(get_db)):
        return pending_publish_summary(db, app, user)

    @app.get('/api/notifications')
    def list_notifications(limit: int = 40, user=Depends(current), db=Depends(get_db)):
        bounded = max(1, min(limit, 80))
        if has_feature(db, user, 'ops-interactions'):
            ops_service = getattr(app.state, 'ops_service', None)
            if ops_service is not None:
                try:
                    ops_service.trigger_idle_dm_heartbeat(user, db=db)
                except Exception:
                    pass
        read_ids, read_all_before = _load_read_state(db, user.id)
        raw_items = collect_notifications(db, app, user, limit=bounded)
        result = []
        unread = 0
        for item in raw_items:
            ts = str(item.get('created_at') or '')
            admin_read_by = item.get('admin_read_by') if isinstance(item.get('admin_read_by'), list) else []
            is_read = (
                user.id in admin_read_by
                or item['id'] in read_ids
                or (bool(read_all_before) and bool(ts) and ts <= read_all_before)
            )
            if not is_read:
                unread += 1
            clean_item = {k: v for k, v in item.items() if k != 'admin_read_by'}
            result.append({**clean_item, 'read': is_read})
        pending_mat_count = 0
        if has_feature(db, user, 'materials'):
            draft_mat_ids = {
                str(mid)
                for (mid,) in db.execute(
                    select(func.json_extract(Record.payload, '$.material_id')).where(
                        Record.kind == 'drafts',
                        func.json_extract(Record.payload, '$.deleted_at').is_(None),
                        func.json_extract(Record.payload, '$.material_id').is_not(None),
                    )
                ).all()
                if mid
            }
            for _mid, m_ip, m_owner in db.execute(
                select(Record.id, Record.ip_id, Record.owner_id).where(
                    Record.kind == 'materials',
                    func.json_extract(Record.payload, '$.deleted_at').is_(None),
                    func.json_extract(Record.payload, '$.status') == 'pending_rewrite',
                )
            ).all():
                if str(_mid) in draft_mat_ids:
                    continue
                if _can_live_row_meta(db, user, 'materials', m_ip, m_owner):
                    pending_mat_count += 1
        account_health = {
            'revision': now(),
            'expired_operable_count': 0,
            'expired_readonly_count': 0,
            'node_offline_count': 0,
            'accounts': [],
        }
        ops_service = getattr(app.state, 'ops_service', None)
        if ops_service is not None:
            try:
                account_health = ops_service.account_health_summary(user)
            except Exception:
                pass
        dm_summary = unread_dm_summary(db, user)
        comment_summary = unread_comment_summary(db, user)
        interactions_summary = {
            'count': int(dm_summary['count']) + int(comment_summary['count']),
            'dm_count': int(dm_summary['count']),
            'dm_sessions': int(dm_summary['sessions']),
            'comment_count': int(comment_summary['count']),
            'updated_at': max(str(dm_summary['updated_at']), str(comment_summary['updated_at'])),
        }
        unread_corr_count = 0
        if user.role == 'admin':
            try:
                from .customer_corrections import unread_corrections_count
                unread_corr_count = unread_corrections_count(
                    db, user, read_ids=read_ids, read_all_before=read_all_before
                )
            except Exception:
                unread_corr_count = 0
        return {
            'unread_count': unread,
            'items': result,
            'pending_publish': pending_publish_summary(db, app, user),
            'pending_materials': {'count': pending_mat_count},
            'unread_corrections': {'count': unread_corr_count},
            'unread_dm': dm_summary,
            'unread_comments': comment_summary,
            'unread_interactions': interactions_summary,
            'transcript_queue': transcript_queue_summary(db, user),
            'account_health': account_health,
        }

    @app.post('/api/notifications/read')
    def mark_notifications_read(data: ReadNotificationInput, user=Depends(current), db=Depends(get_db)):
        key = _state_id(user.id)
        row = db.get(Record, key)
        payload = dict(row.payload) if row and isinstance(row.payload, dict) else {'read_ids': [], 'read_all_before': ''}
        read_ids = list(payload.get('read_ids') or [])
        if data.all:
            payload['read_all_before'] = now()
            seen = set(read_ids)
            for item in collect_notifications(db, app, user, limit=80):
                if item['id'] not in seen:
                    read_ids.append(item['id'])
                    seen.add(item['id'])
            payload['read_ids'] = read_ids[-MAX_READ_IDS:]
        if data.ids:
            seen = set(read_ids)
            for nid in data.ids:
                if nid and nid not in seen:
                    read_ids.append(nid)
                    seen.add(nid)
            payload['read_ids'] = read_ids[-MAX_READ_IDS:]
        if row is None:
            row = Record(id=key, kind='notification_state', owner_id=user.id, payload=payload)
            db.add(row)
        else:
            row.payload = payload
            row.updated_at = now()
        if data.all and user.role == 'admin':
            from .customer_corrections import KIND as CORR_KIND
            for r in db.scalars(select(Record).where(Record.kind == CORR_KIND)):
                if live_record(r, CORR_KIND):
                    cp = dict(r.payload or {})
                    rby = list(cp.get('admin_read_by') or [])
                    if user.id not in rby:
                        rby.append(user.id)
                        r.payload = {**cp, 'admin_read_by': rby}
        if data.ids and user.role == 'admin':
            from .customer_corrections import KIND as CORR_KIND
            corr_ids = {
                nid.split(':', 2)[1]
                for nid in data.ids
                if isinstance(nid, str) and nid.startswith('customer-correction:') and len(nid.split(':', 2)) >= 2
            }
            for cid in corr_ids:
                crow = db.get(Record, cid)
                if crow and live_record(crow, CORR_KIND):
                    cp = dict(crow.payload or {})
                    rby = list(cp.get('admin_read_by') or [])
                    if user.id not in rby:
                        rby.append(user.id)
                        crow.payload = {**cp, 'admin_read_by': rby}
        db.flush()
        return {'ok': True}
