"""AI media generation for WeChat Official Account (公众号) and web image matching for 图文贴."""
from __future__ import annotations

import hashlib
import logging
from pathlib import Path
import threading
from typing import Literal

from fastapi import Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from .db import Record, live_record, now, uid
from .integrations import video_covers, web_images
from .integrations.common import IntegrationError
from .security import can_record, require_record

LOG = logging.getLogger(__name__)
WECHAT_JOB_KIND = 'wechat_image_jobs'


class WechatGenerateInput(BaseModel):
    version: int = Field(ge=1)
    include_cover: bool = True
    body_count: int = Field(default=2, ge=0, le=3)
    body_ratio: Literal['16:9', '4:3', '1:1'] = '16:9'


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
    folder: Path = app.state.data_dir / 'assets'
    folder.mkdir(parents=True, exist_ok=True)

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
        written_files: list[Path] = []
        created_views: list[dict] = []
        try:
            with app.state.Session() as db:
                db.connection().exec_driver_sql('BEGIN IMMEDIATE')
                job = db.get(Record, job_id)
                if not job:
                    return
                draft_id = job.payload['draft_id']
                version = job.payload['version']
                draft = db.get(Record, draft_id)
                if not live_record(draft, 'drafts') or draft.payload.get('version') != version:
                    job.payload = {**job.payload, 'status': 'failed', 'error': '稿件版本已变更，请重新生成'}
                    job.updated_at = now()
                    db.commit()
                    return
                sort_order = _next_image_sort_order(db, draft_id, version)
                for item in generated:
                    asset_id = uid()
                    raw = item['bytes']
                    target = folder / asset_id
                    target.write_bytes(raw)
                    written_files.append(target)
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
            for p in written_files:
                p.unlink(missing_ok=True)
            raise
    except IntegrationError as exc:
        with app.state.Session() as db:
            job = db.get(Record, job_id)
            if job:
                job.payload = {**job.payload, 'status': 'failed', 'stage': '生成失败', 'error': str(exc)}
                job.updated_at = now()
                db.commit()
    except Exception as exc:
        LOG.warning('WeChat AI image job %s failed (%s)', job_id, type(exc).__name__)
        with app.state.Session() as db:
            job = db.get(Record, job_id)
            if job:
                job.payload = {**job.payload, 'status': 'failed', 'stage': '生成失败', 'error': '公众号配图生成中断，请稍后重试'}
                job.updated_at = now()
                db.commit()


def register(app, get_db, current, audit):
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
        if (row.payload or {}).get('storage_mode') == 'local_path':
            raise HTTPException(409, '本机路径素材不在服务端存储')
        path = app.state.data_dir / 'assets' / asset_id
        if not path.is_file():
            raise HTTPException(404, '媒体文件不存在')
        return FileResponse(path, media_type=(row.payload or {}).get('mime') or 'application/octet-stream')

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
            raise HTTPException(409, '请管理员先在「系统设置 → 封面生图」启用并配置生图服务')
        existing = _latest_wechat_job(db, draft_id, data.version)
        if existing and existing.payload.get('status') in ('queued', 'running'):
            return {'job': _job_view(existing)}
        job_id = uid()
        job = Record(
            id=job_id,
            kind=WECHAT_JOB_KIND,
            ip_id=draft.ip_id,
            owner_id=draft.owner_id,
            payload={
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
            },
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
            if can_record(db, user, draft, write=True):
                draft.payload = {**draft.payload, 'web_image_suggestions': result}
                draft.updated_at = now()
                db.commit()
        return result

    @app.post('/api/assets/web-images/{draft_id}/attach')
    def attach_web_images(draft_id: str, data: WebAttachInput, user=Depends(current), db=Depends(get_db)):
        draft = _require_draft(db, user, draft_id, write=True, version=data.version)
        existing_count = sum(
            1 for a in db.scalars(select(Record).where(Record.kind == 'assets'))
            if live_record(a, 'assets')
            and a.payload.get('draft_id') == draft_id
            and a.payload.get('draft_version') == data.version
            and a.payload.get('type') == 'image'
        )
        if existing_count + len(data.items) > 35:
            raise HTTPException(422, f'当前稿件已有 {existing_count} 张配图，最多关联 35 张')

        transport = getattr(app.state, 'web_image_transport', None)
        downloaded: list[tuple[WebAttachItem, bytes, str, tuple[int, int]]] = []
        for item in data.items:
            raw, mime, dims = web_images.download_web_image(item.image_url, transport=transport)
            downloaded.append((item, raw, mime, dims))

        folder = app.state.data_dir / 'assets'
        folder.mkdir(parents=True, exist_ok=True)
        written: list[Path] = []
        created: list[dict] = []
        try:
            sort_order = _next_image_sort_order(db, draft_id, data.version)
            for idx, (item, raw, mime, dims) in enumerate(downloaded, start=1):
                ext = {'image/jpeg': '.jpg', 'image/png': '.png', 'image/webp': '.webp'}[mime]
                safe_title = ''.join(ch for ch in (item.title or f'配图{idx}') if ch not in '/\\:*?"<>|\n\r')[:40].strip() or f'联网配图-{idx}'
                filename = safe_title if safe_title.lower().endswith(ext) else f'{safe_title}{ext}'
                asset_id = uid()
                target = folder / asset_id
                target.write_bytes(raw)
                written.append(target)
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
            audit(db, user, f'联网匹配并关联 {len(created)} 张图文贴配图', draft_id)
            db.commit()
        except Exception:
            for p in written:
                p.unlink(missing_ok=True)
            raise
        return {'assets': created}
