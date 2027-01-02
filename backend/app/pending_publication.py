"""Prepare multiple publishing formats from a currently approved draft."""
from typing import Literal

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from .db import PublishTarget, PublishedPost, Record, User, live_record
from .integrations.kepu_caption import MAX_HASHTAGS, extract_source_hashtags
from .integrations.transcript import (
    manual_transcript_key,
    supported_identity,
    transcript_key,
    transcript_states,
)
from .integrations.transcript_corrector import apply_asr_glossary_fixes
from .pixel_media import SHORT_SKILLS, package_assets, package_for
from .rewrite import writer_context
from .security import can_record, require_record
from .writer_profiles import CONTENT_SKILLS
from .writing import build_context, resolve_writer_model_config

PublishSkill = Literal['original-video-writer', 'gzh-writer', 'tietu-writer', 'moments-writer']


class GenerationInput(BaseModel):
    version: int
    skills: list[PublishSkill] = Field(min_length=1, max_length=4)


def approved(row):
    return row.payload.get('approved_version') == row.payload.get('version') and bool(row.payload.get('version'))


def published_draft_markers(db, draft_ids: set[str]) -> tuple[set[str], set[tuple[str, int | None]]]:
    """Return (published_draft_ids, published_versions) across publish targets, posts, and schedules."""
    if not draft_ids:
        return set(), set()
    id_list = list(draft_ids)
    published_versions: set[tuple[str, int | None]] = set()
    published_draft_ids: set[str] = set()

    for target in db.scalars(
        select(PublishTarget).where(
            PublishTarget.draft_id.in_(id_list),
            PublishTarget.status == 'PUBLISHED',
        )
    ):
        published_versions.add((target.draft_id, target.draft_version))

    for post in db.scalars(
        select(PublishedPost).where(PublishedPost.draft_id.in_(id_list))
    ):
        if post.draft_id:
            published_draft_ids.add(post.draft_id)

    for sched in db.scalars(select(Record).where(Record.kind == 'schedules')):
        if not live_record(sched, 'schedules'):
            continue
        p = sched.payload or {}
        if p.get('draft_id') in draft_ids and p.get('status') == 'published':
            published_draft_ids.add(p['draft_id'])

    return published_draft_ids, published_versions


def parents_with_current_approved_children(approved_drafts: list[Record]) -> set[str]:
    """Parent draft IDs that already have at least one approved derivative for their current version."""
    approved_parent_versions = {
        row.id: row.payload.get('version')
        for row in approved_drafts
        if not row.payload.get('publish_derivative')
    }
    return {
        row.payload.get('parent_draft_id')
        for row in approved_drafts
        if row.payload.get('publish_derivative')
        and row.payload.get('parent_draft_id') in approved_parent_versions
        and row.payload.get('parent_version') == approved_parent_versions.get(row.payload.get('parent_draft_id'))
    }


def _user_brief(user_id: str | None, users_by_id: dict[str, User] | None) -> tuple[str | None, str | None]:
    if not user_id or not users_by_id:
        return None, None
    u = users_by_id.get(str(user_id))
    if not u:
        return None, None
    return u.username, u.name


def job_fields(job, users_by_id: dict[str, User] | None = None):
    p = job.payload
    status = p['status']
    default_progress = 100 if status == 'completed' else (20 if status == 'running' else (5 if status == 'queued' else 0))
    default_stage = (
        '已完成' if status == 'completed'
        else ('正在调用模型生成内容' if status == 'running' else ('排队等待执行' if status == 'queued' else '生成失败'))
    )
    op_username, op_name = _user_brief(job.owner_id, users_by_id)
    return {
        'id': job.id,
        'skill': p['context']['skill'],
        'status': status,
        'progress': int(p.get('progress') if p.get('progress') is not None else default_progress),
        'stage': p.get('stage') or default_stage,
        'started_at': p.get('started_at'),
        'created_at': job.created_at,
        'error': p.get('error'),
        'operator_id': job.owner_id,
        'operator_username': op_username,
        'operator_name': op_name,
    }


