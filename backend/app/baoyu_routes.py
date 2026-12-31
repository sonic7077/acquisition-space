"""FastAPI routes for the standalone Baoyu (宝玉) Full-Body Graphic-Post Engine.

Covers ALL three complete graphic-post skills under `skills_upstream/`:
1. `baoyu-xhs-images`: 10 styles × 8 layouts × 3 strategies + Reference Image Chain + page edit/add/delete
2. `baoyu-infographic`: 20 layouts × 17 styles + verbatim structured content + image generation
3. `baoyu-cover-image`: 6 dimensions + optional reference image + image generation
"""
from __future__ import annotations

import hashlib
import logging
from pathlib import Path
import threading
from typing import Any

from fastapi import Depends, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import select

from .baoyu_skill import (
    COVER_ASPECTS,
    INFOGRAPHIC_ASPECTS,
    analyze_xhs_content,
    assemble_baoyu_cover_prompt,
    assemble_infographic_prompt,
    assemble_xhs_page_prompt,
    generate_baoyu_image_bytes,
    get_baoyu_catalog,
    plan_baoyu_infographic,
    prepare_xhs_prompts,
    recommend_baoyu_cover_dimensions,
    _backup_if_exists,
    _slugify,
)
from .db import Record, live_record, now, uid
from .integrations.common import IntegrationError

LOG = logging.getLogger(__name__)
BAOYU_SESSION_KIND = "baoyu_graphic_sessions"


def _session_record_id(draft_id: str, version: int) -> str:
    return f"baoyu-{draft_id}-v{version}"


def _session_dir(app, draft_id: str, version: int) -> Path:
    d = Path(app.state.data_dir) / "baoyu_sessions" / f"{draft_id}_v{version}"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _safe_filename(name: str) -> str:
    clean = Path(str(name or "")).name
    if not clean or clean in (".", "..") or "/" in clean or "\\" in clean:
        raise HTTPException(400, "非法文件名")
    return clean


def _load_or_init_session(db, draft: Record, version: int) -> Record:
    sid = _session_record_id(draft.id, version)
    row = db.get(Record, sid)
    if row and row.kind == BAOYU_SESSION_KIND:
        return row
    ts = now()
    row = Record(
        id=sid,
        kind=BAOYU_SESSION_KIND,
        ip_id=draft.ip_id,
        owner_id=draft.owner_id,
        payload={
            "session_id": sid,
            "draft_id": draft.id,
            "version": version,
            "active_skill": "baoyu-xhs-images",
            "xhs": {
                "status": "idle",
                "progress": 0,
                "stage": "",
                "error": None,
                "analysis": None,
                "analysis_md": "",
                "strategies": [],
                "selected_strategy": "b",
                "style": "notion",
                "layout": "balanced",
                "elements": {"background": "default", "decorations": [], "emphasis": "default"},
                "watermark": "",
                "pages": [],
                "attached_filenames": [],
            },
            "infographic": {
                "status": "idle",
                "progress": 0,
                "stage": "",
                "error": None,
                "plan": None,
                "layout": "bento-grid",
                "style": "craft-handmade",
                "aspect": "portrait",
                "watermark": "",
                "prompt_text": "",
                "result": None,
                "attached_filenames": [],
            },
            "cover": {
                "status": "idle",
                "progress": 0,
                "stage": "",
                "error": None,
                "recommendation": None,
                "dimensions": {
                    "type": "conceptual",
                    "palette": "elegant",
                    "rendering": "flat-vector",
                    "text_level": "title-subtitle",
                    "mood": "balanced",
                    "font": "clean",
                    "aspect": "3:4",
                },
                "title": str((draft.payload or {}).get("title") or ""),
                "subtitle": "",
                "watermark": "",
                "ref_filename": "",
                "prompt_text": "",
                "result": None,
                "attached_filenames": [],
            },
        },
        created_at=ts,
        updated_at=ts,
    )
    db.add(row)
    db.commit()
    return row


def _next_image_sort_order(db, draft_id: str, version: int) -> int:
    max_order = -1
    for a in db.scalars(select(Record).where(Record.kind == "assets")):
        if not live_record(a, "assets"):
            continue
        ap = a.payload or {}
        if ap.get("draft_id") == draft_id and ap.get("draft_version") == version and ap.get("type") == "image":
            max_order = max(max_order, int(ap.get("sort_order") or 0))
    return max_order + 1


