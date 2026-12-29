"""Prepare multiple publishing formats from a currently approved draft."""
from typing import Literal

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from .db import Record, User, live_record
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


PIXEL_ACTIVE_STATUSES = {'queued', 'narrating', 'presenting', 'rendering', 'covering'}
AI_MEDIA_ACTIVE_STATUSES = {'queued', 'running'}
MEDIA_JOB_KINDS = ('pixel_media_jobs', 'wechat_image_jobs', 'social_card_jobs', 'ai_cover_jobs')
PIXEL_STAGE_LABELS = {
    'queued': '排队等待生成',
    'narrating': '正在生成配音',
    'presenting': '正在合成数字人',
    'rendering': '正在渲染视频',
    'covering': '正在生成封面',
    'ready': '已生成，待确认关联',
}


def media_job_summary(job: Record) -> dict | None:
    p = job.payload or {}
    status = str(p.get('status') or '')
    if job.kind == 'pixel_media_jobs':
        active = status in PIXEL_ACTIVE_STATUSES
        ready = status == 'ready'
        if not (active or ready):
            return None
        pct = 100 if ready else max(0, min(100, int(p.get('progress') or 0)))
        stage = PIXEL_STAGE_LABELS.get(status, '视频生成中')
        if status == 'queued' and pct == 0:
            pct = 2
        return {
            'id': job.id,
            'kind': job.kind,
            'status': status,
            'active': active,
            'progress': pct,
            'stage': stage,
        }
    active = status in AI_MEDIA_ACTIVE_STATUSES
    ready = status == 'ready'
    if not (active or ready):
        return None
    pct = 100 if ready else max(0, min(100, int(p.get('progress') or 0)))
    default_stage = '已生成，待勾选关联' if ready else ('排队等待生成' if status == 'queued' else '正在生成媒体')
    raw_stage = str(p.get('stage') or '').strip()
    if ready:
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
    return {
        'id': job.id,
        'kind': job.kind,
        'status': status,
        'active': active,
        'progress': pct,
        'stage': stage,
    }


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
):
    fields = ('title', 'body', 'cover', 'publish_copy', 'skill', 'version', 'status',
              'approved_version', 'approved_at', 'parent_draft_id', 'parent_version',
              'publish_derivative', 'wechat_layout')
    status, types = draft_media_state(db, app, user, row, media_types)
    mjob = (media_jobs or {}).get((row.id, row.payload.get('version')))
    if mjob and not mjob.get('active') and status in ('complete', 'generated'):
        mjob = None
    return {**{key: row.payload.get(key) for key in fields}, 'id': row.id, 'ip_id': row.ip_id,
            'read_only': not can_record(db, user, row, write=True), 'media_status': status,
            'has_video': status == 'generated' or 'video' in types,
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
        drafts = [row for row in db.scalars(select(Record).where(Record.kind == 'drafts')
                  .order_by(Record.created_at.desc())) if can_record(db, user, row)]
        media_types = {}
        for asset in db.scalars(select(Record).where(Record.kind == 'assets')):
            if live_record(asset, 'assets') and can_record(db, user, asset):
                p = asset.payload
                if p.get('source_type') != 'ai_generated' and app.state.ops_service._asset_record_available(asset):
                    media_types.setdefault((p.get('draft_id'), p.get('draft_version')), set()).add(p['type'])
        media_jobs: dict[tuple[str, int], dict] = {}
        for mrow in db.scalars(
            select(Record)
            .where(Record.kind.in_(MEDIA_JOB_KINDS))
            .order_by(Record.created_at.desc(), Record.id.desc())
        ):
            if not live_record(mrow, mrow.kind) or not can_record(db, user, mrow):
                continue
            mp = mrow.payload or {}
            d_id = mp.get('draft_id')
            d_ver = mp.get('version')
            if not d_id or d_ver is None:
                continue
            summary = media_job_summary(mrow)
            if not summary:
                continue
            mkey = (str(d_id), int(d_ver))
            existing_m = media_jobs.get(mkey)
            if existing_m is None or (summary['active'] and not existing_m['active']):
                media_jobs[mkey] = summary
        draft_by_id = {row.id: row for row in drafts}
        material_cache = {}
        transcript_map = transcript_states(db)
        parents = {
            row.id: draft_fields(db, app, user, row, media_types, draft_by_id, material_cache, media_jobs, transcript_map)
            for row in drafts if approved(row)
        }
        for row in drafts:
            if not row.payload.get('publish_derivative'):
                continue
            source = parents.get(row.payload.get('parent_draft_id'))
            if source:
                child = draft_fields(db, app, user, row, media_types, draft_by_id, material_cache, media_jobs, transcript_map)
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
