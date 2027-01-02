"""AI media generation for WeChat Official Account (公众号) and web image matching for 图文贴."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import logging
import mimetypes
from pathlib import Path
import threading
from typing import Literal

from fastapi import Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from .db import Record, User, live_record, now, uid
from .integrations import video_covers, web_images
from .integrations.common import IntegrationError
from .security import can_record, require_record
from scripts import social_cards

LOG = logging.getLogger(__name__)
DEFAULT_MEDIA_AI_CONCURRENCY = 4
MEDIA_AI_SEMAPHORE = threading.BoundedSemaphore(DEFAULT_MEDIA_AI_CONCURRENCY)
WECHAT_JOB_KIND = 'wechat_image_jobs'


@contextmanager
def _media_ai_slot(app, job_id: str):
    """Bound concurrent image/cover/card generation jobs to prevent CPU saturation and upstream 429s."""
    acquired = MEDIA_AI_SEMAPHORE.acquire(blocking=False)
    if not acquired:
        try:
            with app.state.Session() as db:
                row = db.get(Record, job_id)
                if row and row.payload.get('status') == 'queued':
                    row.payload = {**row.payload, 'stage': '任务排队中，等待可用生成通道'}
                    row.updated_at = now()
                    db.commit()
        except Exception:
            pass
        MEDIA_AI_SEMAPHORE.acquire()
    try:
        yield
    finally:
        MEDIA_AI_SEMAPHORE.release()
COVER_JOB_KIND = 'ai_cover_jobs'
SOCIAL_CARD_JOB_KIND = 'social_card_jobs'
CoverRatioLiteral = Literal['portrait', 'landscape', 'wechat_banner', 'square', 'wide']
COVER_RATIO_KEYS: tuple[str, ...] = ('wechat_banner', 'square', 'portrait', 'landscape', 'wide')
COVER_META = {
    'portrait': {'ratio': '3:4', 'dimensions': [900, 1200], 'label': '3:4 竖版封面', 'file_tag': '3x4'},
    'landscape': {'ratio': '4:3', 'dimensions': [1200, 900], 'label': '4:3 横版封面', 'file_tag': '4x3'},
    'wechat_banner': {'ratio': '2.35:1', 'dimensions': [900, 383], 'label': '2.35:1 公众号头条封面', 'file_tag': '235x100'},
    'square': {'ratio': '1:1', 'dimensions': [900, 900], 'label': '1:1 方形封面', 'file_tag': '1x1'},
    'wide': {'ratio': '16:9', 'dimensions': [1280, 720], 'label': '16:9 宽屏横封', 'file_tag': '16x9'},
}


class WechatGenerateInput(BaseModel):
    version: int = Field(ge=1)
    include_cover: bool = True
    body_count: int = Field(default=2, ge=0, le=3)
    body_ratio: Literal['16:9', '4:3', '1:1'] = '16:9'


class AiCoverGenerateInput(BaseModel):
    version: int = Field(ge=1)
    ratios: list[CoverRatioLiteral] = Field(default=['portrait', 'landscape'], min_length=1, max_length=4)
    cover_title: str = Field(default='', max_length=120)
    media_type: Literal['video', 'wechat', 'tietu', 'moments'] | None = None
    scheme: str = Field(default='', max_length=40)
    variant: str = Field(default='', max_length=50)


class AiCoverAttachInput(BaseModel):
    ratios: list[CoverRatioLiteral] = Field(min_length=1, max_length=4)
    target_role: Literal['auto', 'cover', 'cover2', 'image'] = 'auto'


class WebMatchInput(BaseModel):
    query: str = Field(default='', max_length=120)
    auto: bool = True
    max_slots: int = Field(default=4, ge=1, le=6)


class WebAttachItem(BaseModel):
    image_url: str = Field(min_length=8, max_length=2048)
    title: str = Field(default='', max_length=120)
    source_name: str = Field(default='联网搜图', max_length=80)
    source_url: str = Field(default='', max_length=2048)
    license: str = Field(default='', max_length=160)
    creator: str = Field(default='', max_length=160)
    section: str = Field(default='', max_length=80)


class WebAttachInput(BaseModel):
    version: int = Field(ge=1)
    items: list[WebAttachItem] = Field(min_length=1, max_length=9)


class SocialCardGenerateInput(BaseModel):
    version: int = Field(ge=1)
    mode: Literal['carousel', 'wechat_pair', 'wechat_full', 'wechat_info', 'moments_card'] = 'carousel'
    style: Literal['editorial', 'grid'] = 'editorial'
    palette: str = Field(default='bone_vermilion', max_length=40)
    page_count: int = Field(default=5, ge=2, le=8)
    info_count: int = Field(default=2, ge=0, le=3)
    info_ratio: Literal['16:9', '4:3'] = '16:9'
    cover_title: str = Field(default='', max_length=120)
    short_title: str = Field(default='', max_length=40)
    use_existing_photo: bool = True


class SocialCardAttachInput(BaseModel):
    filenames: list[str] = Field(min_length=1, max_length=9)


def _image_cfg(db) -> dict:
    row = db.get(Record, 'system-settings')
    return (row.payload.get('image_generation') or {}) if row else {}


def _image_gen_ready(cfg: dict) -> bool:
    return bool(
        cfg.get('enabled')
        and (cfg.get('base_url') or '').strip()
        and (cfg.get('model') or '').strip()
        and cfg.get('api_key_encrypted')
    )


def _require_draft(db, user, draft_id: str, *, write: bool = False, version: int | None = None):
    row = db.get(Record, draft_id)
    if not live_record(row, 'drafts'):
        raise HTTPException(404, '稿件不存在')
    require_record(db, user, row, write=write)
    if version is not None and row.payload.get('version') != version:
        raise HTTPException(409, '稿件版本已更新，请刷新后重试')
    return row


def _latest_cover_job(db, draft_id: str, version: int):
    return db.scalar(
        select(Record).where(
            Record.kind == COVER_JOB_KIND,
            Record.payload['draft_id'].as_string() == draft_id,
            Record.payload['version'].as_integer() == version,
        ).order_by(Record.created_at.desc(), Record.id.desc()).limit(1)
    )


def _latest_social_card_job(db, draft_id: str, version: int):
    return db.scalar(
        select(Record).where(
            Record.kind == SOCIAL_CARD_JOB_KIND,
            Record.payload['draft_id'].as_string() == draft_id,
            Record.payload['version'].as_integer() == version,
        ).order_by(Record.created_at.desc(), Record.id.desc()).limit(1)
    )


def _social_card_job_view(row: Record | None) -> dict | None:
    if not row:
        return None
    p = row.payload or {}
    return {
        'id': row.id,
        'draft_id': p.get('draft_id'),
        'version': p.get('version'),
        'mode': p.get('mode'),
        'style': p.get('style'),
        'palette': p.get('palette'),
        'status': p.get('status'),
        'progress': int(p.get('progress') or 0),
        'stage': p.get('stage') or '',
        'error': p.get('error'),
        'cover_title': p.get('cover_title') or '',
        'short_title': p.get('short_title') or '',
        'previews': p.get('previews') or [],
        'attached_filenames': p.get('attached_filenames') or [],
        'updated_at': row.updated_at,
    }


def _find_existing_photo_row(app, db, draft_id: str, version: int) -> Record | None:
    storage = getattr(app.state, 'storage', None)
    rows = list(db.scalars(
        select(Record).where(Record.kind == 'assets').order_by(Record.created_at.desc(), Record.id.desc())
    ))
    for row in rows:
        if not live_record(row, 'assets'):
            continue
        p = row.payload or {}
        if (
            p.get('draft_id') == draft_id
            and p.get('draft_version') == version
            and p.get('type') in ('image', 'cover')
            and p.get('source_type') != 'social_card'
            and p.get('storage_mode') != 'local_path'
        ):
            candidate = app.state.data_dir / 'assets' / row.id
            exists = storage.record_file_exists(p, candidate) if storage else candidate.is_file()
            if exists:
                return row
    return None


def _run_social_card_job(
    app,
    job_id: str,
    *,
    mode: str,
    title: str,
    body: str,
    style: str,
    palette: str,
    page_count: int,
    info_count: int,
    info_ratio: str,
    cover_title: str,
    short_title: str,
    cover_photo: bytes | None,
    actor_name: str,
):
    with _media_ai_slot(app, job_id):
        return _execute_social_card_job(
            app,
            job_id,
            mode=mode,
            title=title,
            body=body,
            style=style,
            palette=palette,
            page_count=page_count,
            info_count=info_count,
            info_ratio=info_ratio,
            cover_title=cover_title,
            short_title=short_title,
            cover_photo=cover_photo,
            actor_name=actor_name,
        )


def _dispatch_legacy_social_cards_to_client(
    app,
    *,
    job_id: str,
    work: Path,
    title: str,
    body: str,
    style: str,
    palette: str,
    page_count: int,
    client_info: dict,
    set_progress,
) -> list[dict]:
    """B3: Route legacy `/social-cards` rendering to the user's online thick client (`image.render_social_cards`)."""
    import time as _time
    from .db import AgentCommand
    from .local_workshop.skills import compile_social_card_plan
    from .local_workshop.service import enqueue_agent_workshop_command

    node_id = client_info['node_id']
    node_name = str(client_info.get('node_name') or node_id)
    action_id = f'sc-client-{job_id}-{uid()[:6]}'
    plan = compile_social_card_plan(
        job_id=job_id,
        title=title,
        source_text=body,
        options={'style': style, 'palette': palette, 'card_count': max(1, min(9, int(page_count or 4)))},
    )
    set_progress(25, f'已派发本机【{node_name}】排版渲染图文卡片…')
    with app.state.Session() as db:
        cmd = enqueue_agent_workshop_command(
            app,
            db,
            node_id=node_id,
            action_id=action_id,
            tool_name='skill_plan_run',
            arguments={
                'job_id': job_id,
                'plan': plan,
                'ensure_packs': [],
                'cloud_upload': {
                    'enabled': True,
                    'job_id': job_id,
                    'upload_base': f'/internal/agents/social-cards/{job_id}/artifact',
                    'upload_by_filename': True,
                },
            },
            media_refs=[],
        )
        cmd_id = cmd.id

    t0 = _time.monotonic()
    while _time.monotonic() - t0 < 120.0:
        with app.state.Session() as db:
            cmd_row = db.get(AgentCommand, cmd_id)
            if not cmd_row:
                return []
            st = str(cmd_row.status or '')
            res = dict(cmd_row.result_json or {})
        if st == 'succeeded':
            previews: list[dict] = []
            for idx, p in enumerate(sorted(work.glob('*.png'))):
                previews.append({
                    'filename': p.name,
                    'role': 'cover' if idx == 0 else 'slide',
                    'ratio': '3:4',
                    'dimensions': [1080, 1440],
                    'label': '封面卡片' if idx == 0 else f'内容卡片 {idx}',
                    'preview_url': f'/api/assets/cards/{job_id}/preview/{p.name}',
                })
            return previews
        if st in ('failed', 'cancelled', 'expired'):
            return []
        _time.sleep(0.5)
    return []