def draft_media_state(db, app, user, row, media_types) -> tuple[str | None, set[str]]:
    skill = row.payload.get('skill')
    types = media_types.get((row.id, row.payload['version']), set())
    has_layout = isinstance(row.payload.get('wechat_layout'), dict) and bool(row.payload.get('wechat_layout'))
    if package := package_for(db, row):
        status = 'generated' if package_assets(db, app, user, row, package) else 'generated_incomplete'
    else:
        if skill in SHORT_SKILLS:
            complete = 'video' in types
        elif row.payload.get('publish_derivative'):
            if skill == 'moments-writer':
                complete = bool(types & {'video', 'image', 'cover'})
            elif skill in ('gzh-writer', 'tietu-writer'):
                complete = bool(types & {'image', 'cover'}) or has_layout
            else:
                complete = bool(types & {'image', 'cover'})
        else:
            complete = bool(types & {'video', 'image', 'cover'}) or (skill in ('gzh-writer', 'tietu-writer') and has_layout)
        status = 'complete' if complete else None
    return status, types


def resolve_origin_material(db, user, row, draft_by_id=None, material_cache=None):
    material_id = None
    snapshot = None
    cur = row
    visited = set()
    for _ in range(8):
        if not cur or cur.id in visited:
            break
        visited.add(cur.id)
        payload = cur.payload or {}
        if not snapshot and isinstance(payload.get('material_snapshot'), dict):
            snapshot = payload.get('material_snapshot')
        if payload.get('material_id'):
            material_id = str(payload.get('material_id'))
            break
        next_id = payload.get('parent_draft_id') or payload.get('root_draft_id')
        if not next_id:
            break
        cur = draft_by_id.get(next_id) if draft_by_id is not None and next_id in draft_by_id else db.get(Record, next_id)
    if material_id:
        if material_cache is not None and material_id in material_cache:
            mat = material_cache[material_id]
        else:
            mat = db.get(Record, material_id)
            if material_cache is not None:
                material_cache[material_id] = mat
        if live_record(mat, 'materials'):
            if not can_record(db, user, mat):
                return None
            mp = mat.payload or {}
            return {
                'id': mat.id,
                'title': mp.get('title') or '未命名素材',
                'platform': mp.get('platform') or '',
                'author': mp.get('author') or '',
                'status': mp.get('status') or 'new',
                'source': mp.get('source') or '',
                'exists': True,
            }
    if snapshot and (snapshot.get('title') or snapshot.get('source')):
        return {
            'id': material_id or '',
            'title': snapshot.get('title') or '原始素材',
            'platform': snapshot.get('platform') or '',
            'author': snapshot.get('author') or '',
            'status': 'deleted',
            'source': snapshot.get('source') or '',
            'exists': False,
        }
    return None


def resolve_reference_transcript(
    db,
    user,
    row,
    draft_by_id=None,
    material_cache=None,
    transcript_map=None,
) -> str:
    material_id = None
    reference = ''
    cur = row
    visited = set()
    for _ in range(8):
        if not cur or cur.id in visited:
            break
        visited.add(cur.id)
        payload = cur.payload or {}
        if not reference:
            text = str(payload.get('reference') or '').strip()
            if text:
                reference = text
        if not material_id and payload.get('material_id'):
            material_id = str(payload.get('material_id'))
        if material_id and reference:
            break
        next_id = payload.get('parent_draft_id') or payload.get('root_draft_id')
        if not next_id:
            break
        cur = draft_by_id.get(next_id) if draft_by_id is not None and next_id in draft_by_id else db.get(Record, next_id)
    if material_id:
        if material_cache is not None and material_id in material_cache:
            mat = material_cache[material_id]
        else:
            mat = db.get(Record, material_id)
            if material_cache is not None:
                material_cache[material_id] = mat
        if not live_record(mat, 'materials') or not can_record(db, user, mat):
            return ''
        if not reference and transcript_map is not None:
            identity = supported_identity(mat.payload)
            state = (
                transcript_map.get(transcript_key(mat.id, identity))
                if identity
                else None
            ) or transcript_map.get(manual_transcript_key(mat.id))
            if isinstance(state, dict) and state.get('status') == 'completed':
                reference = str(state.get('text') or '').strip()
    return apply_asr_glossary_fixes(reference)[0] if reference else ''


PIXEL_ACTIVE_STATUSES = {'queued', 'calibrating', 'narrating', 'presenting', 'rendering', 'covering'}
AI_MEDIA_ACTIVE_STATUSES = {'queued', 'running'}
MEDIA_JOB_KINDS = (
    'pixel_media_jobs',
    'wechat_image_jobs',
    'social_card_jobs',
    'ai_cover_jobs',
    'baoyu_graphic_sessions',
)
PIXEL_STAGE_LABELS = {
    'queued': '排队等待生成',
    'calibrating': '正在视频校准',
    'narrating': '正在生成配音',
    'presenting': '正在合成数字人',
    'rendering': '正在渲染视频',
    'covering': '正在生成封面',
    'ready': '已生成，待确认关联',
    'failed': '视频生成失败',
}


