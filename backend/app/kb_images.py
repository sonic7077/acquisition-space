"""Knowledge Base Image Library (`6-内容生产 / 图片`) and Boss-Manual Scheduled Web Collector."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
from io import BytesIO
import logging
import os
from pathlib import Path
import re
import threading
import time
from typing import Any, Literal

from fastapi import Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from PIL import Image
from pydantic import BaseModel, Field
from sqlalchemy import select

from .db import Record, User, live_record, now, uid
from .demand_analysis import _latest_owner_manual_context
from .draft_media_ai import _next_image_sort_order, _require_draft
from .integrations import boss_image_planner as bip
from .integrations import web_images
from .integrations.common import config as integration_config
from .integrations.persona_search import resolve_user_persona
from .knowledge_categories import (
    IMAGE_MEDIA_CATEGORY_MAP,
    IMAGE_ROOT_ID,
    flatten,
    get_user_tree,
    image_leaf_for,
)
from .security import can_record, require_record

LOG = logging.getLogger(__name__)
KB_IMAGE_KIND = 'kb_images'
KB_IMAGE_SCHED_KIND = 'kb_image_schedule'

_COLLECT_LOCK = threading.Lock()
_ACTIVE_SCHED_KEYS: set[str] = set()
_ALLOWED_MIMES = {'image/png': 'png', 'image/jpeg': 'jpg', 'image/webp': 'webp'}
_MAX_UPLOAD_BYTES = 12 * 1024 * 1024


class KbImageUpdateInput(BaseModel):
    title: str | None = Field(default=None, max_length=120)
    category_id: str | None = Field(default=None, max_length=80)
    media_channel: str | None = Field(default=None, max_length=40)
    structure_type: str | None = Field(default=None, max_length=40)
    tags: list[str] | None = None


class KbImageScheduleInput(BaseModel):
    enabled: bool = False
    interval_hours: int = Field(default=24, ge=1, le=720)
    max_images_per_run: int = Field(default=8, ge=2, le=24)
    target_category_id: str | None = Field(default=None, max_length=80)
    custom_keywords: list[str] = Field(default_factory=list, max_length=12)


class CollectNowInput(BaseModel):
    max_images: int | None = Field(default=None, ge=1, le=24)
    target_category_id: str | None = Field(default=None, max_length=80)
    custom_keywords: list[str] | None = None
    sync: bool = False


class KbImageAttachInput(BaseModel):
    version: int = Field(ge=1)
    image_ids: list[str] = Field(min_length=1, max_length=12)
    target_role: Literal['auto', 'cover', 'cover2', 'image'] = 'auto'


def _resolve_llm_config(app) -> dict[str, str] | None:
    try:
        cfg = integration_config(app, 'model')
        if (
            cfg.get('enabled')
            and cfg.get('base_url')
            and cfg.get('model')
            and cfg.get('api_key_encrypted')
        ):
            api_key = app.state.secrets.decrypt(cfg['api_key_encrypted'])
            if api_key:
                return {
                    'base_url': str(cfg['base_url']).strip(),
                    'model': str(cfg['model']).strip(),
                    'api_key': api_key,
                }
    except Exception:
        pass
    return None


def _resolve_boss_manual_for_images(db, user: User) -> tuple[str, str]:
    """Resolve the best verified 老板说明书 for image collection, with safe fallback to
    the user's active writer profile or matched shared owner-manual."""
    title, text = _latest_owner_manual_context(db, user)
    if text.strip():
        return title, text

    # Fallback 1: user's own active/latest personal writer profile
    writers = [
        r for r in db.scalars(select(Record).where(Record.kind == 'writers').order_by(Record.updated_at.desc()))
        if live_record(r, 'writers') and (r.owner_id == user.id or can_record(db, user, r))
    ]
    writers.sort(
        key=lambda r: (
            1 if r.owner_id == user.id else 0,
            1 if (r.payload or {}).get('status') == 'active' else 0,
            str(r.updated_at or r.created_at or ''),
        ),
        reverse=True,
    )
    for w in writers:
        wp = w.payload or {}
        stext = str(wp.get('skill_text') or '').strip()
        if not stext and isinstance(wp.get('answers'), list):
            stext = '\n'.join(str(a).strip() for a in wp['answers'] if str(a).strip())
        if len(stext) >= 20:
            wname = str(wp.get('name') or '专属写手').strip()
            return f'{wname}·老板说明书', stext[:2500]

    # Fallback 2: verified workspace owner-manual matching the user's name/username, or latest shared manual
    uname = (getattr(user, 'username', '') or '').strip().lower()
    disp = (getattr(user, 'name', '') or '').strip().lower()
    all_manuals = [
        doc for doc in db.scalars(select(Record).where(Record.kind == 'knowledge').order_by(Record.updated_at.desc()))
        if live_record(doc, 'knowledge')
        and (doc.payload or {}).get('category_id') == 'owner-manual'
        and (doc.payload or {}).get('status') == 'verified'
        and str((doc.payload or {}).get('text') or '').strip()
    ]
    if all_manuals:
        def _rank(doc: Record) -> tuple[int, int, str]:
            t = str((doc.payload or {}).get('title') or '').lower()
            name_hit = 1 if ((uname and uname in t) or (disp and disp in t)) else 0
            non_placeholder = 0 if '待核实，请替换为本人资料' in str((doc.payload or {}).get('text') or '') else 1
            return (name_hit, non_placeholder, str(doc.updated_at or doc.created_at or ''))
        all_manuals.sort(key=_rank, reverse=True)
        picked = all_manuals[0]
        p = picked.payload or {}
        return str(p.get('title') or '老板说明书'), str(p.get('text') or '')[:2500]
    return '', ''