def _execute_social_card_job(
    app,
    job_id: str,
    *,
    mode: str,
    title: str,
    body: str,
    style: str,
    palette: str,
    page_count: int,
    info_count: int,
    info_ratio: str,
    cover_title: str,
    short_title: str,
    cover_photo: bytes | None,
    actor_name: str,
):
    work: Path = app.state.data_dir / 'social-cards' / job_id
    work.mkdir(parents=True, exist_ok=True)

    def set_progress(percent: int, stage: str):
        with app.state.Session() as db:
            row = db.get(Record, job_id)
            if row and row.payload.get('status') in ('queued', 'running'):
                row.payload = {**row.payload, 'status': 'running', 'progress': percent, 'stage': stage}
                row.updated_at = now()
                db.commit()

    try:
        set_progress(10, '正在拆解文案结构与版式规划')
        previews: list[dict] = []
        rendered_on_client = False
        client_node_name = ''
        with app.state.Session() as db:
            job_row = db.get(Record, job_id)
            req_uid = (job_row.payload or {}).get('requested_by') if job_row else None
            req_user = db.get(User, req_uid) if req_uid else None
        if req_user is not None:
            from .pixel_media import _find_online_timeline_client_info
            with app.state.Session() as db:
                card_client = _find_online_timeline_client_info(db, req_user, required_op='image.render_social_cards')
            if card_client:
                previews = _dispatch_legacy_social_cards_to_client(
                    app,
                    job_id=job_id,
                    work=work,
                    title=cover_title or title,
                    body=body,
                    style=style,
                    palette=palette,
                    page_count=page_count,
                    client_info=card_client,
                    set_progress=set_progress,
                )
                if previews:
                    rendered_on_client = True
                    client_node_name = str(card_client.get('node_name') or '')
        if not previews:
            rendered = social_cards.generate_social_cards(
                mode=mode,
                title=title,
                body=body,
                style=style,
                palette_id=palette,
                page_count=page_count,
                info_count=info_count,
                info_ratio=info_ratio,
                cover_title=cover_title,
                short_title=short_title,
                cover_photo=cover_photo,
                on_progress=set_progress,
            )
            for item in rendered:
                fname = Path(item['filename']).name
                (work / fname).write_bytes(item['bytes'])
                previews.append({
                    'filename': fname,
                    'role': item['role'],
                    'ratio': item['ratio'],
                    'dimensions': list(item['dimensions']),
                    'label': item['label'],
                    'preview_url': f'/api/assets/cards/{job_id}/preview/{fname}',
                })
        with app.state.Session() as db:
            db.connection().exec_driver_sql('BEGIN IMMEDIATE')
            job = db.get(Record, job_id)
            if not job:
                return
            job.payload = {
                **job.payload,
                'status': 'ready',
                'progress': 100,
                'stage': (
                    f'本机【{client_node_name}】已排版完成 {len(previews)} 张卡片，勾选需要关联的图片即可使用'
                    if rendered_on_client
                    else f'已排版完成 {len(previews)} 张卡片，勾选需要关联的图片即可使用'
                ),
                'rendered_on': 'thick_client' if rendered_on_client else 'server',
                'render_node_name': client_node_name or None,
                'previews': previews,
                'error': None,
            }
            job.updated_at = now()
            db.add(Record(
                kind='audit',
                owner_id=job.payload.get('requested_by'),
                payload={'actor': actor_name, 'action': f'生成 {len(previews)} 张排版内容卡片', 'object_id': job.payload.get('draft_id')},
            ))
            db.commit()
    except Exception as exc:
        LOG.warning('Social card job %s failed (%s: %s)', job_id, type(exc).__name__, exc)
        with app.state.Session() as db:
            job = db.get(Record, job_id)
            if job:
                job.payload = {**job.payload, 'status': 'failed', 'stage': '排版失败', 'error': '卡片排版渲染中断，请稍后重试'}
                job.updated_at = now()
                db.commit()


def _cover_job_view(row: Record | None) -> dict | None:
    if not row:
        return None
    p = row.payload or {}
    return {
        'id': row.id,
        'draft_id': p.get('draft_id'),
        'version': p.get('version'),
        'status': p.get('status'),
        'progress': int(p.get('progress') or 0),
        'stage': p.get('stage') or '',
        'error': p.get('error'),
        'ratios': p.get('ratios') or [],
        'cover_title': p.get('cover_title') or '',
        'previews': p.get('previews') or [],
        'attached_ratios': p.get('attached_ratios') or [],
        'updated_at': row.updated_at,
    }


def _resolve_cover_media_type(draft_payload: dict, requested: str | None) -> str:
    if requested in ('video', 'wechat', 'tietu', 'moments'):
        return requested
    skill = str((draft_payload or {}).get('skill') or '')
    if skill == 'gzh-writer':
        return 'wechat'
    if skill == 'tietu-writer':
        return 'tietu'
    if skill == 'moments-writer':
        return 'moments'
    return 'video'


