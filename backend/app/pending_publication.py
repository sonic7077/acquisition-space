"""Prepare multiple publishing formats from a currently approved draft."""
from typing import Literal

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from .db import Record, live_record
from .integrations.kepu_caption import MAX_HASHTAGS, extract_source_hashtags
from .pixel_media import SHORT_SKILLS, package_assets, package_for
from .rewrite import writer_context
from .security import can_record, require_record
from .writer_profiles import CONTENT_SKILLS
from .writing import build_context

PublishSkill = Literal['original-video-writer', 'gzh-writer', 'tietu-writer', 'moments-writer']


class GenerationInput(BaseModel):
    version: int
    skills: list[PublishSkill] = Field(min_length=1, max_length=4)


def approved(row):
    return row.payload.get('approved_version') == row.payload.get('version') and bool(row.payload.get('version'))


def job_fields(job):
    p = job.payload
    status = p['status']
    default_progress = 100 if status == 'completed' else (20 if status == 'running' else (5 if status == 'queued' else 0))
    default_stage = (
        '已完成' if status == 'completed'
        else ('正在调用模型生成内容' if status == 'running' else ('排队等待执行' if status == 'queued' else '生成失败'))
    )
    return {
        'id': job.id,
        'skill': p['context']['skill'],
        'status': status,
        'progress': int(p.get('progress') if p.get('progress') is not None else default_progress),
        'stage': p.get('stage') or default_stage,
        'started_at': p.get('started_at'),
        'created_at': job.created_at,
        'error': p.get('error'),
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


def draft_fields(db, app, user, row, media_types, draft_by_id=None, material_cache=None):
    fields = ('title', 'body', 'cover', 'publish_copy', 'skill', 'version', 'status',
              'approved_version', 'approved_at', 'parent_draft_id', 'parent_version',
              'publish_derivative', 'wechat_layout')
    status, types = draft_media_state(db, app, user, row, media_types)
    return {**{key: row.payload.get(key) for key in fields}, 'id': row.id, 'ip_id': row.ip_id,
            'read_only': not can_record(db, user, row, write=True), 'media_status': status,
            'has_video': status == 'generated' or 'video' in types,
            'origin_material': resolve_origin_material(db, user, row, draft_by_id, material_cache)}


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
        drafts = [row for row in db.scalars(select(Record).where(Record.kind == 'drafts')
                  .order_by(Record.created_at.desc())) if can_record(db, user, row)]
        media_types = {}
        for asset in db.scalars(select(Record).where(Record.kind == 'assets')):
            if live_record(asset, 'assets') and can_record(db, user, asset):
                p = asset.payload
                if p.get('source_type') != 'ai_generated' and app.state.ops_service._asset_record_available(asset):
                    media_types.setdefault((p.get('draft_id'), p.get('draft_version')), set()).add(p['type'])
        draft_by_id = {row.id: row for row in drafts}
        material_cache = {}
        parents = {row.id: draft_fields(db, app, user, row, media_types, draft_by_id, material_cache)
                   for row in drafts if approved(row)}
        for row in drafts:
            if not row.payload.get('publish_derivative'):
                continue
            source = parents.get(row.payload.get('parent_draft_id'))
            if source:
                child = draft_fields(db, app, user, row, media_types, draft_by_id, material_cache)
                if child['skill'] == 'tietu-writer':
                    child['review_images'] = review_image_fields(db, user, row)
                source.setdefault('children', []).append(child)
                parents.pop(row.id, None)
        queued = {}
        for job in publication_jobs(db):
            if not can_record(db, user, job):
                continue
            ctx = job.payload['context']
            parent = parents.get(ctx['parent_draft_id'])
            if parent and ctx['parent_version'] == parent['version']:
                queued.setdefault(parent['id'], {})[ctx['skill']] = job
        for parent in parents.values():
            # Completed results are represented by the independently visible draft.
            parent['jobs'] = [job_fields(job) for job in queued.get(parent['id'], {}).values()
                              if job.payload['status'] != 'completed']
            parent.setdefault('children', [])
        return sorted(parents.values(), key=lambda row: row['approved_at'] or '', reverse=True)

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
            model = settings.payload.get('model', {}) if settings else {}
            if not model.get('enabled') or not all(model.get(field) for field in ('base_url', 'model', 'api_key_encrypted')):
                raise HTTPException(409, '管理员尚未启用模型配置')
            writer = rendition_writer(db, user, draft)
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
                if source.get('material_id'):
                    ctx['material_id'] = source['material_id']
                src_tags = extract_source_hashtags(
                    extra_tags=source.get('source_hashtags') or (),
                    max_count=MAX_HASHTAGS,
                )
                if not src_tags and source.get('material_id'):
                    origin_mat = db.get(Record, source['material_id'])
                    if live_record(origin_mat, 'materials'):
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
                ctx['prompt'] += ('\n以以下已审稿件为内容依据，按本次文体重新组织。'
                                  '保留原稿中的事实边界，不添加未经证实的产品、数字、案例或承诺。'
                                  '\n已批准原稿正文：\n' + source['body'])
                ctx = writer_context(db, user, ctx, writer.id if writer else 'default:' + skill,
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
                    user=user,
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
