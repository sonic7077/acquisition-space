"""System notification feed, persistent read-state, and pending-publication counter."""
from __future__ import annotations

from fastapi import Depends
from pydantic import BaseModel, Field
from sqlalchemy import select

from .db import AuthChallenge, ExecutorNode, PublishTarget, PublishedPost, Record, live_record, now
from .pending_publication import approved, draft_media_state
from .permissions import has_feature
from .security import can_access_owner, can_record

NOTIFICATION_STATE_PREFIX = 'notification-state-'
MAX_READ_IDS = 500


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


def collect_notifications(db, app, user, limit: int = 40) -> list[dict]:
    items: list[dict] = []

    # 1. Collection & data sync runs
    if has_feature(db, user, 'materials'):
        runs = list(db.scalars(
            select(Record).where(Record.kind == 'collection_runs').order_by(Record.updated_at.desc()).limit(30)
        ))
        for row in runs:
            if not can_record(db, user, row):
                continue
            p = row.payload or {}
            status = p.get('status')
            if status not in ('completed', 'partial', 'failed'):
                continue
            is_sync = p.get('task') == 'feishu_sync'
            label = '数据同步' if is_sync else (p.get('options') or {}).get('keywords') or '内容采集'
            if status == 'completed':
                level = 'success'
                title = f'{label}已完成'
                msg = f"已同步 {p.get('processed', 0)} 条记录" if is_sync else f"入库 {p.get('materials', 0)} 条作品 / {p.get('comments', 0)} 条评论"
            elif status == 'partial':
                level = 'warn'
                title = f'{label}部分完成'
                msg = (p.get('error') or '部分步骤存在异常，可进入选题库查看详情')[:140]
            else:
                level = 'error'
                title = f'{label}失败'
                msg = (p.get('error') or '任务执行失败，可手动重试')[:140]
            items.append({
                'id': f'run:{row.id}:{status}',
                'category': 'sync' if is_sync else 'collection',
                'level': level,
                'title': title,
                'message': msg,
                'created_at': p.get('finished_at') or row.updated_at or row.created_at,
                'page': 'materials',
                'target_id': None,
            })

        # 2. Material transcript completions & final failures
        transcripts = list(db.scalars(
            select(Record).where(Record.kind == 'material_transcript').order_by(Record.updated_at.desc()).limit(30)
        ))
        for row in transcripts:
            if not can_record(db, user, row):
                continue
            p = row.payload or {}
            status = p.get('status')
            mat_id = p.get('material_id')
            mat = db.get(Record, mat_id) if mat_id else None
            mat_title = ((mat.payload or {}).get('title') if mat else None) or '视频素材'
            short_title = mat_title[:24] + ('…' if len(mat_title) > 24 else '')
            if status == 'failed':
                items.append({
                    'id': f'transcript:{row.id}:failed:{row.updated_at}',
                    'category': 'transcript',
                    'level': 'error',
                    'title': f'逐字稿提取失败：{short_title}',
                    'message': (p.get('error') or '多次重试后仍提取失败，可在选题库手动重试或补录')[:140],
                    'created_at': row.updated_at or row.created_at,
                    'page': 'materials',
                    'target_id': None,
                })
            elif status == 'completed':
                feishu_state = p.get('feishu') or {}
                if feishu_state.get('status') in ('failed', 'conflict'):
                    items.append({
                        'id': f'transcript-sync:{row.id}:{feishu_state.get("status")}:{row.updated_at}',
                        'category': 'sync',
                        'level': 'warn',
                        'title': f'逐字稿同步异常：{short_title}',
                        'message': (feishu_state.get('message') or '逐字稿已在本地保存，可在选题库点击重新同步')[:140],
                        'created_at': row.updated_at or row.created_at,
                        'page': 'materials',
                        'target_id': None,
                    })

    # 3. AI writing & derivative generation jobs
    jobs = list(db.scalars(
        select(Record).where(Record.kind == 'jobs').order_by(Record.updated_at.desc()).limit(25)
    ))
    for row in jobs:
        if not can_record(db, user, row):
            continue
        p = row.payload or {}
        status = p.get('status')
        if status not in ('completed', 'failed'):
            continue
        ctx = p.get('context') or {}
        topic = (ctx.get('topic') or 'AI 写作任务')[:24]
        is_deriv = bool(ctx.get('publish_derivative'))
        is_analysis = bool(p.get('analysis_id'))
        page = 'assets' if is_deriv else ('writers' if is_analysis else 'drafts')
        target_id = p.get('draft_id') if page in ('drafts', 'assets') else None
        if status == 'completed':
            items.append({
                'id': f'job:{row.id}:completed',
                'category': 'writing',
                'level': 'success',
                'title': f'{"待发布内容" if is_deriv else ("写手分析" if is_analysis else "待审稿件")}已生成：{topic}',
                'message': '点击前往查看结果并继续下一步流程',
                'created_at': row.updated_at or row.created_at,
                'page': page,
                'target_id': target_id,
            })
        else:
            items.append({
                'id': f'job:{row.id}:failed',
                'category': 'writing',
                'level': 'error',
                'title': f'AI 写作失败：{topic}',
                'message': (p.get('error') or '生成任务失败，请核对模型配置后重试')[:140],
                'created_at': row.updated_at or row.created_at,
                'page': page,
                'target_id': None,
            })

    # 4. Draft review reminders for approvers (admin / leader)
    if user.role in ('admin', 'leader') and has_feature(db, user, 'drafts'):
        drafts = list(db.scalars(
            select(Record).where(Record.kind == 'drafts').order_by(Record.updated_at.desc()).limit(20)
        ))
        for row in drafts:
            if not live_record(row, 'drafts') or not can_record(db, user, row):
                continue
            p = row.payload or {}
            if p.get('status') == 'pending' and not approved(row):
                title_text = (p.get('title') or '未命名稿件')[:24]
                items.append({
                    'id': f'draft-review:{row.id}:v{p.get("version", 1)}',
                    'category': 'review',
                    'level': 'info',
                    'title': f'待审核稿件：{title_text}',
                    'message': '稿件等待审阅批准，通过后将流转至待发布任务',
                    'created_at': row.updated_at or row.created_at,
                    'page': 'drafts',
                    'target_id': row.id,
                })

    # 5. Video generation jobs (pixel_media_jobs)
    if has_feature(db, user, 'assets'):
        media_jobs = list(db.scalars(
            select(Record).where(Record.kind == 'pixel_media_jobs').order_by(Record.updated_at.desc()).limit(20)
        ))
        for row in media_jobs:
            if not can_record(db, user, row):
                continue
            p = row.payload or {}
            status = p.get('status')
            if status not in ('completed', 'failed'):
                continue
            draft_id = p.get('draft_id')
            draft = db.get(Record, draft_id) if draft_id else None
            dtitle = ((draft.payload or {}).get('title') if draft else None) or '成片任务'
            items.append({
                'id': f'media-job:{row.id}:{status}',
                'category': 'media',
                'level': 'success' if status == 'completed' else 'error',
                'title': f'视频生成{"完成" if status == "completed" else "失败"}：{dtitle[:24]}',
                'message': (p.get('error') or '已生成视频与封面，可直接前往待发布任务安排发布')[:140]
                if status == 'failed' else '已生成视频资产并关联到稿件，可安排发布',
                'created_at': row.updated_at or row.created_at,
                'page': 'assets',
                'target_id': draft_id,
            })

    # 6. Publish targets, auth challenges & executor nodes
    if has_feature(db, user, 'ops-tasks'):
        targets = list(db.scalars(
            select(PublishTarget).where(
                PublishTarget.status.in_(('PUBLISHED', 'FAILED', 'REJECTED', 'MISSED', 'UNKNOWN'))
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
            status = target.status
            if status == 'PUBLISHED':
                level, heading, msg = 'success', f'发布成功：{dtitle[:24]}', f'{target.platform} 已确认公开发布'
            elif status == 'MISSED':
                level, heading, msg = 'warn', f'发布已错过窗口：{dtitle[:24]}', f'{target.platform} 超过追发窗口，请到发布日历改期'
            elif status == 'UNKNOWN':
                level, heading, msg = 'warn', f'发布结果待核对：{dtitle[:24]}', f'{target.platform} 状态不明，已停止自动重发，请人工核对'
            else:
                level, heading, msg = 'error', f'发布失败：{dtitle[:24]}', f'{target.platform} 发布未成功，请检查账号或节点状态'
            items.append({
                'id': f'publish:{target.id}:{status}',
                'category': 'publish',
                'level': level,
                'title': heading,
                'message': msg,
                'created_at': target.published_at_utc or target.updated_at or target.created_at,
                'page': 'ops-tasks',
                'target_id': target.schedule_id,
            })

    if has_feature(db, user, 'ops-challenges'):
        challenges = list(db.scalars(
            select(AuthChallenge).where(AuthChallenge.status == 'WAITING_SCAN')
            .order_by(AuthChallenge.created_at.desc()).limit(10)
        ))
        for ch in challenges:
            if ch.created_by:
                if not can_access_owner(db, user, ch.created_by):
                    continue
            elif user.role != 'admin':
                continue
            items.append({
                'id': f'challenge:{ch.id}:{ch.status}',
                'category': 'auth',
                'level': 'warn',
                'title': f'账号待扫码授权：{ch.platform}',
                'message': '请前往授权中心扫码验证，避免定时发布中断',
                'created_at': ch.updated_at or ch.created_at,
                'page': 'ops-challenges',
                'target_id': None,
            })

    if has_feature(db, user, 'ops-accounts'):
        nodes = list(db.scalars(
            select(ExecutorNode).where(
                ExecutorNode.owner_user_id == user.id,
                ExecutorNode.revoked_at.is_(None),
                ExecutorNode.status.in_(('offline', 'mcp_error')),
            ).order_by(ExecutorNode.updated_at.desc()).limit(5)
        ))
        for node in nodes:
            items.append({
                'id': f'node:{node.id}:{node.status}:{node.updated_at}',
                'category': 'system',
                'level': 'warn',
                'title': f'本机执行端异常：{node.name}',
                'message': '发布端服务异常，请前往账号与授权检查修复' if node.status == 'mcp_error' else '执行端当前离线，自有视频发布与定时任务需要本机在线',
                'created_at': node.updated_at or node.created_at,
                'page': 'ops-accounts',
                'target_id': None,
            })

    # 7. Monitor & alert center (account login anomalies, abnormal works, cached punish feeds)
    if has_feature(db, user, 'ops-monitors'):
        ops_service = getattr(app.state, 'ops_service', None)
        accounts = []
        if ops_service is not None:
            try:
                accounts = ops_service.list_accounts(user)
            except Exception:
                accounts = []
        for acc in accounts:
            acc_id = acc.get('id') or ''
            nick = acc.get('nickname') or acc.get('platform_name') or '平台账号'
            platform_name = acc.get('platform_name') or acc.get('platform') or '平台'
            login_status = str(acc.get('login_status') or '').strip()
            ts = acc.get('updated_at') or acc.get('last_verified_at') or now()
            if login_status and login_status != '登录有效':
                items.append({
                    'id': f'monitor-login:{acc_id}:{login_status}',
                    'category': 'monitor',
                    'level': 'error',
                    'title': f'账号登录异常：{nick}',
                    'message': f'{platform_name}当前状态为「{login_status}」，请前往监控与告警或账号与授权处理',
                    'created_at': ts,
                    'page': 'ops-monitors',
                    'target_id': None,
                })
            abn_posts = int((acc.get('verify_summary') or {}).get('abnormalPostCount') or 0)
            if abn_posts > 0:
                items.append({
                    'id': f'monitor-abn-posts:{acc_id}:{abn_posts}',
                    'category': 'monitor',
                    'level': 'warn',
                    'title': f'异常作品告警：{nick}（{abn_posts} 条）',
                    'message': f'{platform_name}检测到 {abn_posts} 条异常/违规作品，请前往监控与告警核查处理',
                    'created_at': ts,
                    'page': 'ops-monitors',
                    'target_id': None,
                })
        punish_snaps = list(db.scalars(
            select(Record).where(Record.kind == 'ops_punish_snapshot').order_by(Record.updated_at.desc()).limit(10)
        ))
        seen_punish: set[str] = set()
        for snap in punish_snaps:
            if not can_record(db, user, snap):
                continue
            payload = snap.payload or {}
            snap_ts = payload.get('updated_at') or snap.updated_at or snap.created_at
            for idx, entry in enumerate(payload.get('items') or []):
                if not isinstance(entry, dict):
                    continue
                export_id = str(entry.get('exportId') or entry.get('id') or idx)
                acc_id = str(entry.get('account_id') or '')
                dedupe_key = f'{acc_id}:{export_id}'
                if dedupe_key in seen_punish:
                    continue
                seen_punish.add(dedupe_key)
                post_title = str(entry.get('title') or '未命名作品')
                short_post = post_title[:22] + ('…' if len(post_title) > 22 else '')
                reason = str(entry.get('reason') or entry.get('abnormalReason') or '检测到异常/违规状态，建议进入监控与告警设为仅自己可见')
                nick = str(entry.get('nickname') or '视频号账号')
                items.append({
                    'id': f'monitor-punish:{acc_id}:{export_id}',
                    'category': 'monitor',
                    'level': 'error',
                    'title': f'违规作品告警：{short_post}',
                    'message': f'{nick}：{reason}'[:140],
                    'created_at': entry.get('updated_at') or snap_ts,
                    'page': 'ops-monitors',
                    'target_id': None,
                })

    # 8. Unread DM alerts from heartbeat snapshot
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
                    ops_service.trigger_idle_dm_heartbeat(user)
                except Exception:
                    pass
        read_ids, read_all_before = _load_read_state(db, user.id)
        raw_items = collect_notifications(db, app, user, limit=bounded)
        result = []
        unread = 0
        for item in raw_items:
            ts = str(item.get('created_at') or '')
            is_read = item['id'] in read_ids or (bool(read_all_before) and bool(ts) and ts <= read_all_before)
            if not is_read:
                unread += 1
            result.append({**item, 'read': is_read})
        return {
            'unread_count': unread,
            'items': result,
            'pending_publish': pending_publish_summary(db, app, user),
            'unread_dm': unread_dm_summary(db, user),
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
        db.flush()
        return {'ok': True}