def _resolve_generic_draft_title(db, draft: Record) -> str:
    """Resolve the current/root generic draft title to anchor cover generation."""
    cur = draft
    visited = set()
    generic_title = ''
    for _ in range(6):
        if not cur or cur.id in visited:
            break
        visited.add(cur.id)
        p = cur.payload or {}
        t = str(p.get('title') or '').strip()
        if not p.get('publish_derivative') and t:
            generic_title = t
        parent_id = p.get('parent_draft_id') or p.get('root_draft_id')
        if not parent_id:
            if t and not generic_title:
                generic_title = t
            break
        cur = db.get(Record, parent_id)
    return generic_title or str((draft.payload or {}).get('title') or '').strip()


def _latest_video_scheme_for_draft(db, draft_id: str, version: int) -> tuple[str, str]:
    row = db.scalar(
        select(Record)
        .where(
            Record.kind == 'pixel_media_jobs',
            Record.payload['draft_id'].as_string() == draft_id,
            Record.payload['version'].as_integer() == version,
        )
        .order_by(Record.created_at.desc(), Record.id.desc())
        .limit(1)
    )
    if row and live_record(row, 'pixel_media_jobs'):
        p = row.payload or {}
        return str(p.get('scheme') or ''), str(p.get('variant') or '')
    return '', ''


def _run_cover_job(
    app,
    job_id: str,
    cfg: dict,
    title: str,
    body: str,
    ratios: list[str],
    actor_name: str,
    media_type: str = 'video',
    reference_title: str = '',
    scheme: str = '',
    variant: str = '',
    publish_copy: str = '',
):
    with _media_ai_slot(app, job_id):
        return _execute_cover_job(
            app,
            job_id,
            cfg,
            title,
            body,
            ratios,
            actor_name,
            media_type,
            reference_title,
            scheme,
            variant,
            publish_copy,
        )