def search_and_archive_draft_images(
    app,
    db,
    user: User,
    *,
    draft: Record,
    query: str = '',
    media_type: str = 'tietu',
    limit: int = 6,
    save_to_kb: bool = True,
    transport=None,
) -> dict[str, Any]:
    """Search copyright-safe images via curated waterfall (Pexels/Unsplash/StockSnap CC0/Openverse)
    for a draft and archive downloaded images into `6-内容生产 / 图片`."""
    title = str((draft.payload or {}).get('title') or '')
    body = str((draft.payload or {}).get('body') or '')
    clean_q = (query or '').strip()
    llm_cfg = _resolve_llm_config(app) if transport is None else None
    used_queries: list[str] = []
    if clean_q:
        used_queries = [clean_q]
        en_q = web_images.chinese_to_visual_en(clean_q, f'{title} {body[:200]}')
        if llm_cfg and not re.search(r'[A-Za-z]{3,}', clean_q):
            llm_slots = web_images.translate_draft_queries_with_llm(clean_q, body[:400], llm_config=llm_cfg, max_slots=1)
            if llm_slots and llm_slots[0].get('query_en'):
                en_q = llm_slots[0]['query_en']
        candidates = web_images.search_web_images(
            clean_q,
            query_en=en_q,
            limit=max(4, limit + 2),
            transport=transport,
        )
    else:
        matched = web_images.auto_match_for_draft(
            title,
            body,
            max_slots=3,
            per_slot=max(2, (limit + 2) // 3),
            llm_config=llm_cfg,
            transport=transport,
        )
        used_queries = [str(s.get('query') or '') for s in (matched.get('queries') or []) if s.get('query')]
        candidates = matched.get('candidates') or []

    channel_map = {'wechat': 'wechat', 'tietu': 'xhs', 'moments': 'moments', 'video': 'video'}
    ch = channel_map.get(media_type, 'xhs')
    cat_id = IMAGE_MEDIA_CATEGORY_MAP.get(ch, 'production-images-xhs')

    archived: list[dict[str, Any]] = []
    skipped_dups = 0
    failed = 0
    if save_to_kb and candidates:
        for hit in candidates:
            if len(archived) >= limit:
                break
            img_url = hit.get('image_url') or ''
            if not img_url:
                continue
            try:
                raw, mime, _dims = web_images.download_web_image(
                    img_url,
                    fallback_url=str(hit.get('preview_url') or ''),
                    transport=transport,
                )
                row, is_new = save_kb_image(
                    app,
                    db,
                    user,
                    raw_bytes=raw,
                    mime=mime,
                    title=hit.get('title') or clean_q or title[:40] or '实拍配图',
                    category_id=cat_id,
                    media_channel=ch,
                    structure_type='行业实拍图',
                    source_type='draft_search',
                    skill_name='kb-image-library',
                    search_query=clean_q or (used_queries[0] if used_queries else title[:40]),
                    source_url=img_url,
                    source_name=hit.get('source_name') or '版权安全图库',
                    license_text=hit.get('license') or '',
                    creator=hit.get('creator') or '',
                    tags=['实拍配图', bip.MEDIA_CHANNEL_LABELS.get(ch, ''), *(used_queries[:1])],
                    draft_id=draft.id,
                    deduplicate=True,
                )
                view = _image_view(row)
                if is_new:
                    archived.append(view)
                else:
                    skipped_dups += 1
                    archived.append(view)
            except Exception:
                failed += 1
        db.commit()

    return {
        'items': archived,
        'candidates': candidates[:limit],
        'queries': used_queries,
        'archived': len(archived),
        'duplicates': skipped_dups,
        'failed': failed,
        'waterfall': 'Pexels（中文优先）→ Unsplash → StockSnap CC0 精选摄影 → Openverse 相关性严选 → 无水印图库',
    }


def _schedule_key(user: User) -> str:
    team_id = getattr(user, 'team_id', None)
    if team_id:
        return f'kb-img-sched-team-{team_id}'
    return f'kb-img-sched-user-{user.id}'


def _kb_images_dir(app) -> Path:
    d = app.state.data_dir / 'kb-images'
    d.mkdir(parents=True, exist_ok=True)
    return d


def _ratio_label(w: int, h: int) -> str:
    if w <= 0 or h <= 0:
        return '1:1'
    r = w / h
    for target, label in (
        (21 / 9, '21:9'),
        (2.35, '2.35:1'),
        (16 / 9, '16:9'),
        (4 / 3, '4:3'),
        (1.0, '1:1'),
        (3 / 4, '3:4'),
        (9 / 16, '9:16'),
    ):
        if abs(r - target) <= 0.14:
            return label
    return f'{w}×{h}'


def _image_view(row: Record) -> dict[str, Any]:
    p = row.payload or {}
    return {
        'id': row.id,
        'title': p.get('title') or '未命名图片',
        'category_id': p.get('category_id') or 'production-images-boss',
        'category_path': p.get('category_path') or '6-内容生产/图片/老板人设与行业实拍',
        'media_channel': p.get('media_channel') or 'boss',
        'media_channel_label': bip.MEDIA_CHANNEL_LABELS.get(p.get('media_channel') or 'boss', '通用配图'),
        'structure_type': p.get('structure_type') or '通用配图',
        'source_type': p.get('source_type') or 'manual_upload',
        'skill_name': p.get('skill_name') or 'kb-image-library',
        'theme_id': p.get('theme_id'),
        'layout_recipe': p.get('layout_recipe'),
        'style_mode': p.get('style_mode'),
        'boss_manual_title': p.get('boss_manual_title') or '',
        'search_query': p.get('search_query') or '',
        'source_url': p.get('source_url') or '',
        'source_name': p.get('source_name') or '',
        'license': p.get('license') or '',
        'creator': p.get('creator') or '',
        'width': int(p.get('width') or 0),
        'height': int(p.get('height') or 0),
        'ratio': p.get('ratio') or _ratio_label(int(p.get('width') or 0), int(p.get('height') or 0)),
        'file_size': int(p.get('file_size') or 0),
        'mime': p.get('mime') or 'image/png',
        'tags': p.get('tags') or [],
        'draft_id': p.get('draft_id'),
        'created_by_name': p.get('created_by_name') or '',
        'file_url': f'/api/knowledge/images/{row.id}/file',
        'created_at': row.created_at,
        'updated_at': row.updated_at,
    }


def _find_duplicate_kb_image(db, user: User, *, sha256: str, source_url: str = '') -> Record | None:
    for row in db.scalars(select(Record).where(Record.kind == KB_IMAGE_KIND).order_by(Record.created_at.desc())):
        if not live_record(row, KB_IMAGE_KIND) or not can_record(db, user, row):
            continue
        p = row.payload or {}
        if sha256 and p.get('sha256') == sha256:
            return row
        if source_url and p.get('source_url') == source_url:
            return row
    return None


def save_kb_image(
    app,
    db,
    user: User,
    *,
    raw_bytes: bytes,
    mime: str,
    title: str,
    category_id: str | None = None,
    media_channel: str | None = None,
    structure_type: str = '通用配图',
    source_type: str = 'manual_upload',
    skill_name: str = 'kb-image-library',
    theme_id: str | None = None,
    layout_recipe: str | None = None,
    style_mode: str | None = None,
    boss_manual_title: str = '',
    search_query: str = '',
    source_url: str = '',
    source_name: str = '',
    license_text: str = '',
    creator: str = '',
    tags: list[str] | None = None,
    draft_id: str | None = None,
    deduplicate: bool = True,
) -> tuple[Record, bool]:
    """Validate, deduplicate, write to disk, and persist a `kb_images` record."""
    if not raw_bytes or len(raw_bytes) > _MAX_UPLOAD_BYTES:
        raise HTTPException(422, '图片大小需在 12 MB 以内')
    try:
        with Image.open(BytesIO(raw_bytes)) as img:
            fmt = (img.format or '').upper()
            if fmt not in ('PNG', 'JPEG', 'WEBP'):
                raise HTTPException(422, '仅支持 PNG、JPEG 或 WebP 图片格式')
            width, height = img.size
            detected_mime = {'PNG': 'image/png', 'JPEG': 'image/jpeg', 'WEBP': 'image/webp'}[fmt]
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(422, '无法识别的图片文件，请检查格式') from None

    final_mime = detected_mime if detected_mime in _ALLOWED_MIMES else (mime if mime in _ALLOWED_MIMES else 'image/png')
    ext = _ALLOWED_MIMES[final_mime]
    digest = hashlib.sha256(raw_bytes).hexdigest()

    if deduplicate:
        dup = _find_duplicate_kb_image(db, user, sha256=digest, source_url=source_url)
        if dup is not None:
            return dup, False

    cat_key = category_id or IMAGE_MEDIA_CATEGORY_MAP.get(media_channel or '', 'production-images-boss')
    dest = image_leaf_for(db, user, cat_key)
    resolved_channel = media_channel or bip.CATEGORY_TO_MEDIA_CHANNEL.get(dest['category_id'], 'boss')
    clean_tags = [str(t).strip()[:30] for t in (tags or []) if str(t).strip()][:12]

    rec_id = uid()
    target = _kb_images_dir(app) / f'{rec_id}.{ext}'
    storage = getattr(app.state, 'storage', None)
    oss_meta: dict[str, Any] = {}
    if storage is not None:
        oss_meta = storage.save_bytes(
            f'kb-images/{rec_id}.{ext}',
            raw_bytes,
            local_path=target,
            content_type=final_mime,
            db=db,
        )
    else:
        target.write_bytes(raw_bytes)

    payload = {
        'title': str(title or '未命名图片').strip()[:120] or '未命名图片',
        'category_id': dest['category_id'],
        'category_path': dest['category_path'],
        'media_channel': resolved_channel,
        'structure_type': structure_type or '通用配图',
        'source_type': source_type,
        'skill_name': skill_name,
        'theme_id': theme_id,
        'layout_recipe': layout_recipe,
        'style_mode': style_mode,
        'boss_manual_title': boss_manual_title[:120],
        'search_query': search_query[:120],
        'source_url': source_url[:1000],
        'source_name': source_name[:80],
        'license': license_text[:160],
        'creator': creator[:120],
        'mime': final_mime,
        'ext': ext,
        'width': width,
        'height': height,
        'ratio': _ratio_label(width, height),
        'file_size': len(raw_bytes),
        'sha256': digest,
        'tags': clean_tags,
        'draft_id': draft_id,
        'created_by_name': getattr(user, 'name', '') or getattr(user, 'username', ''),
        **oss_meta,
    }
    row = Record(id=rec_id, kind=KB_IMAGE_KIND, ip_id=None, owner_id=user.id, payload=payload)
    db.add(row)
    db.flush()
    return row, True


def _kb_image_file_path(app, row: Record) -> Path:
    ext = (row.payload or {}).get('ext') or 'png'
    return _kb_images_dir(app) / f'{row.id}.{ext}'


def _default_schedule_payload(user: User) -> dict[str, Any]:
    return {
        'enabled': False,
        'interval_hours': 24,
        'max_images_per_run': 8,
        'target_category_id': '',
        'custom_keywords': [],
        'team_id': getattr(user, 'team_id', None),
        'owner_user_id': user.id,
        'status': 'idle',
        'progress_note': '',
        'last_run_at': None,
        'next_run_at': None,
        'last_status': 'idle',
        'last_summary': '',
        'last_collected_count': 0,
        'total_collected': 0,
        'last_queries': [],
        'recent_runs': [],
    }


def _get_or_init_schedule(db, user: User) -> tuple[Record | None, dict[str, Any]]:
    key = _schedule_key(user)
    row = db.get(Record, key)
    if row and isinstance(row.payload, dict):
        return row, {**_default_schedule_payload(user), **row.payload}
    return None, _default_schedule_payload(user)


def _compute_next_run(interval_hours: int, base_iso: str | None = None) -> str:
    base = datetime.now(timezone.utc)
    if base_iso:
        try:
            base = datetime.fromisoformat(base_iso.replace('Z', '+00:00'))
        except ValueError:
            pass
    return (base + timedelta(hours=max(1, min(720, int(interval_hours))))).isoformat()


def _schedule_view(db, user: User, payload: dict[str, Any], *, llm_config: dict[str, str] | None = None) -> dict[str, Any]:
    owner_title, owner_text = _resolve_boss_manual_for_images(db, user)
    persona = resolve_user_persona(db, user)
    plans = bip.plan_boss_image_queries(
        persona,
        owner_text,
        custom_keywords=payload.get('custom_keywords') or [],
        target_category_id=payload.get('target_category_id') or None,
        max_queries=6,
        llm_config=llm_config,
    )
    key = _schedule_key(user)
    is_running = key in _ACTIVE_SCHED_KEYS or payload.get('status') == 'running'
    return {
        'enabled': bool(payload.get('enabled')),
        'interval_hours': int(payload.get('interval_hours') or 24),
        'max_images_per_run': int(payload.get('max_images_per_run') or 8),
        'target_category_id': payload.get('target_category_id') or '',
        'custom_keywords': payload.get('custom_keywords') or [],
        'status': 'running' if is_running else (payload.get('status') or 'idle'),
        'progress_note': payload.get('progress_note') or '',
        'last_run_at': payload.get('last_run_at'),
        'next_run_at': payload.get('next_run_at'),
        'last_status': payload.get('last_status') or 'idle',
        'last_summary': payload.get('last_summary') or '',
        'last_collected_count': int(payload.get('last_collected_count') or 0),
        'total_collected': int(payload.get('total_collected') or 0),
        'last_queries': payload.get('last_queries') or [],
        'recent_runs': (payload.get('recent_runs') or [])[:10],
        'boss_context': {
            'has_manual': bool(owner_text.strip()),
            'manual_title': owner_title or '未检测到已核验老板说明书（将结合老板档案/默认场景采图）',
            'industry': persona.get('industry') or '',
            'boss_name': persona.get('boss_name') or '',
            'excluded_terms': (persona.get('excluded_terms') or [])[:8],
            'planned_queries': plans,
        },
    }


def execute_boss_image_collection(
    app,
    user_id: str,
    sched_key: str,
    *,
    source_type: str = 'scheduled_boss_search',
    max_images_override: int | None = None,
    target_category_override: str | None = None,
    custom_keywords_override: list[str] | None = None,
    transport=None,
) -> dict[str, Any]:
    """Execute one boss-manual web image collection run and save deduplicated images to `6-内容生产 / 图片`."""
    with _COLLECT_LOCK:
        if sched_key in _ACTIVE_SCHED_KEYS:
            return {'skipped': True, 'reason': 'already_running'}
        _ACTIVE_SCHED_KEYS.add(sched_key)

    started_at = now()
    collected_ids: list[str] = []
    skipped_dups = 0
    failed_downloads = 0
    used_queries: list[str] = []
    summary = ''
    run_status = 'ok'

    try:
        with app.state.Session() as db:
            user = db.get(User, user_id)
            if not user:
                return {'skipped': True, 'reason': 'user_missing'}
            sched_row, sched_payload = _get_or_init_schedule(db, user)
            owner_title, owner_text = _resolve_boss_manual_for_images(db, user)
            persona = resolve_user_persona(db, user)
            llm_cfg = _resolve_llm_config(app) if transport is None else None

            max_images = int(max_images_override or sched_payload.get('max_images_per_run') or 8)
            max_images = max(1, min(24, max_images))
            target_cat = (target_category_override if target_category_override is not None else sched_payload.get('target_category_id')) or ''
            custom_kws = custom_keywords_override if custom_keywords_override is not None else (sched_payload.get('custom_keywords') or [])

            plans = bip.plan_boss_image_queries(
                persona,
                owner_text,
                custom_keywords=custom_kws,
                target_category_id=target_cat or None,
                max_queries=min(6, max(2, (max_images + 1) // 2)),
                llm_config=llm_cfg,
            )
            used_queries = [p['query'] for p in plans]

            # Mark running
            running_payload = {
                **sched_payload,
                'status': 'running',
                'progress_note': f'正在按老板说明书检索 {len(plans)} 组场景关键词…',
            }
            if sched_row is None:
                sched_row = Record(id=sched_key, kind=KB_IMAGE_SCHED_KIND, ip_id=None, owner_id=user.id, payload=running_payload)
                db.add(sched_row)
            else:
                sched_row.payload = running_payload
                sched_row.updated_at = now()
            db.commit()

        # Perform network searches outside DB write transaction
        per_slot = max(2, (max_images + len(plans) - 1) // max(1, len(plans)))
        candidates_to_download: list[tuple[dict[str, Any], dict[str, Any]]] = []
        seen_urls: set[str] = set()
        for plan in plans:
            hits = web_images.search_web_images(
                plan['query'],
                query_en=plan.get('query_en', ''),
                limit=per_slot + 3,
                transport=transport,
            )
            picked_here = 0
            for hit in hits:
                url = hit.get('image_url') or ''
                if not url or url in seen_urls:
                    continue
                seen_urls.add(url)
                candidates_to_download.append((plan, hit))
                picked_here += 1
                if picked_here >= per_slot + 1:
                    break

        downloaded: list[tuple[dict[str, Any], dict[str, Any], bytes, str]] = []
        for plan, hit in candidates_to_download:
            if len(downloaded) >= max_images:
                break
            try:
                raw, mime, _dims = web_images.download_web_image(
                    hit['image_url'],
                    fallback_url=str(hit.get('preview_url') or ''),
                    transport=transport,
                )
                downloaded.append((plan, hit, raw, mime))
            except Exception:
                failed_downloads += 1

        # Persist collected images in Knowledge Base `6-内容生产 / 图片`
        with app.state.Session() as db:
            user = db.get(User, user_id)
            if not user:
                return {'skipped': True, 'reason': 'user_missing'}
            owner_title, _ = _resolve_boss_manual_for_images(db, user)
            for plan, hit, raw, mime in downloaded:
                try:
                    row, created = save_kb_image(
                        app,
                        db,
                        user,
                        raw_bytes=raw,
                        mime=mime,
                        title=hit.get('title') or plan['query'],
                        category_id=plan['category_id'],
                        media_channel=plan['media_channel'],
                        structure_type=plan['structure_type'],
                        source_type=source_type,
                        skill_name='kb-image-library',
                        boss_manual_title=owner_title or '老板人设',
                        search_query=plan['query'],
                        source_url=hit.get('image_url') or '',
                        source_name=hit.get('source_name') or '联网图库',
                        license_text=hit.get('license') or '',
                        creator=hit.get('creator') or '',
                        tags=[plan['structure_type'], bip.MEDIA_CHANNEL_LABELS.get(plan['media_channel'], ''), plan['query'][:16]],
                        deduplicate=True,
                    )
                    if created:
                        collected_ids.append(row.id)
                    else:
                        skipped_dups += 1
                except Exception:
                    failed_downloads += 1

            finished_at = now()
            if collected_ids:
                summary = f'本次新入库 {len(collected_ids)} 张图（跳过重复 {skipped_dups} 张），已按媒体与结构自动分类保存至「6-内容生产 / 图片」'
                run_status = 'ok'
            elif skipped_dups:
                summary = f'检索完成，命中的 {skipped_dups} 张图均已在图库中（已自动去重）'
                run_status = 'ok'
            else:
                summary = '本次未检索到可下载的新增清晰图片，请检查网络或补充搜图关键词'
                run_status = 'partial'

            sched_row, sched_payload = _get_or_init_schedule(db, user)
            interval_hours = int(sched_payload.get('interval_hours') or 24)
            run_entry = {
                'at': finished_at,
                'source': '定时任务' if source_type == 'scheduled_boss_search' else '手动触发',
                'status': run_status,
                'collected': len(collected_ids),
                'skipped_dups': skipped_dups,
                'queries': used_queries[:6],
                'summary': summary,
            }
            recent = [run_entry, *(sched_payload.get('recent_runs') or [])][:10]
            updated_payload = {
                **sched_payload,
                'status': 'idle',
                'progress_note': '',
                'last_run_at': finished_at,
                'next_run_at': _compute_next_run(interval_hours, finished_at) if sched_payload.get('enabled') else None,
                'last_status': run_status,
                'last_summary': summary,
                'last_collected_count': len(collected_ids),
                'total_collected': int(sched_payload.get('total_collected') or 0) + len(collected_ids),
                'last_queries': used_queries[:6],
                'recent_runs': recent,
            }
            if sched_row is None:
                db.add(Record(id=sched_key, kind=KB_IMAGE_SCHED_KIND, ip_id=None, owner_id=user.id, payload=updated_payload))
            else:
                sched_row.payload = updated_payload
                sched_row.updated_at = finished_at
            db.add(Record(
                kind='audit',
                owner_id=user.id,
                payload={
                    'actor': '系统定时任务' if source_type == 'scheduled_boss_search' else (user.name or user.username),
                    'action': f'按老板说明书采集入库 {len(collected_ids)} 张知识库图片',
                    'object_id': IMAGE_ROOT_ID,
                },
            ))
            db.commit()
    except Exception as exc:
        LOG.warning('Boss image collection failed for %s (%s: %s)', sched_key, type(exc).__name__, exc)
        run_status = 'failed'
        summary = f'采集异常：{type(exc).__name__}'
        try:
            with app.state.Session() as db:
                row = db.get(Record, sched_key)
                if row and isinstance(row.payload, dict):
                    interval_hours = int(row.payload.get('interval_hours') or 24)
                    ts = now()
                    row.payload = {
                        **row.payload,
                        'status': 'idle',
                        'progress_note': '',
                        'last_run_at': ts,
                        'next_run_at': _compute_next_run(interval_hours, ts) if row.payload.get('enabled') else None,
                        'last_status': 'failed',
                        'last_summary': summary,
                    }
                    row.updated_at = ts
                    db.commit()
        except Exception:
            pass
    finally:
        with _COLLECT_LOCK:
            _ACTIVE_SCHED_KEYS.discard(sched_key)

    return {
        'status': run_status,
        'collected': len(collected_ids),
        'collected_ids': collected_ids,
        'skipped_dups': skipped_dups,
        'failed_downloads': failed_downloads,
        'queries': used_queries,
        'summary': summary,
        'started_at': started_at,
    }


def run_due_image_schedules(app, *, transport=None) -> int:
    """Check and execute any due scheduled boss-manual image collection tasks."""
    due: list[tuple[str, str]] = []
    now_dt = datetime.now(timezone.utc)
    with app.state.Session() as db:
        for row in db.scalars(select(Record).where(Record.kind == KB_IMAGE_SCHED_KIND)):
            p = row.payload or {}
            if not p.get('enabled'):
                continue
            next_iso = p.get('next_run_at')
            is_due = not next_iso
            if next_iso:
                try:
                    is_due = datetime.fromisoformat(str(next_iso).replace('Z', '+00:00')) <= now_dt
                except ValueError:
                    is_due = True
            owner_id = str(p.get('owner_user_id') or row.owner_id or '').strip()
            if is_due and owner_id:
                due.append((row.id, owner_id))
    executed = 0
    for sched_key, owner_id in due:
        res = execute_boss_image_collection(app, owner_id, sched_key, source_type='scheduled_boss_search', transport=transport)
        if not res.get('skipped'):
            executed += 1
    return executed


def start_image_schedule_loop(app) -> None:
    """Start lightweight background daemon thread checking due boss-manual image schedules every 60s."""
    if os.environ.get('PYTEST_CURRENT_TEST') or os.environ.get('ACQ_DISABLE_IMAGE_SCHEDULER') == '1':
        return
    if getattr(app.state, '_kb_img_scheduler_started', False):
        return
    app.state._kb_img_scheduler_started = True

    def _loop():
        time.sleep(30)
        while True:
            try:
                run_due_image_schedules(app)
            except Exception:
                LOG.exception('Scheduled boss-image collector loop error')
            time.sleep(60)

    threading.Thread(target=_loop, name='kb-boss-image-scheduler', daemon=True).start()


# ---------------------------------------------------------------------------
# Route Registration
# ---------------------------------------------------------------------------

def register(app, get_db, current, audit):
    @app.get('/api/knowledge/images')
    def list_kb_images(
        category_id: str | None = None,
        media_channel: str | None = None,
        structure_type: str | None = None,
        source_type: str | None = None,
        q: str | None = None,
        user=Depends(current),
        db=Depends(get_db),
    ):
        tree = get_user_tree(db, user)
        flat = {n['id']: n for n in flatten(tree)}
        selected_path = flat.get(category_id, {}).get('path') if category_id else None
        query_lower = (q or '').strip().lower()

        all_visible: list[dict[str, Any]] = []
        counts_by_category: dict[str, int] = {}
        counts_by_media: dict[str, int] = {}
        counts_by_structure: dict[str, int] = {}

        for row in db.scalars(select(Record).where(Record.kind == KB_IMAGE_KIND).order_by(Record.created_at.desc(), Record.id.desc())):
            if not live_record(row, KB_IMAGE_KIND) or not can_record(db, user, row):
                continue
            item = _image_view(row)
            all_visible.append(item)
            cid = item['category_id']
            counts_by_category[cid] = counts_by_category.get(cid, 0) + 1
            mc = item['media_channel']
            counts_by_media[mc] = counts_by_media.get(mc, 0) + 1
            st = item['structure_type']
            counts_by_structure[st] = counts_by_structure.get(st, 0) + 1

        filtered = []
        for item in all_visible:
            if selected_path:
                cpath = item['category_path'] or ''
                if cpath != selected_path and not cpath.startswith(selected_path + '/'):
                    continue
            if media_channel and media_channel != 'all' and item['media_channel'] != media_channel:
                continue
            if structure_type and structure_type != 'all' and item['structure_type'] != structure_type:
                continue
            if source_type and source_type != 'all' and item['source_type'] != source_type:
                continue
            if query_lower:
                hay = ' '.join([
                    item['title'],
                    item['category_path'],
                    item['structure_type'],
                    item['media_channel_label'],
                    item['search_query'],
                    ' '.join(item['tags']),
                ]).lower()
                if query_lower not in hay:
                    continue
            filtered.append(item)

        return {
            'items': filtered,
            'total': len(all_visible),
            'filtered_total': len(filtered),
            'counts_by_category': counts_by_category,
            'counts_by_media': counts_by_media,
            'counts_by_structure': counts_by_structure,
        }

    @app.get('/api/knowledge/images/sources-md')
    def export_kb_images_sources_md(
        category_id: str | None = None,
        media_channel: str | None = None,
        user=Depends(current),
        db=Depends(get_db),
    ):
        tree = get_user_tree(db, user)
        flat = {n['id']: n for n in flatten(tree)}
        selected_path = flat.get(category_id, {}).get('path') if category_id else None
        items: list[dict[str, Any]] = []
        for row in db.scalars(select(Record).where(Record.kind == KB_IMAGE_KIND).order_by(Record.created_at.desc(), Record.id.desc())):
            if not live_record(row, KB_IMAGE_KIND) or not can_record(db, user, row):
                continue
            item = _image_view(row)
            if selected_path:
                cpath = item['category_path'] or ''
                if cpath != selected_path and not cpath.startswith(selected_path + '/'):
                    continue
            if media_channel and media_channel != 'all' and item['media_channel'] != media_channel:
                continue
            items.append(item)
        md = web_images.export_sources_markdown(items)
        return Response(
            content=md,
            media_type='text/markdown; charset=utf-8',
            headers={'Content-Disposition': 'attachment; filename="SOURCES.md"'},
        )

    @app.get('/api/knowledge/images/schedule')
    def get_kb_image_schedule(user=Depends(current), db=Depends(get_db)):
        _, payload = _get_or_init_schedule(db, user)
        return _schedule_view(db, user, payload)

    @app.put('/api/knowledge/images/schedule')
    def update_kb_image_schedule(data: KbImageScheduleInput, user=Depends(current), db=Depends(get_db)):
        target_cat = (data.target_category_id or '').strip()
        if target_cat and target_cat != IMAGE_ROOT_ID:
            image_leaf_for(db, user, target_cat)
        clean_kws = [str(k).strip()[:40] for k in data.custom_keywords if str(k).strip()][:12]
        key = _schedule_key(user)
        row, cur = _get_or_init_schedule(db, user)
        ts = now()
        next_run = _compute_next_run(data.interval_hours, ts) if data.enabled else None
        updated = {
            **cur,
            'enabled': bool(data.enabled),
            'interval_hours': int(data.interval_hours),
            'max_images_per_run': int(data.max_images_per_run),
            'target_category_id': target_cat,
            'custom_keywords': clean_kws,
            'owner_user_id': user.id,
            'team_id': getattr(user, 'team_id', None),
            'next_run_at': next_run,
        }
        if row is None:
            db.add(Record(id=key, kind=KB_IMAGE_SCHED_KIND, ip_id=None, owner_id=user.id, payload=updated))
        else:
            row.payload = updated
            row.updated_at = ts
        audit(db, user, f'更新知识库老板人设定时采图配置（{"已开启" if data.enabled else "已暂停"} · 每 {data.interval_hours} 小时）', key)
        db.commit()
        return _schedule_view(db, user, updated)

    @app.post('/api/knowledge/images/collect-now')
    def trigger_boss_image_collect_now(data: CollectNowInput, user=Depends(current), db=Depends(get_db)):
        key = _schedule_key(user)
        row, cur = _get_or_init_schedule(db, user)
        if key in _ACTIVE_SCHED_KEYS:
            return {'started': False, 'message': '正在执行采图任务中，请稍候', 'schedule': _schedule_view(db, user, cur)}
        if data.target_category_id and data.target_category_id != IMAGE_ROOT_ID:
            image_leaf_for(db, user, data.target_category_id)
        if row is None:
            db.add(Record(id=key, kind=KB_IMAGE_SCHED_KIND, ip_id=None, owner_id=user.id, payload=cur))
            db.commit()
        if data.sync:
            result = execute_boss_image_collection(
                app,
                user.id,
                key,
                source_type='manual_boss_search',
                max_images_override=data.max_images,
                target_category_override=data.target_category_id,
                custom_keywords_override=data.custom_keywords,
            )
            _, latest = _get_or_init_schedule(db, user)
            return {'started': True, 'result': result, 'schedule': _schedule_view(db, user, latest)}
        threading.Thread(
            target=execute_boss_image_collection,
            args=(app, user.id, key),
            kwargs={
                'source_type': 'manual_boss_search',
                'max_images_override': data.max_images,
                'target_category_override': data.target_category_id,
                'custom_keywords_override': data.custom_keywords,
            },
            name=f'boss-img-collect-{key[:12]}',
            daemon=True,
        ).start()
        return {
            'started': True,
            'message': '已启动按老板说明书检索网络图片任务，完成后自动归档至「6-内容生产 / 图片」',
            'schedule': _schedule_view(db, user, {**cur, 'status': 'running', 'progress_note': '正在启动网络采图…'}),
        }

    @app.get('/api/knowledge/images/{image_id}/file')
    def get_kb_image_file(image_id: str, user=Depends(current), db=Depends(get_db)):
        row = db.get(Record, image_id)
        if not live_record(row, KB_IMAGE_KIND):
            raise HTTPException(404, '图库图片不存在')
        require_record(db, user, row)
        path = _kb_image_file_path(app, row)
        storage = getattr(app.state, 'storage', None)
        if storage is not None:
            return storage.serve_record_file(
                row.payload,
                path,
                media_type=(row.payload or {}).get('mime') or 'image/png',
                inline=True,
                cache_control='private, max-age=3600',
                db=db,
                not_found_detail='图片文件不存在',
            )
        if not path.is_file():
            raise HTTPException(404, '图片文件不存在')
        return FileResponse(path, media_type=(row.payload or {}).get('mime') or 'image/png', headers={'Cache-Control': 'private, max-age=3600'})

    @app.post('/api/knowledge/images/upload')
    async def upload_kb_images(
        files: list[UploadFile] = File(...),
        category_id: str = Form(default='production-images-boss'),
        media_channel: str = Form(default=''),
        structure_type: str = Form(default='行业实拍图'),
        tags: str = Form(default=''),
        user=Depends(current),
        db=Depends(get_db),
    ):
        if not files or len(files) > 20:
            raise HTTPException(422, '单次最多上传 20 张图片')
        dest = image_leaf_for(db, user, category_id)
        tag_list = [t.strip() for t in tags.replace('，', ',').split(',') if t.strip()][:10]
        created: list[dict[str, Any]] = []
        duplicates = 0
        for upload in files:
            raw = await upload.read()
            title = Path(upload.filename or '上传图片').stem[:100]
            row, is_new = save_kb_image(
                app,
                db,
                user,
                raw_bytes=raw,
                mime=upload.content_type or 'image/png',
                title=title,
                category_id=dest['category_id'],
                media_channel=media_channel or bip.CATEGORY_TO_MEDIA_CHANNEL.get(dest['category_id'], 'boss'),
                structure_type=structure_type or '行业实拍图',
                source_type='manual_upload',
                source_name='本地上传',
                tags=tag_list,
                deduplicate=True,
            )
            if is_new:
                created.append(_image_view(row))
            else:
                duplicates += 1
        audit(db, user, f'上传 {len(created)} 张图片至知识库「{dest["category_path"]}」', dest['category_id'])
        db.commit()
        return {'items': created, 'uploaded': len(created), 'duplicates': duplicates}

    @app.patch('/api/knowledge/images/{image_id}')
    def update_kb_image(image_id: str, data: KbImageUpdateInput, user=Depends(current), db=Depends(get_db)):
        row = db.get(Record, image_id)
        if not live_record(row, KB_IMAGE_KIND):
            raise HTTPException(404, '图库图片不存在')
        require_record(db, user, row, write=True)
        p = dict(row.payload or {})
        if data.title is not None and data.title.strip():
            p['title'] = data.title.strip()[:120]
        if data.category_id is not None and data.category_id.strip():
            dest = image_leaf_for(db, user, data.category_id.strip())
            p['category_id'] = dest['category_id']
            p['category_path'] = dest['category_path']
            if data.media_channel is None:
                p['media_channel'] = bip.CATEGORY_TO_MEDIA_CHANNEL.get(dest['category_id'], p.get('media_channel') or 'boss')
        if data.media_channel is not None and data.media_channel.strip():
            p['media_channel'] = data.media_channel.strip()
        if data.structure_type is not None and data.structure_type.strip():
            p['structure_type'] = data.structure_type.strip()
        if data.tags is not None:
            p['tags'] = [str(t).strip()[:30] for t in data.tags if str(t).strip()][:12]
        row.payload = p
        row.updated_at = now()
        audit(db, user, f'更新知识库图库图片信息：{p.get("title")}', row.id)
        db.commit()
        return _image_view(row)

    @app.delete('/api/knowledge/images/{image_id}')
    def delete_kb_image(image_id: str, user=Depends(current), db=Depends(get_db)):
        row = db.get(Record, image_id)
        if not live_record(row, KB_IMAGE_KIND):
            raise HTTPException(404, '图库图片不存在')
        require_record(db, user, row, write=True)
        path = _kb_image_file_path(app, row)
        old_payload = dict(row.payload or {})
        title = old_payload.get('title') or image_id
        db.delete(row)
        audit(db, user, f'删除知识库图库图片：{title}', image_id)
        db.commit()
        storage = getattr(app.state, 'storage', None)
        if storage is not None:
            storage.delete_file(old_payload, path)
        else:
            path.unlink(missing_ok=True)
        return {'deleted': True, 'id': image_id}

    @app.post('/api/assets/kb-images/{draft_id}/attach')
    def attach_kb_images_to_draft(draft_id: str, data: KbImageAttachInput, user=Depends(current), db=Depends(get_db)):
        draft = _require_draft(db, user, draft_id, write=True, version=data.version)
        assets_dir = app.state.data_dir / 'assets'
        assets_dir.mkdir(parents=True, exist_ok=True)
        storage = getattr(app.state, 'storage', None)
        written: list[tuple[Path, dict[str, Any]]] = []
        created: list[dict[str, Any]] = []
        try:
            sort_order = _next_image_sort_order(db, draft.id, data.version)
            for idx, img_id in enumerate(dict.fromkeys(data.image_ids)):
                kb_row = db.get(Record, img_id)
                if not live_record(kb_row, KB_IMAGE_KIND) or not can_record(db, user, kb_row):
                    raise HTTPException(404, f'图库图片不存在：{img_id}')
                src = _kb_image_file_path(app, kb_row)
                try:
                    raw = storage.read_record_bytes(kb_row.payload, src, db=db) if storage is not None else src.read_bytes()
                except FileNotFoundError:
                    raise HTTPException(404, f'图库图片文件缺失：{img_id}') from None
                kp = kb_row.payload or {}
                if data.target_role in ('cover', 'cover2', 'image'):
                    role = data.target_role
                elif draft.payload.get('skill') in ('original-video-writer', 'viral-rewrite-writer') and idx == 0:
                    role = 'cover'
                else:
                    role = 'image'
                asset_id = uid()
                target = assets_dir / asset_id
                img_mime = kp.get('mime') or 'image/png'
                oss_meta: dict[str, Any] = {}
                if storage is not None:
                    oss_meta = storage.save_bytes(f'assets/{asset_id}', raw, local_path=target, content_type=img_mime, db=db)
                else:
                    target.write_bytes(raw)
                written.append((target, oss_meta))
                ext = kp.get('ext') or 'png'
                fname = f'kb-{img_id[:8]}.{ext}'
                payload = {
                    'draft_id': draft.id,
                    'draft_version': data.version,
                    'type': role,
                    'filename': fname,
                    'mime': img_mime,
                    'bytes': len(raw),
                    'hash': kp.get('sha256') or hashlib.sha256(raw).hexdigest(),
                    'storage_mode': 'server_managed',
                    'source_type': 'kb_image_library',
                    'kb_image_id': kb_row.id,
                    'ratio': kp.get('ratio') or '3:4',
                    'dimensions': [int(kp.get('width') or 0), int(kp.get('height') or 0)],
                    'label': kp.get('title') or fname,
                    **oss_meta,
                }
                if role == 'image':
                    payload['sort_order'] = sort_order
                    sort_order += 1
                db.add(Record(id=asset_id, kind='assets', ip_id=draft.ip_id, owner_id=draft.owner_id, payload=payload))
                created.append({
                    'id': asset_id,
                    'type': role,
                    'filename': fname,
                    'label': payload['label'],
                    'preview_url': f'/api/assets/{asset_id}/preview',
                })
            audit(db, user, f'从知识库存储图库关联 {len(created)} 张图片至稿件', draft.id)
            db.commit()
        except Exception:
            for path, meta in written:
                if storage is not None:
                    storage.delete_file(meta, path)
                else:
                    path.unlink(missing_ok=True)
            raise
        return {'assets': created, 'attached': len(created)}