def register_baoyu_routes(app, get_db, current, row_for, audit):
    def _update_section(session_id: str, section: str, patch: dict[str, Any]) -> None:
        with app.state.Session() as db:
            row = db.get(Record, session_id)
            if not row:
                return
            p = dict(row.payload or {})
            sec = dict(p.get(section) or {})
            sec.update(patch)
            p[section] = sec
            row.payload = p
            row.updated_at = now()
            db.commit()

    @app.get("/api/baoyu/catalog")
    def baoyu_catalog(user=Depends(current)):
        return get_baoyu_catalog(app)

    @app.get("/api/baoyu/drafts/{draft_id}/state")
    def baoyu_draft_state(draft_id: str, version: int | None = None, user=Depends(current), db=Depends(get_db)):
        draft = row_for(db, user, draft_id, "drafts")
        ver = int(version or (draft.payload or {}).get("version") or 1)
        row = _load_or_init_session(db, draft, ver)
        p = dict(row.payload or {})
        cover_sec = dict(p.get("cover") or {})
        if not cover_sec.get("recommendation"):
            cover_sec["recommendation"] = recommend_baoyu_cover_dimensions(
                str((draft.payload or {}).get("title") or ""),
                str((draft.payload or {}).get("body") or ""),
            )
            p["cover"] = cover_sec
        return {
            "session": p,
            "catalog": get_baoyu_catalog(app),
            "draft_title": str((draft.payload or {}).get("title") or ""),
        }

    # --- 1. baoyu-xhs-images ---

    @app.post("/api/baoyu/xhs/{draft_id}/analyze")
    def baoyu_xhs_analyze(draft_id: str, data: dict, user=Depends(current), db=Depends(get_db)):
        draft = row_for(db, user, draft_id, "drafts", write=True)
        dp = draft.payload or {}
        ver = int(data.get("version") or dp.get("version") or 1)
        title = str(data.get("title") or dp.get("title") or "").strip()
        body = str(data.get("body") or dp.get("body") or "")
        if not body.strip():
            raise HTTPException(422, "当前图文贴正文为空，无法执行宝玉内容分析")
        page_count = max(2, min(10, int(data.get("page_count") or 5)))
        audience_hint = str(data.get("audience_hint") or "").strip()
        style_hint = str(data.get("style_hint") or "").strip()

        row = _load_or_init_session(db, draft, ver)
        sdir = _session_dir(app, draft.id, ver) / "xhs"
        result = analyze_xhs_content(
            app,
            sdir,
            title=title,
            body=body,
            page_count=page_count,
            audience_hint=audience_hint,
            style_hint=style_hint,
        )
        rec_strat = result["analysis"].get("recommended_strategy") or "b"
        chosen = next((s for s in result["strategies"] if s["id"] == rec_strat), result["strategies"][0])

        p = dict(row.payload or {})
        xhs = dict(p.get("xhs") or {})
        xhs.update({
            "status": "analyzed",
            "progress": 25,
            "stage": "已完成深度内容分析与 A/B/C 三套大纲策划",
            "error": None,
            "analysis": result["analysis"],
            "analysis_md": result["analysis_md"],
            "strategies": result["strategies"],
            "selected_strategy": chosen["id"],
            "style": chosen["style"],
            "layout": chosen["layout"],
            "pages": chosen["pages"],
        })
        p["active_skill"] = "baoyu-xhs-images"
        p["xhs"] = xhs
        row.payload = p
        row.updated_at = now()
        db.commit()
        return {"session": p}

    @app.post("/api/baoyu/xhs/{draft_id}/generate", status_code=202)
    def baoyu_xhs_generate(draft_id: str, data: dict, user=Depends(current), db=Depends(get_db)):
        draft = row_for(db, user, draft_id, "drafts", write=True)
        dp = draft.payload or {}
        ver = int(data.get("version") or dp.get("version") or 1)
        title = str(data.get("title") or dp.get("title") or "图文干货").strip()
        row = _load_or_init_session(db, draft, ver)
        p = dict(row.payload or {})
        xhs = dict(p.get("xhs") or {})
        if xhs.get("status") in ("queued", "running"):
            return {"session": p}

        pages_in = data.get("pages") if isinstance(data.get("pages"), list) and data["pages"] else xhs.get("pages")
        if not pages_in:
            raise HTTPException(422, "请先执行内容分析生成大纲后再开始出图")

        style = str(data.get("style") or xhs.get("style") or "notion").strip()
        layout = str(data.get("layout") or xhs.get("layout") or "balanced").strip()
        selected_strategy = str(data.get("selected_strategy") or xhs.get("selected_strategy") or "b").strip()
        elements = data.get("elements") if isinstance(data.get("elements"), dict) else (xhs.get("elements") or {})
        watermark = str(data.get("watermark") if "watermark" in data else (xhs.get("watermark") or "")).strip()

        sdir = _session_dir(app, draft.id, ver) / "xhs"
        strat_obj = next((s for s in (xhs.get("strategies") or []) if s.get("id") == selected_strategy), {"id": selected_strategy, "name": selected_strategy})
        prepared_items = prepare_xhs_prompts(
            sdir,
            topic_slug=title,
            strategy=strat_obj,
            pages=pages_in,
            style=style,
            layout=layout,
            elements=elements,
            watermark=watermark,
        )
        sid = row.id
        for item in prepared_items:
            item["status"] = "pending"
            item["preview_url"] = ""
            item["ref_used"] = False

        xhs.update({
            "status": "running",
            "progress": 8,
            "stage": f"已按官方模板落盘 {len(prepared_items)} 份 Prompt，开始按首图参考链逐张生图…",
            "error": None,
            "selected_strategy": selected_strategy,
            "style": style,
            "layout": layout,
            "elements": elements,
            "watermark": watermark,
            "pages": prepared_items,
        })
        p["active_skill"] = "baoyu-xhs-images"
        p["xhs"] = xhs
        row.payload = p
        row.updated_at = now()
        db.commit()

        def _worker():
            items = [dict(it) for it in prepared_items]
            total = len(items)
            anchor_path: Path | None = None
            try:
                for idx, item in enumerate(items):
                    item["status"] = "generating"
                    stage_txt = (
                        f"正在生成第 1/{total} 张（主封面视觉锚点）…"
                        if idx == 0
                        else f"正在生成第 {idx + 1}/{total} 张（已挂载首图参考链 --ref 保持画风一致）…"
                    )
                    _update_section(sid, "xhs", {
                        "status": "running",
                        "progress": int(10 + (idx / max(1, total)) * 82),
                        "stage": stage_txt,
                        "pages": items,
                    })
                    img_bytes, used_ref = generate_baoyu_image_bytes(
                        app,
                        prompt_text=item["prompt_text"],
                        api_size="1024x1536",
                        target_dims=(1080, 1440),
                        ref_image_path=anchor_path if idx > 0 else None,
                        compact_fallback_prompt=f"3:4 小红书知识图卡，风格 {style}，标题：{item['title']}",
                    )
                    out_file = sdir / item["filename"]
                    _backup_if_exists(out_file)
                    out_file.write_bytes(img_bytes)
                    if idx == 0:
                        anchor_path = out_file
                    item["status"] = "ready"
                    item["ref_used"] = bool(used_ref)
                    item["preview_url"] = f"/api/baoyu/sessions/{sid}/file/xhs/{item['filename']}?t={int(out_file.stat().st_mtime)}"
                _update_section(sid, "xhs", {
                    "status": "ready",
                    "progress": 100,
                    "stage": f"已完成全部 {total} 张宝玉图文组图生成，可预览、单页改词重画或勾选关联",
                    "error": None,
                    "pages": items,
                })
            except Exception as exc:
                LOG.warning("baoyu-xhs-images worker failed: %s", exc)
                for it in items:
                    if it.get("status") == "generating":
                        it["status"] = "failed"
                _update_section(sid, "xhs", {
                    "status": "failed",
                    "stage": "生图中断",
                    "error": str(exc),
                    "pages": items,
                })

        threading.Thread(target=_worker, name=f"baoyu-xhs-{sid}", daemon=True).start()
        return {"session": p}

    @app.post("/api/baoyu/xhs/{draft_id}/page-action")
    def baoyu_xhs_page_action(draft_id: str, data: dict, user=Depends(current), db=Depends(get_db)):
        """Official SKILL.md Image Modification workflow: edit (prompt-first regen), add, or delete a single page."""
        draft = row_for(db, user, draft_id, "drafts", write=True)
        dp = draft.payload or {}
        ver = int(data.get("version") or dp.get("version") or 1)
        row = _load_or_init_session(db, draft, ver)
        p = dict(row.payload or {})
        xhs = dict(p.get("xhs") or {})
        pages = [dict(pg) for pg in (xhs.get("pages") or [])]
        action = str(data.get("action") or "").strip().lower()
        sdir = _session_dir(app, draft.id, ver) / "xhs"
        slug = _slugify(str(dp.get("title") or "xhs"), "xhs")

        if action == "delete":
            page_num = int(data.get("page") or 0)
            if page_num < 1 or page_num > len(pages) or len(pages) <= 1:
                raise HTTPException(422, "页码无效或至少需保留 1 张图片")
            removed = pages.pop(page_num - 1)
            for rel in (removed.get("filename"), removed.get("prompt_file")):
                if rel:
                    fp = sdir / rel
                    if fp.is_file():
                        fp.unlink(missing_ok=True)
            # Renumber remaining pages cleanly per SKILL.md
            for idx, pg in enumerate(pages, 1):
                pg["page"] = idx
                pg["role"] = "cover" if idx == 1 else "image"
            xhs["pages"] = pages
            p["xhs"] = xhs
            row.payload = p
            row.updated_at = now()
            db.commit()
            return {"session": p}

        if action == "add":
            position = max(1, min(len(pages) + 1, int(data.get("position") or (len(pages) + 1))))
            new_title = str(data.get("title") or f"补充要点 {position}").strip()
            new_points = [str(x).strip() for x in (data.get("points") or []) if str(x).strip()]
            new_visual = str(data.get("visual") or "与整套组图保持一致风格的信息卡片").strip()
            new_layout = str(data.get("layout") or xhs.get("layout") or "balanced").strip()
            new_type = "cover" if position == 1 else ("ending" if position == len(pages) + 1 else "content")
            new_page = {
                "page": position,
                "type": new_type,
                "title": new_title,
                "subtitle": str(data.get("subtitle") or "").strip(),
                "points": new_points or [new_title],
                "visual": new_visual,
                "layout": new_layout,
            }
            pages.insert(position - 1, new_page)
            for idx, pg in enumerate(pages, 1):
                pg["page"] = idx
                pg["role"] = "cover" if idx == 1 else "image"
            prompt_text = str(data.get("prompt_text") or "").strip() or assemble_xhs_page_prompt(
                new_page,
                total_pages=len(pages),
                style=str(xhs.get("style") or "notion"),
                elements=xhs.get("elements") or {},
                watermark=str(xhs.get("watermark") or ""),
            )
            base_name = f"{position:02d}-{new_type}-{slug}-{uid()[:4]}"
            (sdir / "prompts").mkdir(parents=True, exist_ok=True)
            prompt_rel = f"prompts/{base_name}.md"
            (sdir / prompt_rel).write_text(prompt_text, encoding="utf-8")
            img_name = f"{base_name}.png"
            anchor = (sdir / pages[0]["filename"]) if (position > 1 and pages and pages[0].get("filename")) else None
            try:
                img_bytes, used_ref = generate_baoyu_image_bytes(
                    app,
                    prompt_text=prompt_text,
                    api_size="1024x1536",
                    target_dims=(1080, 1440),
                    ref_image_path=anchor if (anchor and anchor.is_file()) else None,
                    compact_fallback_prompt=f"3:4 小红书知识图卡，标题：{new_title}",
                )
            except IntegrationError as exc:
                raise HTTPException(502, str(exc))
            out_file = sdir / img_name
            out_file.write_bytes(img_bytes)
            new_page.update({
                "prompt_file": prompt_rel,
                "prompt_text": prompt_text,
                "filename": img_name,
                "status": "ready",
                "ref_used": bool(used_ref),
                "ratio": "3:4",
                "dimensions": [1080, 1440],
                "preview_url": f"/api/baoyu/sessions/{row.id}/file/xhs/{img_name}?t={int(out_file.stat().st_mtime)}",
            })
            xhs["pages"] = pages
            xhs["status"] = "ready"
            p["xhs"] = xhs
            row.payload = p
            row.updated_at = now()
            db.commit()
            return {"session": p}

        if action == "edit":
            page_num = int(data.get("page") or 0)
            if page_num < 1 or page_num > len(pages):
                raise HTTPException(422, "页码无效")
            target = pages[page_num - 1]
            # Official SKILL.md rule: ALWAYS update prompt file FIRST before regenerating
            new_prompt = str(data.get("prompt_text") or "").strip()
            if data.get("title"):
                target["title"] = str(data["title"]).strip()
            if isinstance(data.get("points"), list):
                target["points"] = [str(x).strip() for x in data["points"] if str(x).strip()]
            if not new_prompt:
                edit_note = str(data.get("edit_instruction") or "").strip()
                base_p = target.get("prompt_text") or assemble_xhs_page_prompt(
                    target,
                    total_pages=len(pages),
                    style=str(xhs.get("style") or "notion"),
                    elements=xhs.get("elements") or {},
                    watermark=str(xhs.get("watermark") or ""),
                )
                new_prompt = f"{base_p}\n\n## Revision Request\n{edit_note}\n" if edit_note else base_p
            prompt_rel = target.get("prompt_file") or f"prompts/{page_num:02d}-{target.get('type', 'content')}-{slug}.md"
            (sdir / "prompts").mkdir(parents=True, exist_ok=True)
            p_file = sdir / prompt_rel
            _backup_if_exists(p_file)
            p_file.write_text(new_prompt, encoding="utf-8")
            target["prompt_file"] = prompt_rel
            target["prompt_text"] = new_prompt

            img_name = target.get("filename") or f"{page_num:02d}-{target.get('type', 'content')}-{slug}.png"
            anchor = (sdir / pages[0]["filename"]) if (page_num > 1 and pages[0].get("filename")) else None
            try:
                img_bytes, used_ref = generate_baoyu_image_bytes(
                    app,
                    prompt_text=new_prompt,
                    api_size="1024x1536",
                    target_dims=(1080, 1440),
                    ref_image_path=anchor if (anchor and anchor.is_file()) else None,
                    compact_fallback_prompt=f"3:4 小红书知识图卡，标题：{target.get('title', '')}",
                )
            except IntegrationError as exc:
                raise HTTPException(502, str(exc))
            out_file = sdir / img_name
            _backup_if_exists(out_file)
            out_file.write_bytes(img_bytes)
            target.update({
                "filename": img_name,
                "status": "ready",
                "ref_used": bool(used_ref),
                "preview_url": f"/api/baoyu/sessions/{row.id}/file/xhs/{img_name}?t={int(out_file.stat().st_mtime)}",
            })
            xhs["pages"] = pages
            xhs["status"] = "ready"
            p["xhs"] = xhs
            row.payload = p
            row.updated_at = now()
            db.commit()
            return {"session": p}

        raise HTTPException(422, f"不支持的单页操作：{action}")

    # --- 2. baoyu-infographic ---

    @app.post("/api/baoyu/infographic/{draft_id}/plan")
    def baoyu_infographic_plan(draft_id: str, data: dict, user=Depends(current), db=Depends(get_db)):
        draft = row_for(db, user, draft_id, "drafts", write=True)
        dp = draft.payload or {}
        ver = int(data.get("version") or dp.get("version") or 1)
        title = str(data.get("title") or dp.get("title") or "").strip()
        body = str(data.get("body") or dp.get("body") or "")
        if not body.strip():
            raise HTTPException(422, "当前稿件正文为空，无法规划信息图")
        row = _load_or_init_session(db, draft, ver)
        sdir = _session_dir(app, draft.id, ver) / "infographic"
        plan = plan_baoyu_infographic(app, sdir, title=title, body=body)
        top_rec = (plan.get("recommendations") or [{}])[0]

        p = dict(row.payload or {})
        inf = dict(p.get("infographic") or {})
        inf.update({
            "status": "planned",
            "progress": 30,
            "stage": "已逐字提取原文数据并推荐 20×17 最佳布局风格组合",
            "error": None,
            "plan": plan,
            "layout": top_rec.get("layout") or inf.get("layout") or "bento-grid",
            "style": top_rec.get("style") or inf.get("style") or "craft-handmade",
        })
        p["active_skill"] = "baoyu-infographic"
        p["infographic"] = inf
        row.payload = p
        row.updated_at = now()
        db.commit()
        return {"session": p}

    @app.post("/api/baoyu/infographic/{draft_id}/generate", status_code=202)
    def baoyu_infographic_generate(draft_id: str, data: dict, user=Depends(current), db=Depends(get_db)):
        draft = row_for(db, user, draft_id, "drafts", write=True)
        dp = draft.payload or {}
        ver = int(data.get("version") or dp.get("version") or 1)
        title = str(data.get("title") or dp.get("title") or "信息图").strip()
        body = str(data.get("body") or dp.get("body") or "")
        row = _load_or_init_session(db, draft, ver)
        p = dict(row.payload or {})
        inf = dict(p.get("infographic") or {})
        if inf.get("status") in ("queued", "running"):
            return {"session": p}

        layout = str(data.get("layout") or inf.get("layout") or "bento-grid").strip()
        style = str(data.get("style") or inf.get("style") or "craft-handmade").strip()
        aspect = str(data.get("aspect") or inf.get("aspect") or "portrait").strip()
        watermark = str(data.get("watermark") if "watermark" in data else (inf.get("watermark") or "")).strip()
        structured_md = str(
            data.get("structured_content_md")
            or (inf.get("plan") or {}).get("structured_content_md")
            or f"# {title}\n\n{body}"
        )
        sdir = _session_dir(app, draft.id, ver) / "infographic"
        prompt_text, aspect_spec = assemble_infographic_prompt(
            sdir,
            title=title,
            structured_content_md=structured_md,
            layout=layout,
            style=style,
            aspect=aspect,
            watermark=watermark,
        )
        sid = row.id
        inf.update({
            "status": "running",
            "progress": 20,
            "stage": f"已落盘 prompts/infographic.md（{layout} × {style}），正在调用图像模型生成高清信息图…",
            "error": None,
            "layout": layout,
            "style": style,
            "aspect": aspect,
            "watermark": watermark,
            "prompt_text": prompt_text,
        })
        p["active_skill"] = "baoyu-infographic"
        p["infographic"] = inf
        row.payload = p
        row.updated_at = now()
        db.commit()

        def _worker():
            try:
                dims = tuple(aspect_spec["dims"])
                img_bytes, _ = generate_baoyu_image_bytes(
                    app,
                    prompt_text=prompt_text,
                    api_size=aspect_spec["api_size"],
                    target_dims=(int(dims[0]), int(dims[1])),
                    compact_fallback_prompt=f"专业中文信息图，布局 {layout}，风格 {style}，主题：{title}",
                )
                out_file = sdir / "infographic.png"
                _backup_if_exists(out_file)
                out_file.write_bytes(img_bytes)
                _update_section(sid, "infographic", {
                    "status": "ready",
                    "progress": 100,
                    "stage": "高清信息图生成完成",
                    "error": None,
                    "result": {
                        "filename": "infographic.png",
                        "ratio": aspect_spec["ratio"],
                        "dimensions": list(aspect_spec["dims"]),
                        "label": f"宝玉信息图（{layout} × {style}）",
                        "preview_url": f"/api/baoyu/sessions/{sid}/file/infographic/infographic.png?t={int(out_file.stat().st_mtime)}",
                    },
                })
            except Exception as exc:
                LOG.warning("baoyu-infographic worker failed: %s", exc)
                _update_section(sid, "infographic", {
                    "status": "failed",
                    "stage": "信息图生成失败",
                    "error": str(exc),
                })

        threading.Thread(target=_worker, name=f"baoyu-info-{sid}", daemon=True).start()
        return {"session": p}

    # --- 3. baoyu-cover-image ---

    @app.post("/api/baoyu/cover/{draft_id}/reference")
    async def baoyu_cover_upload_ref(draft_id: str, file: UploadFile = File(...), version: int | None = None, user=Depends(current), db=Depends(get_db)):
        draft = row_for(db, user, draft_id, "drafts", write=True)
        ver = int(version or (draft.payload or {}).get("version") or 1)
        row = _load_or_init_session(db, draft, ver)
        raw = await file.read()
        if not raw or len(raw) > 15 * 1024 * 1024:
            raise HTTPException(422, "请上传 15MB 以内的参考图片")
        ext = Path(file.filename or "ref.png").suffix.lower()
        if ext not in (".png", ".jpg", ".jpeg", ".webp"):
            ext = ".png"
        sdir = _session_dir(app, draft.id, ver) / "cover" / "refs"
        sdir.mkdir(parents=True, exist_ok=True)
        fname = f"ref-01-style{ext}"
        (sdir / fname).write_bytes(raw)
        p = dict(row.payload or {})
        cov = dict(p.get("cover") or {})
        cov["ref_filename"] = fname
        p["cover"] = cov
        row.payload = p
        row.updated_at = now()
        db.commit()
        return {"ref_filename": fname, "preview_url": f"/api/baoyu/sessions/{row.id}/file/cover_ref/{fname}"}

    @app.post("/api/baoyu/cover/{draft_id}/generate", status_code=202)
    def baoyu_cover_generate(draft_id: str, data: dict, user=Depends(current), db=Depends(get_db)):
        draft = row_for(db, user, draft_id, "drafts", write=True)
        dp = draft.payload or {}
        ver = int(data.get("version") or dp.get("version") or 1)
        title = str(data.get("title") or dp.get("title") or "精选封面").strip()
        subtitle = str(data.get("subtitle") or "").strip()
        body = str(data.get("body") or dp.get("body") or "")
        row = _load_or_init_session(db, draft, ver)
        p = dict(row.payload or {})
        cov = dict(p.get("cover") or {})
        if cov.get("status") in ("queued", "running"):
            return {"session": p}

        dims_in = data.get("dimensions") if isinstance(data.get("dimensions"), dict) else {}
        rec = recommend_baoyu_cover_dimensions(title, body)
        dims = {
            "type": str(dims_in.get("type") or rec["type"]),
            "palette": str(dims_in.get("palette") or rec["palette"]),
            "rendering": str(dims_in.get("rendering") or rec["rendering"]),
            "text_level": str(dims_in.get("text_level") or rec["text_level"]),
            "mood": str(dims_in.get("mood") or rec["mood"]),
            "font": str(dims_in.get("font") or rec["font"]),
            "aspect": str(dims_in.get("aspect") or rec["aspect"]),
        }
        watermark = str(data.get("watermark") if "watermark" in data else (cov.get("watermark") or "")).strip()
        ref_filename = str(data.get("ref_filename") if "ref_filename" in data else (cov.get("ref_filename") or "")).strip()
        sdir = _session_dir(app, draft.id, ver) / "cover"
        prompt_text, aspect_spec = assemble_baoyu_cover_prompt(
            sdir,
            title=title,
            subtitle=subtitle,
            body=body,
            cover_type=dims["type"],
            palette=dims["palette"],
            rendering=dims["rendering"],
            text_level=dims["text_level"],
            mood=dims["mood"],
            font=dims["font"],
            aspect=dims["aspect"],
            watermark=watermark,
            ref_filename=ref_filename,
        )
        sid = row.id
        cov.update({
            "status": "running",
            "progress": 20,
            "stage": f"已落盘 prompts/cover.md（{dims['type']} × {dims['palette']} × {dims['rendering']}），正在生图…",
            "error": None,
            "recommendation": rec,
            "dimensions": dims,
            "title": title,
            "subtitle": subtitle,
            "watermark": watermark,
            "ref_filename": ref_filename,
            "prompt_text": prompt_text,
        })
        p["active_skill"] = "baoyu-cover-image"
        p["cover"] = cov
        row.payload = p
        row.updated_at = now()
        db.commit()

        ref_path = (sdir / "refs" / ref_filename) if ref_filename else None

        def _worker():
            try:
                td = tuple(aspect_spec["dims"])
                img_bytes, _ = generate_baoyu_image_bytes(
                    app,
                    prompt_text=prompt_text,
                    api_size=aspect_spec["api_size"],
                    target_dims=(int(td[0]), int(td[1])),
                    ref_image_path=ref_path if (ref_path and ref_path.is_file()) else None,
                    compact_fallback_prompt=f"{aspect_spec['id']} 中文封面，标题：{title}",
                )
                out_file = sdir / "cover.png"
                _backup_if_exists(out_file)
                out_file.write_bytes(img_bytes)
                _update_section(sid, "cover", {
                    "status": "ready",
                    "progress": 100,
                    "stage": "六维高清封面生成完成",
                    "error": None,
                    "result": {
                        "filename": "cover.png",
                        "ratio": aspect_spec["id"],
                        "dimensions": list(aspect_spec["dims"]),
                        "label": f"宝玉六维封面（{dims['type']} · {dims['palette']}）",
                        "preview_url": f"/api/baoyu/sessions/{sid}/file/cover/cover.png?t={int(out_file.stat().st_mtime)}",
                    },
                })
            except Exception as exc:
                LOG.warning("baoyu-cover-image worker failed: %s", exc)
                _update_section(sid, "cover", {
                    "status": "failed",
                    "stage": "封面生成失败",
                    "error": str(exc),
                })

        threading.Thread(target=_worker, name=f"baoyu-cover-{sid}", daemon=True).start()
        return {"session": p}

    # --- File Preview & Attach to Draft Assets ---

    @app.get("/api/baoyu/sessions/{session_id}/file/{bucket}/{filename}")
    def baoyu_session_file(session_id: str, bucket: str, filename: str, user=Depends(current), db=Depends(get_db)):
        row = db.get(Record, session_id)
        if not row or row.kind != BAOYU_SESSION_KIND:
            raise HTTPException(404, "宝玉图文会话不存在")
        p = row.payload or {}
        row_for(db, user, p["draft_id"], "drafts")
        clean_name = _safe_filename(filename)
        base = _session_dir(app, p["draft_id"], int(p.get("version") or 1))
        sub_map = {
            "xhs": base / "xhs",
            "infographic": base / "infographic",
            "cover": base / "cover",
            "cover_ref": base / "cover" / "refs",
        }
        target_dir = sub_map.get(bucket)
        if target_dir is None:
            raise HTTPException(400, "无效的文件分组")
        fp = target_dir / clean_name
        if not fp.is_file():
            raise HTTPException(404, "预览图片不存在")
        media_type = "image/jpeg" if fp.suffix.lower() in (".jpg", ".jpeg") else ("image/webp" if fp.suffix.lower() == ".webp" else "image/png")
        return FileResponse(fp, media_type=media_type)

    @app.post("/api/baoyu/sessions/{session_id}/attach")
    def baoyu_attach_images(session_id: str, data: dict, user=Depends(current), db=Depends(get_db)):
        row = db.get(Record, session_id)
        if not row or row.kind != BAOYU_SESSION_KIND:
            raise HTTPException(404, "宝玉图文会话不存在")
        p = dict(row.payload or {})
        draft = row_for(db, user, p["draft_id"], "drafts", write=True)
        ver = int(p.get("version") or 1)
        bucket = str(data.get("bucket") or "xhs").strip()
        if bucket not in ("xhs", "infographic", "cover"):
            raise HTTPException(422, "无效的技能来源")
        raw_files = data.get("filenames")
        if not isinstance(raw_files, list) or not raw_files:
            raise HTTPException(422, "请至少勾选 1 张要关联的图片")
        role_override = str(data.get("role") or "auto").strip()

        base = _session_dir(app, draft.id, ver) / bucket
        assets_dir = Path(app.state.data_dir) / "assets"
        assets_dir.mkdir(parents=True, exist_ok=True)
        storage = getattr(app.state, "storage", None)

        sec = dict(p.get(bucket) or {})
        meta_by_name: dict[str, dict[str, Any]] = {}
        if bucket == "xhs":
            for pg in sec.get("pages") or []:
                if pg.get("filename"):
                    meta_by_name[pg["filename"]] = {
                        "role": "cover" if pg.get("page") == 1 else "image",
                        "ratio": pg.get("ratio") or "3:4",
                        "dimensions": pg.get("dimensions") or [1080, 1440],
                        "label": f"P{pg.get('page', 1)} · {pg.get('title', pg['filename'])}",
                    }
        else:
            res_item = sec.get("result") or {}
            if res_item.get("filename"):
                meta_by_name[res_item["filename"]] = {
                    "role": "cover" if bucket == "cover" else "image",
                    "ratio": res_item.get("ratio") or "3:4",
                    "dimensions": res_item.get("dimensions") or [1080, 1440],
                    "label": res_item.get("label") or res_item["filename"],
                }

        written: list[tuple[Path, dict]] = []
        created: list[dict[str, Any]] = []
        try:
            sort_order = _next_image_sort_order(db, draft.id, ver)
            for fname_raw in list(dict.fromkeys(str(x) for x in raw_files)):
                fname = _safe_filename(fname_raw)
                src = base / fname
                if not src.is_file():
                    raise HTTPException(409, f"找不到生成的图片文件：{fname}")
                raw = src.read_bytes()
                meta = meta_by_name.get(fname, {"role": "image", "ratio": "3:4", "dimensions": [1080, 1440], "label": fname})
                role = role_override if role_override in ("cover", "cover2", "image") else meta["role"]
                asset_id = uid()
                target = assets_dir / asset_id
                oss_meta: dict[str, Any] = {}
                if storage is not None:
                    oss_meta = storage.save_bytes(f"assets/{asset_id}", raw, local_path=target, content_type="image/png", db=db)
                else:
                    target.write_bytes(raw)
                written.append((target, oss_meta))
                payload = {
                    "draft_id": draft.id,
                    "draft_version": ver,
                    "type": role,
                    "filename": fname,
                    "mime": "image/png",
                    "bytes": len(raw),
                    "hash": hashlib.sha256(raw).hexdigest(),
                    "storage_mode": "server_managed",
                    "source_type": f"baoyu_{bucket}",
                    "ratio": meta["ratio"],
                    "dimensions": meta["dimensions"],
                    "label": meta["label"],
                    **oss_meta,
                }
                if role == "image":
                    payload["sort_order"] = sort_order
                    sort_order += 1
                db.add(Record(id=asset_id, kind="assets", ip_id=draft.ip_id, owner_id=draft.owner_id, payload=payload))
                created.append({
                    "id": asset_id,
                    "type": role,
                    "filename": fname,
                    "label": meta["label"],
                    "ratio": meta["ratio"],
                    "dimensions": meta["dimensions"],
                    "preview_url": f"/api/assets/{asset_id}/preview",
                })
            attached_names = list(dict.fromkeys([*(sec.get("attached_filenames") or []), *[_safe_filename(str(x)) for x in raw_files]]))
            sec["attached_filenames"] = attached_names
            p[bucket] = sec
            row.payload = p
            row.updated_at = now()
            audit(db, user, f"通过宝玉图文完全体关联 {len(created)} 张图片到图文贴稿件", draft.id)
            db.commit()
        except Exception:
            for path, meta in written:
                if storage is not None:
                    storage.delete_file(meta, path)
                else:
                    path.unlink(missing_ok=True)
            raise
        return {"assets": created, "session": p}