def media_job_summary(job: Record, users_by_id: dict[str, User] | None = None) -> dict | None:
    p = job.payload or {}
    op_id = p.get('requested_by') or job.owner_id
    op_username, op_name = _user_brief(op_id, users_by_id)

    def _with_operator(out: dict) -> dict:
        if op_id:
            out['operator_id'] = op_id
        if op_username:
            out['operator_username'] = op_username
        if op_name:
            out['operator_name'] = op_name
        return out

    if job.kind == 'baoyu_graphic_sessions':
        active_skill = str(p.get('active_skill') or 'baoyu-xhs-images')
        if active_skill == 'baoyu-infographic':
            order = ('infographic', 'xhs', 'cover')
        elif active_skill == 'baoyu-cover-image':
            order = ('cover', 'xhs', 'infographic')
        else:
            order = ('xhs', 'infographic', 'cover')
        labels = {'xhs': '图文贴', 'infographic': '信息图', 'cover': '封面'}
        for key in order:
            sec = p.get(key)
            if not isinstance(sec, dict):
                continue
            st = str(sec.get('status') or '')
            if st in AI_MEDIA_ACTIVE_STATUSES:
                pct = max(5, min(99, int(sec.get('progress') or 5)))
                return _with_operator({
                    'id': job.id,
                    'kind': job.kind,
                    'status': st,
                    'active': True,
                    'progress': pct,
                    'stage': str(sec.get('stage') or f'正在生成{labels[key]}'),
                })
        for key in order:
            sec = p.get(key)
            if not isinstance(sec, dict):
                continue
            if str(sec.get('status') or '') == 'failed':
                return _with_operator({
                    'id': job.id,
                    'kind': job.kind,
                    'status': 'failed',
                    'active': False,
                    'progress': max(0, min(100, int(sec.get('progress') or 0))),
                    'stage': f'{labels[key]}生成失败',
                    'error': str(sec.get('error') or '生成失败，请点击查看并重试')[:200],
                })
        for key in order:
            sec = p.get(key)
            if not isinstance(sec, dict):
                continue
            if str(sec.get('status') or '') == 'ready':
                return _with_operator({
                    'id': job.id,
                    'kind': job.kind,
                    'status': 'ready',
                    'active': False,
                    'progress': 100,
                    'stage': f'{labels[key]}已生成，待确认关联',
                })
        return None

    status = str(p.get('status') or '')
    if job.kind == 'pixel_media_jobs':
        active = status in PIXEL_ACTIVE_STATUSES
        ready = status == 'ready'
        failed = status == 'failed'
        if not (active or ready or failed):
            return None
        pct = 100 if ready else max(0, min(100, int(p.get('progress') or 0)))
        stage = PIXEL_STAGE_LABELS.get(status, '视频生成中')
        if status == 'queued' and pct == 0:
            pct = 2
        out = {
            'id': job.id,
            'kind': job.kind,
            'status': status,
            'active': active,
            'progress': pct,
            'stage': stage,
        }
        if failed:
            out['error'] = str(p.get('error') or '生成失败，请点击查看并重试')[:200]
        return _with_operator(out)
    active = status in AI_MEDIA_ACTIVE_STATUSES
    ready = status == 'ready'
    failed = status == 'failed'
    if not (active or ready or failed):
        return None
    pct = 100 if ready else max(0, min(100, int(p.get('progress') or 0)))
    default_stage = (
        '生成失败'
        if failed
        else ('已生成，待勾选关联' if ready else ('排队等待生成' if status == 'queued' else '正在生成媒体'))
    )
    raw_stage = str(p.get('stage') or '').strip()
    if failed:
        if job.kind == 'ai_cover_jobs':
            stage = '封面生成失败'
        elif job.kind == 'social_card_jobs':
            stage = '图文卡片生成失败'
        elif job.kind == 'wechat_image_jobs':
            stage = '配图生成失败'
        else:
            stage = raw_stage or default_stage
    elif ready:
        previews = p.get('previews') or p.get('cards') or p.get('images') or []
        cnt = len(previews) if isinstance(previews, list) else 0
        if job.kind == 'ai_cover_jobs':
            stage = f'已生成 {cnt} 张封面，待关联' if cnt else '封面已生成，待关联'
        elif job.kind == 'social_card_jobs':
            stage = f'已生成 {cnt} 张卡片，待关联' if cnt else '卡片已生成，待关联'
        elif job.kind == 'wechat_image_jobs':
            stage = f'已生成 {cnt} 张配图，待关联' if cnt else '配图已生成，待关联'
        else:
            stage = raw_stage or default_stage
    else:
        stage = raw_stage or default_stage
    if status == 'queued' and pct == 0:
        pct = 5
    out = {
        'id': job.id,
        'kind': job.kind,
        'status': status,
        'active': active,
        'progress': pct,
        'stage': stage,
    }
    if failed:
        out['error'] = str(p.get('error') or '生成失败，请点击查看并重试')[:200]
    return _with_operator(out)