def _execute_cover_job(
    app,
    job_id: str,
    cfg: dict,
    title: str,
    body: str,
    ratios: list[str],
    actor_name: str,
    media_type: str = 'video',
    reference_title: str = '',
    scheme: str = '',
    variant: str = '',
    publish_copy: str = '',
):
    work: Path = app.state.data_dir / 'ai-covers' / job_id
    work.mkdir(parents=True, exist_ok=True)
    credits_svc = getattr(app.state, 'credits', None)
    credits_op_id = None
    with app.state.Session() as db:
        jrow = db.get(Record, job_id)
        if jrow:
            credits_op_id = (jrow.payload or {}).get('credits_op_id')
    op_state = credits_svc.recorder.bind_op_id(credits_op_id) if (credits_svc is not None and credits_op_id) else None
    op_cm = credits_svc.recorder.use_op(op_state) if (credits_svc is not None and op_state is not None) else None
    if op_cm is not None:
        op_cm.__enter__()

    def set_progress(percent: int, stage: str):
        with app.state.Session() as db:
            row = db.get(Record, job_id)
            if row and row.payload.get('status') in ('queued', 'running'):
                row.payload = {**row.payload, 'status': 'running', 'progress': percent, 'stage': stage}
                row.updated_at = now()
                db.commit()

    try:
        set_progress(12, '正在整理文案核心卖点与封面提示词')
        transport = getattr(app.state, 'ai_cover_transport', None)
        previews: list[dict] = []
        total = max(1, len(ratios))
        for idx, ratio in enumerate(ratios):
            meta = COVER_META[ratio]
            pct_start = 18 + idx * (74 // total)
            set_progress(pct_start, f'正在生成 {meta["label"]}（{idx + 1}/{total}）')
            video_covers.generate(
                work,
                cfg,
                app.state.secrets,
                title,
                body,
                [ratio],
                media_type=media_type,
                reference_title=reference_title,
                scheme=scheme,
                variant=variant,
                publish_copy=publish_copy,
                transport=transport,
            )
            previews.append({
                'ratio': ratio,
                'ratio_text': meta['ratio'],
                'label': meta['label'],
                'dimensions': meta['dimensions'],
                'preview_url': f'/api/assets/ai-covers/{job_id}/preview/{ratio}',
            })
            pct_done = 18 + (idx + 1) * (74 // total)
            set_progress(min(94, pct_done), f'已完成 {meta["label"]}（{idx + 1}/{total}）')

        with app.state.Session() as db:
            db.connection().exec_driver_sql('BEGIN IMMEDIATE')
            job = db.get(Record, job_id)
            if not job:
                return
            job.payload = {
                **job.payload,
                'status': 'ready',
                'progress': 100,
                'stage': f'已生成 {len(previews)} 张封面，请勾选需要关联的封面',
                'previews': previews,
                'error': None,
            }
            job.updated_at = now()
            db.add(Record(
                kind='audit',
                owner_id=job.payload.get('requested_by'),
                payload={'actor': actor_name, 'action': '按文案生成备选封面', 'object_id': job.payload.get('draft_id')},
            ))
            db.commit()
        if op_cm is not None:
            op_cm.__exit__(None, None, None)
            op_cm = None
        if credits_svc is not None and credits_op_id:
            credits_svc.settle_by_op_id(credits_op_id, success=True, actual_units=len(previews))
    except IntegrationError as exc:
        if op_cm is not None:
            op_cm.__exit__(None, None, None)
            op_cm = None
        with app.state.Session() as db:
            job = db.get(Record, job_id)
            if job:
                job.payload = {**job.payload, 'status': 'failed', 'stage': '生成失败', 'error': str(exc)}
                job.updated_at = now()
                db.commit()
        if credits_svc is not None and credits_op_id:
            credits_svc.settle_by_op_id(credits_op_id, success=False, error_message=str(exc))
    except Exception as exc:
        if op_cm is not None:
            op_cm.__exit__(None, None, None)
            op_cm = None
        LOG.warning('AI cover job %s failed (%s)', job_id, type(exc).__name__)
        with app.state.Session() as db:
            job = db.get(Record, job_id)
            if job:
                job.payload = {**job.payload, 'status': 'failed', 'stage': '生成失败', 'error': '封面生成中断，请稍后重试'}
                job.updated_at = now()
                db.commit()
        if credits_svc is not None and credits_op_id:
            credits_svc.settle_by_op_id(credits_op_id, success=False, error_message='封面生成中断，请稍后重试')


def _latest_wechat_job(db, draft_id: str, version: int):
    return db.scalar(
        select(Record).where(
            Record.kind == WECHAT_JOB_KIND,
            Record.payload['draft_id'].as_string() == draft_id,
            Record.payload['version'].as_integer() == version,
        ).order_by(Record.created_at.desc(), Record.id.desc()).limit(1)
    )


def _job_view(row: Record | None) -> dict | None:
    if not row:
        return None
    p = row.payload or {}
    return {
        'id': row.id,
        'draft_id': p.get('draft_id'),
        'version': p.get('version'),
        'status': p.get('status'),
        'progress': int(p.get('progress') or 0),
        'stage': p.get('stage') or '',
        'error': p.get('error'),
        'assets': p.get('assets') or [],
        'updated_at': row.updated_at,
    }


def _next_image_sort_order(db, draft_id: str, draft_version: int) -> int:
    existing = [
        int(a.payload.get('sort_order') or 0)
        for a in db.scalars(select(Record).where(Record.kind == 'assets'))
        if live_record(a, 'assets')
        and a.payload.get('draft_id') == draft_id
        and a.payload.get('draft_version') == draft_version
        and a.payload.get('type') == 'image'
    ]
    return (max(existing) + 1) if existing else 0


def _run_wechat_job(app, job_id: str, cfg: dict, title: str, body: str, opts: dict, actor_name: str):
    with _media_ai_slot(app, job_id):
        return _execute_wechat_job(app, job_id, cfg, title, body, opts, actor_name)


def _execute_wechat_job(app, job_id: str, cfg: dict, title: str, body: str, opts: dict, actor_name: str):
    folder: Path = app.state.data_dir / 'assets'
    folder.mkdir(parents=True, exist_ok=True)
    credits_svc = getattr(app.state, 'credits', None)
    credits_op_id = None
    with app.state.Session() as db:
        jrow = db.get(Record, job_id)
        if jrow:
            credits_op_id = (jrow.payload or {}).get('credits_op_id')
    op_state = credits_svc.recorder.bind_op_id(credits_op_id) if (credits_svc is not None and credits_op_id) else None
    op_cm = credits_svc.recorder.use_op(op_state) if (credits_svc is not None and op_state is not None) else None
    if op_cm is not None:
        op_cm.__enter__()

    def set_progress(percent: int, stage: str):
        with app.state.Session() as db:
            row = db.get(Record, job_id)
            if row and row.payload.get('status') in ('queued', 'running'):
                row.payload = {**row.payload, 'status': 'running', 'progress': percent, 'stage': stage}
                row.updated_at = now()
                db.commit()

    try:
        set_progress(8, '正在整理公众号文章结构与画面提示词')
        transport = getattr(app.state, 'wechat_image_transport', None)
        generated = video_covers.generate_wechat_images(
            cfg,
            app.state.secrets,
            title=title,
            body=body,
            include_cover=opts['include_cover'],
            body_count=opts['body_count'],
            body_ratio=opts['body_ratio'],
            on_progress=set_progress,
            transport=transport,
        )
        storage = getattr(app.state, 'storage', None)
        prepared_items: list[tuple[str, dict, Path, dict]] = []
        created_views: list[dict] = []
        try:
            for item in generated:
                asset_id = uid()
                raw = item['bytes']
                target = folder / asset_id
                oss_meta: dict = {}
                if storage is not None:
                    oss_meta = storage.save_bytes(
                        f'assets/{asset_id}',
                        raw,
                        local_path=target,
                        content_type='image/png',
                    )
                else:
                    target.write_bytes(raw)
                prepared_items.append((asset_id, item, target, oss_meta))

            with app.state.Session() as db:
                db.connection().exec_driver_sql('BEGIN IMMEDIATE')
                job = db.get(Record, job_id)
                if not job:
                    for _, _, target, oss_meta in prepared_items:
                        if storage is not None:
                            storage.delete_file(oss_meta, target)
                        else:
                            target.unlink(missing_ok=True)
                    return
                draft_id = job.payload['draft_id']
                version = job.payload['version']
                draft = db.get(Record, draft_id)
                if not live_record(draft, 'drafts') or draft.payload.get('version') != version:
                    job.payload = {**job.payload, 'status': 'failed', 'error': '稿件版本已变更，请重新生成'}
                    job.updated_at = now()
                    db.commit()
                    for _, _, target, oss_meta in prepared_items:
                        if storage is not None:
                            storage.delete_file(oss_meta, target)
                        else:
                            target.unlink(missing_ok=True)
                    if op_cm is not None:
                        op_cm.__exit__(None, None, None)
                        op_cm = None
                    if credits_svc is not None and credits_op_id:
                        credits_svc.settle_by_op_id(credits_op_id, success=False, error_message='稿件版本已变更')
                    return
                sort_order = _next_image_sort_order(db, draft_id, version)
                for asset_id, item, _, oss_meta in prepared_items:
                    raw = item['bytes']
                    is_cover = item['role'] == 'cover'
                    payload = {
                        'draft_id': draft_id,
                        'draft_version': version,
                        'type': 'cover' if is_cover else 'image',
                        'filename': item['filename'],
                        'mime': 'image/png',
                        'bytes': len(raw),
                        'hash': hashlib.sha256(raw).hexdigest(),
                        'storage_mode': 'server_managed',
                        'source_type': 'wechat_ai',
                        'ratio': item['ratio'],
                        'dimensions': item['dimensions'],
                        'label': item['label'],
                        **oss_meta,
                    }
                    if not is_cover:
                        payload['sort_order'] = sort_order
                        sort_order += 1
                    asset = Record(
                        id=asset_id,
                        kind='assets',
                        ip_id=draft.ip_id,
                        owner_id=draft.owner_id,
                        payload=payload,
                    )
                    db.add(asset)
                    created_views.append({
                        'id': asset_id,
                        'type': payload['type'],
                        'filename': payload['filename'],
                        'ratio': payload['ratio'],
                        'dimensions': payload['dimensions'],
                        'label': payload['label'],
                        'preview_url': f'/api/assets/{asset_id}/preview',
                    })
                job.payload = {
                    **job.payload,
                    'status': 'completed',
                    'progress': 100,
                    'stage': f'已生成并关联 {len(created_views)} 张公众号图片',
                    'assets': created_views,
                    'error': None,
                }
                job.updated_at = now()
                db.add(Record(
                    kind='audit',
                    owner_id=job.payload.get('requested_by'),
                    payload={'actor': actor_name, 'action': 'AI生成公众号封面与配图', 'object_id': draft_id},
                ))
                db.commit()
        except Exception:
            for _, _, p_local, meta in prepared_items:
                if storage is not None:
                    storage.delete_file(meta, p_local)
                else:
                    p_local.unlink(missing_ok=True)
            raise
        if op_cm is not None:
            op_cm.__exit__(None, None, None)
            op_cm = None
        if credits_svc is not None and credits_op_id:
            credits_svc.settle_by_op_id(credits_op_id, success=True, actual_units=len(created_views))
    except IntegrationError as exc:
        if op_cm is not None:
            op_cm.__exit__(None, None, None)
            op_cm = None
        with app.state.Session() as db:
            job = db.get(Record, job_id)
            if job:
                job.payload = {**job.payload, 'status': 'failed', 'stage': '生成失败', 'error': str(exc)}
                job.updated_at = now()
                db.commit()
        if credits_svc is not None and credits_op_id:
            credits_svc.settle_by_op_id(credits_op_id, success=False, error_message=str(exc))
    except Exception as exc:
        if op_cm is not None:
            op_cm.__exit__(None, None, None)
            op_cm = None
        LOG.warning('WeChat AI image job %s failed (%s)', job_id, type(exc).__name__)
        with app.state.Session() as db:
            job = db.get(Record, job_id)
            if job:
                job.payload = {**job.payload, 'status': 'failed', 'stage': '生成失败', 'error': '公众号配图生成中断，请稍后重试'}
                job.updated_at = now()
                db.commit()
        if credits_svc is not None and credits_op_id:
            credits_svc.settle_by_op_id(credits_op_id, success=False, error_message='公众号配图生成中断，请稍后重试')


def register(app, get_db, current, audit):
    credits_svc = getattr(app.state, 'credits', None)
    stale_media_ops = []
    try:
        with app.state.Session() as db:
            for stale in db.scalars(select(Record).where(Record.kind.in_((WECHAT_JOB_KIND, COVER_JOB_KIND)))):
                st = (stale.payload or {}).get('status')
                if st in ('queued', 'running'):
                    stale.payload = {**stale.payload, 'status': 'failed', 'stage': '服务重启中断', 'error': '服务重启导致生图任务中断，预扣积分已释放'}
                    stale.updated_at = now()
                    if (stale.payload or {}).get('credits_op_id'):
                        stale_media_ops.append(stale.payload.get('credits_op_id'))
            if stale_media_ops:
                db.commit()
        for sop_id in stale_media_ops:
            if credits_svc is not None:
                credits_svc.settle_by_op_id(sop_id, success=False, error_message='服务重启导致生图任务中断')
    except Exception:
        pass

    @app.get('/api/assets/media-ai/config')
    def media_ai_config(user=Depends(current), db=Depends(get_db)):
        cfg = _image_cfg(db)
        return {
            'image_generation_enabled': _image_gen_ready(cfg),
            'wechat_cover_spec': {
                'ratio': video_covers.WECHAT_COVER_SPEC['ratio'],
                'dimensions': list(video_covers.WECHAT_COVER_SPEC['dimensions']),
                'label': video_covers.WECHAT_COVER_SPEC['label'],
                'note': video_covers.WECHAT_COVER_SPEC['note'],
            },
            'wechat_body_specs': {
                k: {'ratio': k, 'dimensions': list(v['dimensions']), 'label': v['label']}
                for k, v in video_covers.WECHAT_BODY_SPECS.items()
            },
        }

    @app.get('/api/assets/{asset_id}/preview')
    def preview_asset(asset_id: str, user=Depends(current), db=Depends(get_db)):
        row = db.get(Record, asset_id)
        if not live_record(row, 'assets') or not can_record(db, user, row):
            raise HTTPException(404, '媒体不存在')
        payload = row.payload or {}
        if payload.get('storage_mode') == 'local_path':
            raise HTTPException(409, '本机路径素材不在服务端存储')
        path = app.state.data_dir / 'assets' / asset_id
        media_type = str(payload.get('mime') or '').strip()
        if not media_type:
            guessed, _ = mimetypes.guess_type(str(payload.get('filename') or ''))
            if guessed:
                media_type = guessed
            elif path.is_file():
                try:
                    head = path.read_bytes()[:12]
                    if head.startswith(b'\x89PNG\r\n\x1a\n'):
                        media_type = 'image/png'
                    elif head.startswith(b'\xff\xd8\xff'):
                        media_type = 'image/jpeg'
                    elif head.startswith(b'RIFF') and head[8:12] == b'WEBP':
                        media_type = 'image/webp'
                except OSError:
                    pass
        storage = getattr(app.state, 'storage', None)
        if storage is not None:
            return storage.serve_record_file(
                payload,
                path,
                media_type=media_type or 'application/octet-stream',
                inline=True,
                db=db,
                not_found_detail='媒体文件不存在',
            )
        if not path.is_file():
            raise HTTPException(404, '媒体文件不存在')
        return FileResponse(path, media_type=media_type or 'application/octet-stream')

    @app.get('/api/assets/wechat-images/{draft_id}/status')
    def wechat_status(draft_id: str, version: int, user=Depends(current), db=Depends(get_db)):
        _require_draft(db, user, draft_id, version=version)
        job = _latest_wechat_job(db, draft_id, version)
        return {'job': _job_view(job)}

    @app.post('/api/assets/wechat-images/{draft_id}/generate', status_code=202)
    def generate_wechat(draft_id: str, data: WechatGenerateInput, user=Depends(current), db=Depends(get_db)):
        draft = _require_draft(db, user, draft_id, write=True, version=data.version)
        if draft.payload.get('skill') != 'gzh-writer':
            raise HTTPException(422, '仅公众号稿件支持按公众号比例生成配图')
        if not data.include_cover and data.body_count <= 0:
            raise HTTPException(422, '请至少选择生成公众号封面或 1 张正文配图')
        cfg = _image_cfg(db)
        if not _image_gen_ready(cfg):
            raise HTTPException(409, '请管理员先在「系统设置 → AI模型 → 封面生图」启用并配置生图服务')
        existing = _latest_wechat_job(db, draft_id, data.version)
        if existing and existing.payload.get('status') in ('queued', 'running'):
            return {'job': _job_view(existing)}
        job_id = uid()
        wx_payload = {
            'draft_id': draft_id,
            'version': data.version,
            'requested_by': user.id,
            'status': 'queued',
            'progress': 5,
            'stage': '已提交公众号配图任务，准备开始生成',
            'include_cover': data.include_cover,
            'body_count': data.body_count,
            'body_ratio': data.body_ratio,
            'assets': [],
            'error': None,
        }
        credits_svc = getattr(app.state, 'credits', None)
        if credits_svc is not None:
            expected_units = (1 if data.include_cover else 0) + max(0, int(data.body_count or 0))
            hold = credits_svc.reserve_credits(
                user_id=user.id,
                user_role=user.role,
                team_id=user.team_id,
                action_key='biz_ai_image_generate',
                ref_kind='wechat_images',
                ref_id=draft_id,
                units=max(1, expected_units),
            )
            wx_payload['credits_op_id'] = hold.op_id
        job = Record(
            id=job_id,
            kind=WECHAT_JOB_KIND,
            ip_id=draft.ip_id,
            owner_id=draft.owner_id,
            payload=wx_payload,
        )
        db.add(job)
        db.commit()
        opts = {
            'include_cover': data.include_cover,
            'body_count': data.body_count,
            'body_ratio': data.body_ratio,
        }
        title = str(draft.payload.get('title') or '公众号文章')
        body = str(draft.payload.get('body') or '')
        actor_name = user.name or user.username
        if getattr(app.state, 'wechat_image_sync', False):
            _run_wechat_job(app, job_id, dict(cfg), title, body, opts, actor_name)
            with app.state.Session() as fresh:
                return {'job': _job_view(fresh.get(Record, job_id))}
        threading.Thread(
            target=_run_wechat_job,
            args=(app, job_id, dict(cfg), title, body, opts, actor_name),
            name=f'wechat-img-{job_id[:8]}',
            daemon=True,
        ).start()
        return {'job': _job_view(job)}

    @app.get('/api/assets/ai-covers/{draft_id}/status')
    def ai_cover_status(draft_id: str, version: int, user=Depends(current), db=Depends(get_db)):
        _require_draft(db, user, draft_id, version=version)
        job = _latest_cover_job(db, draft_id, version)
        return {'job': _cover_job_view(job)}

    @app.post('/api/assets/ai-covers/{draft_id}/generate', status_code=202)
    def generate_ai_covers(draft_id: str, data: AiCoverGenerateInput, user=Depends(current), db=Depends(get_db)):
        draft = _require_draft(db, user, draft_id, write=True, version=data.version)
        ratios = list(dict.fromkeys(r for r in data.ratios if r in COVER_META))
        if not ratios:
            raise HTTPException(422, '请至少选择一种封面比例')
        media_type = _resolve_cover_media_type(draft.payload or {}, data.media_type)
        cfg = _image_cfg(db)
        if not _image_gen_ready(cfg):
            raise HTTPException(409, '请管理员先在「系统设置 → AI模型 → 封面生图」启用并配置生图服务')
        existing = _latest_cover_job(db, draft_id, data.version)
        if existing and existing.payload.get('status') in ('queued', 'running'):
            return {'job': _cover_job_view(existing)}
        generic_title = _resolve_generic_draft_title(db, draft)
        cover_title = (
            data.cover_title.strip()
            or str(draft.payload.get('title') or '').strip()
            or generic_title
            or str(draft.payload.get('cover') or '').strip()
            or '精彩内容'
        )
        if media_type == 'video':
            req_scheme = (data.scheme or '').strip().lower()
            req_variant = (data.variant or '').strip().lower()
            if req_scheme or req_variant:
                video_scheme, video_variant = req_scheme, req_variant
            else:
                video_scheme, video_variant = _latest_video_scheme_for_draft(db, draft_id, data.version)
        else:
            video_scheme, video_variant = '', ''
        body = str(draft.payload.get('body') or '')
        if not body.strip():
            raise HTTPException(422, '当前稿件正文为空，无法根据文案生成封面')
        job_id = uid()
        cov_payload = {
            'draft_id': draft_id,
            'version': data.version,
            'requested_by': user.id,
            'status': 'queued',
            'progress': 5,
            'stage': '已提交封面生成任务，准备开始生成',
            'ratios': ratios,
            'cover_title': cover_title,
            'reference_title': generic_title,
            'scheme': video_scheme,
            'variant': video_variant,
            'previews': [],
            'attached_ratios': [],
            'error': None,
        }
        credits_svc = getattr(app.state, 'credits', None)
        if credits_svc is not None:
            hold = credits_svc.reserve_credits(
                user_id=user.id,
                user_role=user.role,
                team_id=user.team_id,
                action_key='biz_ai_image_generate',
                ref_kind='ai_cover',
                ref_id=draft_id,
                units=max(1, len(ratios)),
            )
            cov_payload['credits_op_id'] = hold.op_id
        job = Record(
            id=job_id,
            kind=COVER_JOB_KIND,
            ip_id=draft.ip_id,
            owner_id=draft.owner_id,
            payload={**cov_payload, 'media_type': media_type},
        )
        db.add(job)
        default_cov_title = str(draft.payload.get('title') or '').strip() or generic_title or str(draft.payload.get('cover') or '').strip()
        if (data.cover_title.strip() and data.cover_title.strip() != default_cov_title) or existing is not None:
            from .customer_corrections import record_customer_correction
            cov_changes = []
            if data.cover_title.strip() and data.cover_title.strip() != default_cov_title:
                cov_changes.append({'field': '封面主标题', 'before': default_cov_title, 'after': cover_title})
            if existing is not None and not cov_changes:
                cov_changes.append({
                    'field': '重新生成封面比例',
                    'before': '、'.join((existing.payload or {}).get('ratios') or []),
                    'after': '、'.join(ratios),
                    'force': True,
                })
            record_customer_correction(
                db,
                user,
                module='ai_cover',
                skill_id='ai_cover',
                skill_name='AI 封面生成 Skill',
                target_id=draft_id,
                target_title=str(draft.payload.get('title') or '未命名稿件'),
                target_page='assets',
                action_label='调整封面标题并重新生成' if existing else '自定义 AI 封面标题',
                summary=f'调整 AI 封面参数（标题：「{cover_title[:36]}」，比例：{"/".join(ratios)}）',
                changes=cov_changes,
                ip_id=draft.ip_id,
            )
        db.commit()
        actor_name = user.name or user.username
        publish_copy = str(draft.payload.get('publish_copy') or '')
        if getattr(app.state, 'ai_cover_sync', False):
            _run_cover_job(
                app, job_id, dict(cfg), cover_title, body, ratios, actor_name,
                media_type, generic_title, video_scheme, video_variant, publish_copy,
            )
            with app.state.Session() as fresh:
                return {'job': _cover_job_view(fresh.get(Record, job_id))}
        threading.Thread(
            target=_run_cover_job,
            args=(
                app, job_id, dict(cfg), cover_title, body, ratios, actor_name,
                media_type, generic_title, video_scheme, video_variant, publish_copy,
            ),
            name=f'ai-cover-{job_id[:8]}',
            daemon=True,
        ).start()
        return {'job': _cover_job_view(job)}

    @app.get('/api/assets/ai-covers/{job_id}/preview/{ratio}')
    def preview_ai_cover(job_id: str, ratio: CoverRatioLiteral, user=Depends(current), db=Depends(get_db)):
        job = db.get(Record, job_id)
        if not live_record(job, COVER_JOB_KIND):
            raise HTTPException(404, '封面任务不存在')
        _require_draft(db, user, job.payload['draft_id'])
        path = app.state.data_dir / 'ai-covers' / job_id / f'cover-{ratio}.png'
        if not path.is_file():
            raise HTTPException(404, '封面预览文件不存在')
        return FileResponse(path, media_type='image/png')

    @app.post('/api/assets/ai-covers/{job_id}/attach')
    def attach_ai_covers(job_id: str, data: AiCoverAttachInput, user=Depends(current), db=Depends(get_db)):
        job = db.get(Record, job_id)
        if not live_record(job, COVER_JOB_KIND):
            raise HTTPException(404, '封面任务不存在')
        p = job.payload or {}
        if p.get('status') not in ('ready', 'attached'):
            raise HTTPException(409, '请等待封面生成完成后再关联')
        draft = _require_draft(db, user, p['draft_id'], write=True, version=p['version'])
        chosen = list(dict.fromkeys(r for r in data.ratios if r in COVER_META))
        if not chosen:
            raise HTTPException(422, '请至少勾选一张封面')
        media_type = _resolve_cover_media_type(draft.payload or {}, p.get('media_type'))
        # For WeChat multi-selection, ensure 2.35:1 headline banner takes primary `cover` first
        if media_type == 'wechat' and len(chosen) > 1 and 'wechat_banner' in chosen:
            chosen = ['wechat_banner', *[r for r in chosen if r != 'wechat_banner']]
        work = app.state.data_dir / 'ai-covers' / job_id
        assets_dir = app.state.data_dir / 'assets'
        assets_dir.mkdir(parents=True, exist_ok=True)
        storage = getattr(app.state, 'storage', None)
        written: list[tuple[Path, dict]] = []
        created: list[dict] = []
        try:
            sort_order = _next_image_sort_order(db, draft.id, p['version'])
            for idx, ratio in enumerate(chosen):
                src = work / f'cover-{ratio}.png'
                if not src.is_file():
                    raise HTTPException(409, f'未找到已生成的 {COVER_META[ratio]["label"]}')
                raw = src.read_bytes()
                if len(chosen) == 1:
                    if data.target_role == 'cover2':
                        asset_type = 'cover2'
                    elif data.target_role == 'image':
                        asset_type = 'image'
                    else:
                        asset_type = 'cover'
                elif data.target_role == 'image':
                    asset_type = 'image'
                elif media_type in ('tietu', 'moments'):
                    asset_type = 'cover' if idx == 0 else 'image'
                else:
                    # video or wechat: 1st -> cover, 2nd -> cover2, extras -> image
                    asset_type = 'cover' if idx == 0 else ('cover2' if idx == 1 else 'image')
                meta = COVER_META[ratio]
                filename = f'AI封面-{meta["file_tag"]}.png'
                asset_id = uid()
                target = assets_dir / asset_id
                oss_meta: dict = {}
                if storage is not None:
                    oss_meta = storage.save_bytes(f'assets/{asset_id}', raw, local_path=target, content_type='image/png', db=db)
                else:
                    target.write_bytes(raw)
                written.append((target, oss_meta))
                payload = {
                    'draft_id': draft.id,
                    'draft_version': p['version'],
                    'type': asset_type,
                    'filename': filename,
                    'mime': 'image/png',
                    'bytes': len(raw),
                    'hash': hashlib.sha256(raw).hexdigest(),
                    'storage_mode': 'server_managed',
                    'source_type': 'cover_ai',
                    'ratio': meta['ratio'],
                    'dimensions': meta['dimensions'],
                    'label': meta['label'],
                    **oss_meta,
                }
                if asset_type == 'image':
                    payload['sort_order'] = sort_order
                    sort_order += 1
                db.add(Record(
                    id=asset_id,
                    kind='assets',
                    ip_id=draft.ip_id,
                    owner_id=draft.owner_id,
                    payload=payload,
                ))
                created.append({
                    'id': asset_id,
                    'type': asset_type,
                    'ratio': meta['ratio'],
                    'filename': filename,
                    'dimensions': meta['dimensions'],
                    'preview_url': f'/api/assets/{asset_id}/preview',
                })
            attached_ratios = list(dict.fromkeys([*(p.get('attached_ratios') or []), *chosen]))
            job.payload = {**p, 'status': 'attached', 'attached_ratios': attached_ratios}
            job.updated_at = now()
            audit(db, user, f'按文案生成并关联 {len(created)} 张封面', draft.id)
            db.commit()
        except Exception:
            for path, meta in written:
                if storage is not None:
                    storage.delete_file(meta, path)
                else:
                    path.unlink(missing_ok=True)
            raise
        return {'assets': created, 'job': _cover_job_view(job)}

    @app.get('/api/assets/web-images/{draft_id}/suggestions')
    def web_image_suggestions(draft_id: str, user=Depends(current), db=Depends(get_db)):
        draft = _require_draft(db, user, draft_id)
        saved = draft.payload.get('web_image_suggestions')
        if isinstance(saved, dict) and (saved.get('queries') or saved.get('candidates')):
            return saved
        queries = web_images.extract_queries(
            str(draft.payload.get('title') or ''),
            str(draft.payload.get('body') or ''),
            str(draft.payload.get('extras') or ''),
        )
        return {'queries': queries, 'candidates': []}

    @app.post('/api/assets/web-images/{draft_id}/match')
    def match_web_images(draft_id: str, data: WebMatchInput, user=Depends(current), db=Depends(get_db)):
        draft = _require_draft(db, user, draft_id)
        title = str(draft.payload.get('title') or '')
        body = str(draft.payload.get('body') or '')
        extras = str(draft.payload.get('extras') or '')
        can_write = can_record(db, user, draft, write=True)
        # Release SQLite BEGIN IMMEDIATE write lock before external web image search HTTP calls.
        db.rollback()
        transport = getattr(app.state, 'web_image_transport', None)
        query = data.query.strip()
        if query:
            _, en_hint = web_images._english_hint(query)
            candidates = web_images.search_web_images(query, query_en=en_hint, limit=12, transport=transport)
            result = {
                'queries': [{'section': '自定义搜索', 'after_paragraph': 0, 'query': query, 'query_en': en_hint}],
                'candidates': [
                    {**c, 'section': '自定义搜索', 'after_paragraph': 0, 'matched_query': query}
                    for c in candidates
                ],
            }
        else:
            result = web_images.auto_match_for_draft(
                title, body, extras, max_slots=data.max_slots, transport=transport,
            )
            if can_write:
                db.connection().exec_driver_sql('BEGIN IMMEDIATE')
                fresh = db.get(Record, draft_id)
                if fresh and live_record(fresh, 'drafts') and can_record(db, user, fresh, write=True):
                    fresh.payload = {**fresh.payload, 'web_image_suggestions': result}
                    fresh.updated_at = now()
                    db.commit()
                else:
                    db.rollback()
        return result

    @app.post('/api/assets/web-images/{draft_id}/attach')
    def attach_web_images(draft_id: str, data: WebAttachInput, user=Depends(current), db=Depends(get_db)):
        _require_draft(db, user, draft_id, write=True, version=data.version)
        existing_count = sum(
            1 for a in db.scalars(select(Record).where(Record.kind == 'assets'))
            if live_record(a, 'assets')
            and a.payload.get('draft_id') == draft_id
            and a.payload.get('draft_version') == data.version
            and a.payload.get('type') == 'image'
        )
        if existing_count + len(data.items) > 35:
            raise HTTPException(422, f'当前稿件已有 {existing_count} 张配图，最多关联 35 张')
        # Release SQLite BEGIN IMMEDIATE write lock before downloading remote images over HTTP.
        db.rollback()

        transport = getattr(app.state, 'web_image_transport', None)
        downloaded: list[tuple[WebAttachItem, bytes, str, tuple[int, int]]] = []
        for item in data.items:
            raw, mime, dims = web_images.download_web_image(item.image_url, transport=transport)
            downloaded.append((item, raw, mime, dims))

        folder = app.state.data_dir / 'assets'
        folder.mkdir(parents=True, exist_ok=True)
        storage = getattr(app.state, 'storage', None)
        prepared_downloads: list[tuple[WebAttachItem, bytes, str, tuple[int, int], str, Path, dict]] = []
        created: list[dict] = []
        try:
            for item, raw, mime, dims in downloaded:
                asset_id = uid()
                target = folder / asset_id
                oss_meta: dict = {}
                if storage is not None:
                    oss_meta = storage.save_bytes(f'assets/{asset_id}', raw, local_path=target, content_type=mime)
                else:
                    target.write_bytes(raw)
                prepared_downloads.append((item, raw, mime, dims, asset_id, target, oss_meta))

            db.connection().exec_driver_sql('BEGIN IMMEDIATE')
            draft = _require_draft(db, user, draft_id, write=True, version=data.version)
            existing_count = sum(
                1 for a in db.scalars(select(Record).where(Record.kind == 'assets'))
                if live_record(a, 'assets')
                and a.payload.get('draft_id') == draft_id
                and a.payload.get('draft_version') == data.version
                and a.payload.get('type') == 'image'
            )
            if existing_count + len(prepared_downloads) > 35:
                raise HTTPException(422, f'当前稿件已有 {existing_count} 张配图，最多关联 35 张')
            sort_order = _next_image_sort_order(db, draft_id, data.version)
            for idx, (item, raw, mime, dims, asset_id, _, oss_meta) in enumerate(prepared_downloads, start=1):
                ext = {'image/jpeg': '.jpg', 'image/png': '.png', 'image/webp': '.webp'}[mime]
                safe_title = ''.join(ch for ch in (item.title or f'配图{idx}') if ch not in '/\\:*?"<>|\n\r')[:40].strip() or f'联网配图-{idx}'
                filename = safe_title if safe_title.lower().endswith(ext) else f'{safe_title}{ext}'
                payload = {
                    'draft_id': draft_id,
                    'draft_version': data.version,
                    'type': 'image',
                    'sort_order': sort_order,
                    'filename': filename,
                    'mime': mime,
                    'bytes': len(raw),
                    'hash': hashlib.sha256(raw).hexdigest(),
                    'storage_mode': 'server_managed',
                    'source_type': 'web_search',
                    'source_name': item.source_name,
                    'source_url': item.source_url,
                    'license': item.license,
                    'creator': item.creator,
                    'section': item.section,
                    'dimensions': list(dims),
                    **oss_meta,
                }
                sort_order += 1
                db.add(Record(
                    id=asset_id,
                    kind='assets',
                    ip_id=draft.ip_id,
                    owner_id=draft.owner_id,
                    payload=payload,
                ))
                created.append({
                    'id': asset_id,
                    'filename': filename,
                    'dimensions': list(dims),
                    'preview_url': f'/api/assets/{asset_id}/preview',
                })
            target_label = '朋友圈配图' if draft.payload.get('skill') == 'moments-writer' else '图文贴配图'
            audit(db, user, f'联网匹配并关联 {len(created)} 张{target_label}', draft_id)
            db.commit()
        except Exception:
            for _, _, _, _, _, p_local, meta in prepared_downloads:
                if storage is not None:
                    storage.delete_file(meta, p_local)
                else:
                    p_local.unlink(missing_ok=True)
            raise
        return {'assets': created}

    @app.get('/api/assets/cards/presets')
    def social_card_presets(user=Depends(current)):
        return social_cards.preset_catalog()

    @app.get('/api/assets/cards/{draft_id}/status')
    def social_card_status(draft_id: str, version: int, user=Depends(current), db=Depends(get_db)):
        from .local_workshop.media_tree import summarize_draft_tree
        draft = _require_draft(db, user, draft_id, version=version)
        job = _latest_social_card_job(db, draft_id, version)
        base_title = str(draft.payload.get('title') or draft.payload.get('cover') or '').strip()
        return {
            'job': _social_card_job_view(job),
            'tree_summary': summarize_draft_tree(db, draft_id, version, 'card'),
            'default_cover_title': base_title,
            'default_short_title': social_cards.shorten_title_for_square(base_title),
            'has_existing_photo': bool(_find_existing_photo_row(app, db, draft_id, version)),
        }

    @app.post('/api/assets/cards/{draft_id}/generate', status_code=202)
    def generate_social_cards_api(draft_id: str, data: SocialCardGenerateInput, user=Depends(current), db=Depends(get_db)):
        draft = _require_draft(db, user, draft_id, write=True, version=data.version)
        body = str(draft.payload.get('body') or '')
        if not body.strip():
            raise HTTPException(422, '当前稿件正文为空，无法排版生成卡片')
        if data.mode == 'wechat_info' and data.info_count < 1:
            raise HTTPException(422, '正文信息卡至少需要生成 1 张')
        existing = _latest_social_card_job(db, draft_id, data.version)
        if existing and existing.payload.get('status') in ('queued', 'running'):
            return {'job': _social_card_job_view(existing)}

        palette = data.palette if data.palette in social_cards.PALETTES else 'bone_vermilion'
        title = str(draft.payload.get('title') or '精选内容')
        cover_title = data.cover_title.strip() or str(title or draft.payload.get('cover') or '').strip()
        short_title = data.short_title.strip() or social_cards.shorten_title_for_square(cover_title)

        cover_photo: bytes | None = None
        if data.use_existing_photo:
            photo_row = _find_existing_photo_row(app, db, draft_id, data.version)
            if photo_row is not None:
                local_photo = app.state.data_dir / 'assets' / photo_row.id
                storage = getattr(app.state, 'storage', None)
                try:
                    if storage is not None:
                        cover_photo = storage.read_record_bytes(photo_row.payload, local_photo, db=db)
                    else:
                        cover_photo = local_photo.read_bytes()
                except Exception:
                    cover_photo = None

        job_id = uid()
        job = Record(
            id=job_id,
            kind=SOCIAL_CARD_JOB_KIND,
            ip_id=draft.ip_id,
            owner_id=draft.owner_id,
            payload={
                'draft_id': draft_id,
                'version': data.version,
                'requested_by': user.id,
                'mode': data.mode,
                'style': data.style,
                'palette': palette,
                'page_count': data.page_count,
                'info_count': data.info_count,
                'info_ratio': data.info_ratio,
                'cover_title': cover_title,
                'short_title': short_title,
                'status': 'queued',
                'progress': 5,
                'stage': '已提交排版卡片任务，准备渲染',
                'previews': [],
                'attached_filenames': [],
                'error': None,
            },
        )
        db.add(job)
        default_card_cov = str(title or draft.payload.get('cover') or '').strip()
        if (data.cover_title.strip() and data.cover_title.strip() != default_card_cov) or existing is not None:
            from .customer_corrections import record_customer_correction
            sc_changes = []
            if data.cover_title.strip() and data.cover_title.strip() != default_card_cov:
                sc_changes.append({'field': '卡片封面标题', 'before': default_card_cov, 'after': cover_title})
            if existing is not None:
                ep = existing.payload or {}
                if ep.get('style') != data.style or ep.get('palette') != palette:
                    sc_changes.append({
                        'field': '版式与配色',
                        'before': f"{ep.get('style')}/{ep.get('palette')}",
                        'after': f'{data.style}/{palette}',
                    })
                elif not sc_changes:
                    sc_changes.append({
                        'field': '重新排版卡片',
                        'before': f"{ep.get('page_count', 5)} 张",
                        'after': f'{data.page_count} 张 · {data.style}/{palette}',
                        'force': True,
                    })
            record_customer_correction(
                db,
                user,
                module='social_card',
                skill_id='social_card',
                skill_name='一键排版卡片 Skill',
                target_id=draft_id,
                target_title=title,
                target_page='assets',
                action_label='调整排版卡片样式/标题',
                summary=f'改造排版卡片（版式：{data.style}，配色：{palette}，封面：「{cover_title[:32]}」）',
                changes=sc_changes,
                ip_id=draft.ip_id,
            )
        db.commit()

        actor_name = user.name or user.username
        kwargs = dict(
            mode=data.mode,
            title=title,
            body=body,
            style=data.style,
            palette=palette,
            page_count=data.page_count,
            info_count=data.info_count,
            info_ratio=data.info_ratio,
            cover_title=cover_title,
            short_title=short_title,
            cover_photo=cover_photo,
            actor_name=actor_name,
        )
        if getattr(app.state, 'social_card_sync', False):
            _run_social_card_job(app, job_id, **kwargs)
            with app.state.Session() as fresh:
                return {'job': _social_card_job_view(fresh.get(Record, job_id))}
        threading.Thread(
            target=_run_social_card_job,
            args=(app, job_id),
            kwargs=kwargs,
            name=f'social-card-{job_id[:8]}',
            daemon=True,
        ).start()
        return {'job': _social_card_job_view(job)}

    @app.get('/api/assets/cards/{job_id}/preview/{filename}')
    def preview_social_card(job_id: str, filename: str, user=Depends(current), db=Depends(get_db)):
        job = db.get(Record, job_id)
        if not live_record(job, SOCIAL_CARD_JOB_KIND):
            raise HTTPException(404, '卡片排版任务不存在')
        _require_draft(db, user, job.payload['draft_id'])
        if '/' in filename or '\\' in filename or '..' in filename or Path(filename).name != filename:
            raise HTTPException(404, '卡片预览文件不存在')
        allowed = {item.get('filename') for item in (job.payload.get('previews') or [])}
        if filename not in allowed:
            raise HTTPException(404, '卡片预览文件不存在')
        path = app.state.data_dir / 'social-cards' / job_id / filename
        if not path.is_file():
            raise HTTPException(404, '卡片预览文件不存在')
        return FileResponse(path, media_type='image/png')

    @app.post('/api/assets/cards/{job_id}/attach')
    def attach_social_cards(job_id: str, data: SocialCardAttachInput, user=Depends(current), db=Depends(get_db)):
        job = db.get(Record, job_id)
        if not live_record(job, SOCIAL_CARD_JOB_KIND):
            raise HTTPException(404, '卡片排版任务不存在')
        p = job.payload or {}
        if p.get('status') not in ('ready', 'attached'):
            raise HTTPException(409, '请等待卡片排版完成后再关联')
        draft = _require_draft(db, user, p['draft_id'], write=True, version=p['version'])

        preview_map = {item['filename']: item for item in (p.get('previews') or []) if item.get('filename')}
        chosen_names = list(dict.fromkeys(data.filenames))
        missing = [name for name in chosen_names if name not in preview_map]
        if missing:
            raise HTTPException(422, '所选卡片不存在，请刷新后重试')

        chosen_items = [preview_map[name] for name in chosen_names]
        new_image_count = sum(1 for item in chosen_items if item.get('role') == 'image')
        if new_image_count:
            existing_count = sum(
                1 for a in db.scalars(select(Record).where(Record.kind == 'assets'))
                if live_record(a, 'assets')
                and a.payload.get('draft_id') == draft.id
                and a.payload.get('draft_version') == p['version']
                and a.payload.get('type') == 'image'
            )
            if existing_count + new_image_count > 35:
                raise HTTPException(422, f'当前稿件已有 {existing_count} 张配图，最多关联 35 张')

        work = app.state.data_dir / 'social-cards' / job_id
        assets_dir = app.state.data_dir / 'assets'
        assets_dir.mkdir(parents=True, exist_ok=True)
        storage = getattr(app.state, 'storage', None)
        written: list[tuple[Path, dict]] = []
        created: list[dict] = []
        try:
            sort_order = _next_image_sort_order(db, draft.id, p['version'])
            for item in chosen_items:
                fname = item['filename']
                src = work / fname
                if not src.is_file():
                    raise HTTPException(409, f'未找到已排版的卡片文件：{fname}')
                raw = src.read_bytes()
                role = item.get('role') if item.get('role') in ('cover', 'cover2', 'image') else 'image'
                asset_id = uid()
                target = assets_dir / asset_id
                oss_meta: dict = {}
                if storage is not None:
                    oss_meta = storage.save_bytes(f'assets/{asset_id}', raw, local_path=target, content_type='image/png', db=db)
                else:
                    target.write_bytes(raw)
                written.append((target, oss_meta))
                payload = {
                    'draft_id': draft.id,
                    'draft_version': p['version'],
                    'type': role,
                    'filename': fname,
                    'mime': 'image/png',
                    'bytes': len(raw),
                    'hash': hashlib.sha256(raw).hexdigest(),
                    'storage_mode': 'server_managed',
                    'source_type': 'social_card',
                    'ratio': item.get('ratio') or '3:4',
                    'dimensions': item.get('dimensions') or [1080, 1440],
                    'label': item.get('label') or fname,
                    'card_style': p.get('style'),
                    'card_palette': p.get('palette'),
                    **oss_meta,
                }
                if role == 'image':
                    payload['sort_order'] = sort_order
                    sort_order += 1
                db.add(Record(
                    id=asset_id,
                    kind='assets',
                    ip_id=draft.ip_id,
                    owner_id=draft.owner_id,
                    payload=payload,
                ))
                created.append({
                    'id': asset_id,
                    'type': role,
                    'filename': fname,
                    'ratio': payload['ratio'],
                    'dimensions': payload['dimensions'],
                    'label': payload['label'],
                    'preview_url': f'/api/assets/{asset_id}/preview',
                })
            attached_filenames = list(dict.fromkeys([*(p.get('attached_filenames') or []), *chosen_names]))
            job.payload = {**p, 'status': 'attached', 'attached_filenames': attached_filenames}
            job.updated_at = now()
            audit(db, user, f'排版生成并关联 {len(created)} 张内容卡片', draft.id)
            db.commit()
        except Exception:
            for path, meta in written:
                if storage is not None:
                    storage.delete_file(meta, path)
                else:
                    path.unlink(missing_ok=True)
            raise
        return {'assets': created, 'job': _social_card_job_view(job)}
