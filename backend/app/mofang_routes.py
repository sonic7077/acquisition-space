"""FastAPI routes for the standalone 42-魔方排版 (mofang) full-body WeChat skill."""
from __future__ import annotations

from typing import Any

from fastapi import Depends, File, HTTPException, UploadFile
from sqlalchemy import select

from .db import Record, live_record, now
from .mofang_skill import (
    COMPONENT_CATALOG,
    DEFAULT_THEME_ID,
    analyze_reference_with_mofang,
    complete_palette,
    derive_palette_from_brand,
    edit_mofang_html_locally,
    extract_palette_from_image_bytes,
    generate_mofang_html,
    list_official_and_custom_themes,
    palette_from_description,
    recommend_themes_for_content,
    sanitize_wechat_html,
    save_custom_theme,
)


def register_mofang_routes(app, get_db, current, row_for, schedule_images, audit):
    @app.get("/api/mofang/themes")
    def mofang_themes(draft_id: str | None = None, user=Depends(current), db=Depends(get_db)):
        themes = list_official_and_custom_themes(app.state.data_dir)
        rec_info: dict[str, Any] = {"domain": "", "recommendations": []}
        if draft_id:
            draft = row_for(db, user, draft_id, "drafts")
            rec_info = recommend_themes_for_content(
                str((draft.payload or {}).get("title") or ""),
                str((draft.payload or {}).get("body") or ""),
                data_dir=app.state.data_dir,
            )
        return {
            "skill": "42-mofang",
            "default_theme_id": DEFAULT_THEME_ID,
            "total": len(themes),
            "themes": themes,
            "recommendation": rec_info,
            "component_catalog": COMPONENT_CATALOG,
        }

    @app.post("/api/mofang/themes")
    def mofang_save_theme(data: dict, user=Depends(current), db=Depends(get_db)):
        name = str(data.get("name") or "").strip()
        display = str(data.get("display") or name).strip()
        palette = data.get("palette")
        if not display:
            raise HTTPException(422, "请填写自定义主题名称")
        if not isinstance(palette, dict) or not palette.get("primary"):
            raise HTTPException(422, "请提供包含主色（primary）的色板")
        saved = save_custom_theme(
            app.state.data_dir,
            name=name or display,
            display=display,
            palette=palette,
        )
        audit(db, user, f"保存 42-魔方自定义主题：{saved['name']}", saved["id"])
        db.commit()
        return {"theme": saved}

    @app.get("/api/mofang/drafts/{draft_id}")
    def mofang_draft_state(draft_id: str, user=Depends(current), db=Depends(get_db)):
        draft = row_for(db, user, draft_id, "drafts")
        p = draft.payload or {}
        title = str(p.get("title") or "")
        body = str(p.get("body") or "")
        imgs = schedule_images(db, user, draft)
        image_list = [
            {
                "id": img.id,
                "filename": str((img.payload or {}).get("filename") or img.id),
                "preview_url": f"/api/assets/{img.id}/preview",
            }
            for img in imgs
            if (img.payload or {}).get("storage_mode", "server") != "local_path"
        ]
        saved = p.get("wechat_layout") if isinstance(p.get("wechat_layout"), dict) else None
        if saved and saved.get("engine") != "mofang_full":
            saved = None
        return {
            "draft_id": draft.id,
            "version": int(p.get("version") or 1),
            "title": title,
            "body_length": len(body),
            "images": image_list,
            "recommendation": recommend_themes_for_content(title, body, data_dir=app.state.data_dir),
            "saved_layout": saved,
        }

    @app.post("/api/mofang/skeleton")
    def mofang_extract_skeleton(data: dict, user=Depends(current)):
        url = str(data.get("url") or "").strip()
        html_source = str(data.get("html") or "").strip()
        if not url and not html_source:
            raise HTTPException(422, "请输入参考公众号文章 URL 或粘贴网页 HTML 源码")
        try:
            return analyze_reference_with_mofang(url=url, html_source=html_source)
        except ValueError as exc:
            raise HTTPException(422, str(exc))
        except Exception as exc:
            raise HTTPException(502, f"抓取或解析参考文章失败：{exc}")

    @app.post("/api/mofang/palette/derive")
    def mofang_derive_palette(data: dict, user=Depends(current)):
        primary = str(data.get("primary") or "").strip()
        if not primary:
            raise HTTPException(422, "请填写主色 HEX 色号（例如 #b8623a）")
        return {
            "palette": derive_palette_from_brand(
                primary,
                text_hex=str(data.get("text_main") or "").strip() or None,
                bg_hex=str(data.get("bg_main") or "").strip() or None,
            )
        }

    @app.post("/api/mofang/palette/from-image")
    async def mofang_palette_from_image(file: UploadFile = File(...), user=Depends(current)):
        raw = await file.read()
        try:
            return extract_palette_from_image_bytes(raw)
        except ValueError as exc:
            raise HTTPException(422, str(exc))

    @app.post("/api/mofang/palette/from-description")
    def mofang_palette_from_desc(data: dict, user=Depends(current)):
        desc = str(data.get("description") or "").strip()
        try:
            return palette_from_description(app, desc)
        except ValueError as exc:
            raise HTTPException(422, str(exc))

    @app.post("/api/mofang/generate")
    def mofang_generate(data: dict, user=Depends(current), db=Depends(get_db)):
        draft_id = str(data.get("draft_id") or "").strip()
        save_to_draft = bool(data.get("save_to_draft", False))
        draft = None
        title = str(data.get("title") or "").strip()
        body = str(data.get("body") or "")
        image_urls: list[str] = [u for u in (data.get("image_urls") or []) if isinstance(u, str)]

        if draft_id:
            draft = row_for(db, user, draft_id, "drafts", write=save_to_draft)
            dp = draft.payload or {}
            if not title:
                title = str(dp.get("title") or "")
            if not body:
                body = str(dp.get("body") or "")
            if not image_urls:
                imgs = schedule_images(db, user, draft)
                image_urls = [
                    f"/api/assets/{img.id}/preview"
                    for img in imgs
                    if (img.payload or {}).get("storage_mode", "server") != "local_path"
                ]

        if not body.strip():
            raise HTTPException(422, "当前稿件正文为空，无法执行 42-魔方排版")

        theme_id = str(data.get("theme_id") or DEFAULT_THEME_ID).strip()
        palette = data.get("palette") if isinstance(data.get("palette"), dict) else None
        palette_mode = str(data.get("palette_mode") or "theme").strip()
        skeleton = data.get("skeleton") if isinstance(data.get("skeleton"), list) else None
        strategy = "replicate" if str(data.get("strategy") or "").strip() == "replicate" else "template"
        ref_html = str(data.get("reference_body_html") or "")
        ref_url = str(data.get("reference_url") or "").strip()
        ref_title = str(data.get("reference_title") or "").strip()
        explicit_html = str(data.get("html") or "").strip()

        if explicit_html:
            safe_html = sanitize_wechat_html(explicit_html)
            pal_clean = complete_palette(palette)
            result = {
                "html": safe_html,
                "strategy": strategy,
                "theme_id": theme_id,
                "theme_name": str(data.get("theme_name") or theme_id),
                "palette": pal_clean,
                "blocks": data.get("blocks") if isinstance(data.get("blocks"), list) else [],
                "component_count": len(data.get("blocks") or []),
            }
        else:
            result = generate_mofang_html(
                app,
                title=title,
                body=body,
                palette=palette,
                theme_id=theme_id,
                skeleton=skeleton,
                strategy=strategy,
                reference_body_html=ref_html,
                image_urls=image_urls,
                data_dir=app.state.data_dir,
            )

        layout_payload = {
            "engine": "mofang_full",
            "article_type": "news",
            "strategy": result["strategy"],
            "theme_id": result["theme_id"],
            "theme_name": result["theme_name"],
            "palette_mode": palette_mode,
            "palette": result["palette"],
            "skeleton": (skeleton or [])[:60],
            "reference_url": ref_url,
            "reference_title": ref_title,
            "html": result["html"],
            "blocks": result["blocks"],
            "updated_at": now(),
        }

        if save_to_draft and draft is not None:
            p = dict(draft.payload or {})
            prev = p.get("wechat_layout") if isinstance(p.get("wechat_layout"), dict) else {}
            p["wechat_layout"] = layout_payload
            draft.payload = p
            draft.updated_at = now()
            if prev.get("html") and prev.get("html") != layout_payload["html"]:
                try:
                    from .customer_corrections import record_customer_correction

                    record_customer_correction(
                        db,
                        user,
                        module="wechat_layout",
                        skill_id="42-mofang",
                        skill_name="42-魔方排版（完全体）",
                        target_id=draft.id,
                        target_title=title or "公众号稿件",
                        target_page="assets",
                        action_label="更新 42-魔方排版方案",
                        summary=f"42-魔方排版（策略：{layout_payload['strategy']}，主题：{layout_payload['theme_name']}）",
                        changes=[{"field": "公众号排版主题", "before": str(prev.get("theme_name") or ""), "after": layout_payload["theme_name"]}],
                        ip_id=draft.ip_id,
                    )
                except Exception:
                    pass
            audit(db, user, f"保存 42-魔方完全体公众号排版（{layout_payload['theme_name']}）", draft.id)
            db.commit()

        return {
            **result,
            "saved": bool(save_to_draft and draft is not None),
            "layout": layout_payload,
        }

    @app.post("/api/mofang/edit")
    def mofang_local_edit(data: dict, user=Depends(current)):
        current_html = str(data.get("html") or "")
        instruction = str(data.get("instruction") or "").strip()
        palette = data.get("palette") if isinstance(data.get("palette"), dict) else {}
        block_index = data.get("block_index")
        keyword = str(data.get("keyword") or "").strip()
        try:
            b_idx = int(block_index) if block_index not in (None, "", 0) else None
        except (TypeError, ValueError):
            b_idx = None
        try:
            return edit_mofang_html_locally(
                app,
                current_html=current_html,
                instruction=instruction,
                palette=palette,
                block_index=b_idx,
                keyword=keyword,
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc))
        except RuntimeError as exc:
            raise HTTPException(502, str(exc))