def draft_fields(
    db,
    app,
    user,
    row,
    media_types,
    draft_by_id=None,
    material_cache=None,
    media_jobs=None,
    transcript_map=None,
    published_draft_ids=None,
    published_versions=None,
    suppressed_parent_ids=None,
    users_by_id=None,
):
    fields = ('title', 'body', 'cover', 'publish_copy', 'skill', 'version', 'status',
              'approved_version', 'approved_at', 'parent_draft_id', 'parent_version',
              'publish_derivative', 'wechat_layout')
    status, types = draft_media_state(db, app, user, row, media_types)
    mjob = (media_jobs or {}).get((row.id, row.payload.get('version')))
    if mjob and not mjob.get('active') and status in ('complete', 'generated'):
        mjob = None
    version = row.payload.get('version')
    is_approved = approved(row)
    is_published = bool(
        (published_draft_ids and row.id in published_draft_ids)
        or (published_versions and (row.id, version) in published_versions)
    )
    has_media = status in ('complete', 'generated')
    suppressed_parent = bool(
        not row.payload.get('publish_derivative')
        and suppressed_parent_ids
        and row.id in suppressed_parent_ids
    )
    needs_media = bool(is_approved and not is_published and not has_media and not suppressed_parent)
    owner_username, owner_name = _user_brief(row.owner_id, users_by_id)
    approved_by_id = row.payload.get('approved_by')
    approved_by_username, approved_by_name = _user_brief(approved_by_id, users_by_id)
    operator_username = owner_username or approved_by_username
    operator_name = owner_name or approved_by_name
    return {**{key: row.payload.get(key) for key in fields}, 'id': row.id, 'ip_id': row.ip_id,
            'owner_id': row.owner_id,
            'owner_username': owner_username,
            'owner_name': owner_name,
            'approved_by_username': approved_by_username,
            'approved_by_name': approved_by_name,
            'operator_username': operator_username,
            'operator_name': operator_name,
            'updated_at': row.updated_at,
            'read_only': not can_record(db, user, row, write=True), 'media_status': status,
            'has_video': status == 'generated' or 'video' in types,
            'is_published': is_published,
            'needs_media': needs_media,
            'media_job': mjob,
            'origin_material': resolve_origin_material(db, user, row, draft_by_id, material_cache),
            'reference': resolve_reference_transcript(db, user, row, draft_by_id, material_cache, transcript_map)}


def rendition_writer(db, user, draft):
    saved = (draft.payload.get('writer_snapshot') or {}).get('id')
    if saved and not saved.startswith('default:'):
        row = db.get(Record, saved)
        if (not live_record(row, 'writers')
                or not can_record(db, user, row)):
            raise HTTPException(409, '当前稿件写手不可用，请核对写手状态和访问权限')
        if row.payload.get('status') != 'active':
            raise HTTPException(409, '请在「写手管理」更新并启用当前稿件的写手')
        return row
    if not saved:
        candidates = db.scalars(select(Record).where(Record.kind == 'writers', Record.owner_id == draft.owner_id)
                                .order_by(Record.updated_at.desc()))
        return next((row for row in candidates if live_record(row, 'writers')
                     and row.payload.get('is_default') and row.payload.get('status') == 'active'
                     and row.payload.get('skill') in (*CONTENT_SKILLS, None) and can_record(db, user, row)), None)
    return None


def register(app, get_db, current, audit, review_image_fields):
    def publication_jobs(db):
        return db.scalars(select(Record).where(Record.kind == 'jobs',
            Record.payload['context']['publish_derivative'].as_boolean().is_(True))
            .order_by(Record.created_at, Record.id))

    @app.get('/api/assets/pending-content')
    def pending_content(user=Depends(current), db=Depends(get_db)):
        drafts = [
            row for row in db.scalars(select(Record).where(Record.kind == 'drafts')
            .order_by(Record.created_at.desc()))
            if live_record(row, 'drafts') and can_record(db, user, row)
        ]
        approved_drafts = [row for row in drafts if approved(row)]
        approved_ids = {row.id for row in approved_drafts}
        published_draft_ids, published_versions = published_draft_markers(db, approved_ids)
        suppressed_parent_ids = parents_with_current_approved_children(approved_drafts)
        media_types = {}
        for asset in db.scalars(select(Record).where(Record.kind == 'assets')):
            if live_record(asset, 'assets') and can_record(db, user, asset):
                p = asset.payload
                if p.get('source_type') != 'ai_generated' and app.state.ops_service._asset_record_available(asset):
                    media_types.setdefault((p.get('draft_id'), p.get('draft_version')), set()).add(p['type'])
        media_job_rows: list[Record] = []
        for mrow in db.scalars(
            select(Record)
            .where(Record.kind.in_(MEDIA_JOB_KINDS))
            .order_by(Record.updated_at.desc(), Record.created_at.desc(), Record.id.desc())
        ):
            if not live_record(mrow, mrow.kind) or not can_record(db, user, mrow):
                continue
            mp = mrow.payload or {}
            d_id = mp.get('draft_id')
            d_ver = mp.get('version')
            if not d_id or d_ver is None:
                continue
            # Skip cancelled jobs when finding the latest meaningful job per kind
            if str(mp.get('status') or '') == 'cancelled':
                continue
            media_job_rows.append(mrow)

        pub_job_rows = [job for job in publication_jobs(db) if can_record(db, user, job)]

        user_ids: set[str] = set()
        for row in drafts:
            if row.owner_id:
                user_ids.add(str(row.owner_id))
            if (row.payload or {}).get('approved_by'):
                user_ids.add(str(row.payload['approved_by']))
        for mrow in media_job_rows:
            if mrow.owner_id:
                user_ids.add(str(mrow.owner_id))
            if (mrow.payload or {}).get('requested_by'):
                user_ids.add(str(mrow.payload['requested_by']))
        for job in pub_job_rows:
            if job.owner_id:
                user_ids.add(str(job.owner_id))
        users_by_id: dict[str, User] = (
            {u.id: u for u in db.scalars(select(User).where(User.id.in_(list(user_ids))))}
            if user_ids
            else {}
        )

        media_jobs: dict[tuple[str, int], dict] = {}
        seen_latest_by_kind: set[tuple[str, int, str]] = set()
        for mrow in media_job_rows:
            mp = mrow.payload or {}
            d_id = mp.get('draft_id')
            d_ver = mp.get('version')
            kind_key = (str(d_id), int(d_ver), mrow.kind)
            if kind_key in seen_latest_by_kind:
                continue
            seen_latest_by_kind.add(kind_key)
            summary = media_job_summary(mrow, users_by_id)
            if not summary:
                continue
            mkey = (str(d_id), int(d_ver))
            existing_m = media_jobs.get(mkey)
            if existing_m is None or (summary['active'] and not existing_m['active']):
                media_jobs[mkey] = summary
        draft_by_id = {row.id: row for row in drafts}
        material_cache = {}
        transcript_map = transcript_states(db)

        def build_item(row):
            return draft_fields(
                db,
                app,
                user,
                row,
                media_types,
                draft_by_id,
                material_cache,
                media_jobs,
                transcript_map,
                published_draft_ids,
                published_versions,
                suppressed_parent_ids,
                users_by_id,
            )

        parents = {row.id: build_item(row) for row in approved_drafts}
        for row in approved_drafts:
            if row.payload.get('publish_derivative') and row.payload.get('skill') == 'tietu-writer':
                parents[row.id]['review_images'] = review_image_fields(db, user, row)

        for row in drafts:
            if not row.payload.get('publish_derivative'):
                continue
            parent_id = row.payload.get('parent_draft_id')
            if not parent_id or parent_id == row.id:
                continue
            root_id = parent_id
            visited = {row.id}
            while root_id and root_id not in parents and root_id not in visited:
                visited.add(root_id)
                prow = draft_by_id.get(root_id)
                if not prow or not prow.payload.get('publish_derivative'):
                    break
                root_id = prow.payload.get('parent_draft_id')
            source = parents.get(root_id)
            if source and root_id != row.id:
                existing_node = parents.pop(row.id, None)
                grandchildren = existing_node.pop('children', []) if existing_node is not None else []
                child = existing_node if existing_node is not None else build_item(row)
                if child['skill'] == 'tietu-writer' and 'review_images' not in child:
                    child['review_images'] = review_image_fields(db, user, row)
                source.setdefault('children', []).append(child)
                if grandchildren:
                    source['children'].extend(grandchildren)
        queued = {}
        for job in pub_job_rows:
            ctx = job.payload['context']
            parent = parents.get(ctx['parent_draft_id'])
            if parent and ctx['parent_version'] == parent['version']:
                queued.setdefault(parent['id'], {})[ctx['skill']] = job
        for parent in parents.values():
            # Completed results are represented by the independently visible draft.
            parent['jobs'] = [job_fields(job, users_by_id) for job in queued.get(parent['id'], {}).values()
                              if job.payload['status'] != 'completed']
            children = parent.setdefault('children', [])
            children.sort(
                key=lambda ch: (
                    1 if ch.get('needs_media') else 0,
                    1 if not (ch.get('approved_version') == ch.get('version') and ch.get('status') == 'approved') else 0,
                    ch.get('approved_at') or ch.get('updated_at') or '',
                ),
                reverse=True,
            )
            approved_children = [
                ch for ch in children
                if ch.get('approved_version') == ch.get('version') and ch.get('status') == 'approved'
            ]
            latest_child_approved_at = max(
                (ch.get('approved_at') or '' for ch in approved_children),
                default='',
            ) or None
            activity_candidates = [
                parent.get('approved_at') or '',
                latest_child_approved_at or '',
                *(ch.get('updated_at') or '' for ch in children),
                *(job.get('created_at') or '' for job in parent['jobs']),
            ]
            parent['approved_children_count'] = len(approved_children)
            parent['need_media_count'] = (1 if parent.get('needs_media') else 0) + sum(
                1 for ch in children if ch.get('needs_media')
            )
            parent['latest_child_approved_at'] = latest_child_approved_at
            parent['latest_activity_at'] = max(activity_candidates, default='') or parent.get('approved_at')
        return sorted(
            parents.values(),
            key=lambda row: (row.get('latest_activity_at') or '', row.get('approved_at') or ''),
            reverse=True,
        )

    @app.post('/api/assets/pending-content/{key}/generate')
    def generate(key: str, data: GenerationInput, user=Depends(current), db=Depends(get_db)):
        draft = db.get(Record, key)
        if not live_record(draft, 'drafts'):
            raise HTTPException(404, '稿件不存在')
        require_record(db, user, draft, write=True)
        source = draft.payload
        if source.get('publish_derivative'):
            raise HTTPException(409, '请使用审批原稿继续生成')
        if data.version != source['version'] or not approved(draft):
            raise HTTPException(409, '原稿审批版本已变更，请刷新列表')
        requested = dict.fromkeys(data.skills)
        existing = {}
        for job in publication_jobs(db):
            if not can_record(db, user, job):
                continue
            ctx = job.payload['context']
            if ctx['parent_draft_id'] != key or ctx['parent_version'] != data.version or ctx['skill'] not in requested:
                continue
            if job.payload['status'] in ('queued', 'running') or (
                job.payload['status'] == 'completed' and live_record(db.get(Record, job.payload.get('draft_id')), 'drafts')
            ):
                existing[ctx['skill']] = job
        remaining = requested.keys() - existing.keys()
        if remaining:
            settings = db.get(Record, 'system-settings')
            model = resolve_writer_model_config(settings.payload if settings else {}, skill=next(iter(remaining), None))
            if not model.get('enabled') or not all(model.get(field) for field in ('base_url', 'model', 'api_key_encrypted')):
                raise HTTPException(409, '管理员尚未启用模型配置')
            draft_owner = db.get(User, draft.owner_id) if draft.owner_id else None
            context_user = draft_owner if (draft_owner and draft_owner.active) else user
            writer = rendition_writer(db, context_user, draft)
            ip = db.get(Record, draft.ip_id) if draft.ip_id else None
            credits_svc = getattr(app.state, 'credits', None)
            reserved_holds = {}
            if credits_svc is not None:
                try:
                    for skill in requested:
                        if skill not in remaining:
                            continue
                        reserved_holds[skill] = credits_svc.reserve_credits(
                            user_id=user.id,
                            user_role=user.role,
                            team_id=user.team_id,
                            action_key='biz_ai_copywriting',
                            ref_kind='pending_pub_job',
                            ref_id=f'{key}:{skill}',
                        )
                except Exception as exc:
                    for h in reserved_holds.values():
                        credits_svc.settle_credits(h, success=False, error_message=str(exc))
                    raise
            for skill in requested:
                if skill not in remaining:
                    continue
                ctx = build_context(None, None, source['title'], skill)
                ctx['ip_id'] = draft.ip_id
                ctx.update(parent_draft_id=key, parent_version=data.version, publish_derivative=True,
                           original_body=source['body'],
                           root_draft_id=source.get('root_draft_id') or key)
                origin_mat = db.get(Record, source['material_id']) if source.get('material_id') else None
                if live_record(origin_mat, 'materials') and can_record(db, context_user, origin_mat):
                    ctx['material_id'] = source['material_id']
                src_tags = extract_source_hashtags(
                    extra_tags=source.get('source_hashtags') or (),
                    max_count=MAX_HASHTAGS,
                )
                if not src_tags and live_record(origin_mat, 'materials'):
                    src_tags = extract_source_hashtags(
                        str(origin_mat.payload.get('title') or ''),
                        str(origin_mat.payload.get('body') or ''),
                        origin_mat.payload.get('tags') if isinstance(origin_mat.payload.get('tags'), list) else None,
                        max_count=MAX_HASHTAGS,
                    )
                if not src_tags and isinstance(source.get('material_snapshot'), dict):
                    snap = source['material_snapshot']
                    src_tags = extract_source_hashtags(
                        str(snap.get('title') or ''),
                        str(snap.get('body') or ''),
                        max_count=MAX_HASHTAGS,
                    )
                if src_tags:
                    ctx['source_hashtags'] = src_tags
                if ip is None:
                    ctx['generic_material'] = True
                if skill == 'original-video-writer':
                    ctx['prompt'] += (
                        '\n以以下已审通用母稿为内容依据，适配为可直接拍摄朗读的短视频口播稿。'
                        '严禁大幅删减母稿或把多分钟深度内容压缩成 1 分钟简短摘要；'
                        '必须完整保留母稿的全部核心判断、分档/步骤拆解、产品与方案对比维度、数字边界与避坑细节，'
                        '篇幅贴近原母稿体量（约母稿的 85%–115%），不添加未经证实的产品、数字、案例或承诺。'
                        '\n已批准原稿正文：\n' + source['body']
                    )
                else:
                    ctx['prompt'] += ('\n以以下已审稿件为内容依据，按本次文体重新组织。'
                                      '保留原稿中的事实边界，不添加未经证实的产品、数字、案例或承诺。'
                                      '\n已批准原稿正文：\n' + source['body'])
                ctx['source_owner_id'] = context_user.id
                ctx = writer_context(db, context_user, ctx, writer.id if writer else 'default:' + skill,
                                     writer.payload['version'] if writer else 1,
                                     knowledge_query=source['body'][:5000], generic=ip is None)
                from .integrations.writing_skills import apply_writing_skill_strategy
                apply_writing_skill_strategy(
                    ctx,
                    skill=skill,
                    topic=str(source.get('title') or ''),
                    reference_text=str(source.get('body') or ''),
                    koubo_route='auto' if skill in ('original-video-writer', 'viral-rewrite-writer') else None,
                    db=db,
                    user=context_user,
                )
                jpayload = {'context': ctx, 'status': 'queued', 'progress': 5, 'stage': '排队等待执行', 'attempts': 0}
                if skill in reserved_holds:
                    jpayload['credits_op_id'] = reserved_holds[skill].op_id
                job = Record(kind='jobs', ip_id=draft.ip_id, owner_id=user.id, payload=jpayload)
                db.add(job)
                existing[skill] = job
            audit(db, user, '提交待发布内容生成', key)
            db.flush()
        return {'jobs': [job_fields(existing[skill]) for skill in requested]}
