"""Unified Media Studio Version Tree & Dual-Channel (0-AI Visual Restyle vs On-Demand AI Semantic) Engine.

Serves BOTH Short Video (`PixelMediaPanel`) and Social Image Cards (`SocialCardPanel`) through ONE
unified backend model (`draft_media_tree_nodes`), ONE local-first / server-fallback execution bridge,
and ONE personal brand-visual preference store (`user_brand_visual`).
"""
from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import logging
import mimetypes
from pathlib import Path
import re
import shutil
import sys
import threading
import time
from typing import Any

from fastapi import Depends, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified

from ..db import AgentCommand, ExecutorNode, Record, User, live_record, now, uid
from .demos import ensure_default_demos, ensure_skill_demos_covers, get_skill_demos, upsert_manual_demo
from .overlays import (
    CUSTOMER_SKILL_KIND,
    empty_overlay,
    list_visible_customer_skills,
    merge_overlays,
    parse_feedback_to_overlay_delta,
    sanitize_overlay,
)
from .packs import load_pack_catalog
from .render_profiles import (
    PLATFORM_EXPORT_PRESETS,
    PLATFORM_PRESETS_BY_ID,
    resolve_render_spec,
)
from .service import (
    JOB_KIND,
    _resolve_model_config,
    enqueue_agent_workshop_command,
    list_workshop_nodes,
    resolve_any_workshop_skill,
    serialize_workshop_node,
    sync_workshop_job,
)
from .skills import (
    CARD_THEMES,
    PILOT_SKILLS,
    VIDEO_THEMES,
    _split_into_cards,
    audit_execution_plan,
    resolve_effective_card_theme,
    resolve_effective_video_theme,
)
from .studio import list_studio_skills
from .style_tokens import (
    BRAND_COLOR_PRESETS,
    LAYOUT_ARCHETYPES,
    analyze_and_store_style_reference,
    derive_semantic_palette,
    load_style_reference_profile,
    normalize_hex_color,
)

LOG = logging.getLogger("acquisition.local_workshop.media_tree")

TREE_NODE_KIND = "draft_media_tree_nodes"
BRAND_VISUAL_KIND = "user_brand_visual"
EXCLUDED_MAIN_SKILL_IDS = frozenset({"workshop-style-clone-local"})

PRESET_TO_SCHEDULE_PLATFORM: dict[str, str] = {
    "xhs_cards_3x4": "小红书",
    "xhs_video_1080p": "小红书",
    "wechat_mp_cover": "公众号",
    "moments_square_1x1": "朋友圈",
    "douyin_portrait_1080p": "抖音",
    "channels_portrait_1080p": "视频号",
    "channels_landscape_1080p": "视频号",
    "hd_720p_fast": "抖音",
}

DRAFT_SKILL_DEFAULT_PRESET: dict[tuple[str, str], str] = {
    ("tietu-writer", "card"): "xhs_cards_3x4",
    ("gzh-writer", "card"): "wechat_mp_cover",
    ("moments-writer", "card"): "moments_square_1x1",
    ("original-video-writer", "video"): "douyin_portrait_1080p",
    ("douyin-writer", "video"): "douyin_portrait_1080p",
    ("video-writer", "video"): "channels_portrait_1080p",
    ("shipinhao-writer", "video"): "channels_portrait_1080p",
    ("xhs-video-writer", "video"): "xhs_video_1080p",
}

_SEMANTIC_FEEDBACK_RE = re.compile(
    r"(改写|重写|换词|文案|标题|金句|口播|语气|口语|精简|删减|缩成|改成\d+页|变成\d+页|加一页|增加要点|补全|更犀利|更温和|更通俗|专业一点|突出|强调|去掉第|删掉第|重写开头|改开头|改结尾|分镜|台词|\d+(?:\.\d+)?\s*秒附近|修改意见|时间点)"
)
_TIMESTAMP_COMMENT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*秒附近修改意见\s*[:：]\s*([^\n]+)")
_VISUAL_FEEDBACK_RE = re.compile(
    r"(颜色|主色|配色|色调|底色|深色|暗色|暗黑|浅色|亮色|白底|黑底|森绿|绿|蓝|靛蓝|朱红|红|鎏金|金|橙|紫|玫瑰|字号|字体|放大|缩小|更大|更小|版式|留白|杂志|网格|商务|安全区|抖音|小红书|视频号|横屏|竖屏|时长|停留|节奏|风格|换肤|吸色)"
)

_CACHED_SKILL_RUNTIME: Any = None


def _get_server_skill_runtime() -> Any:
    """Load executor/skill_runtime.py cleanly for zero-downtime server-side fallback rendering."""
    global _CACHED_SKILL_RUNTIME
    if _CACHED_SKILL_RUNTIME is not None:
        return _CACHED_SKILL_RUNTIME
    sr_path = Path(__file__).resolve().parents[3] / "executor" / "skill_runtime.py"
    if not sr_path.is_file():
        raise RuntimeError(f"找不到本机/回退渲染引擎: {sr_path}")
    spec = importlib.util.spec_from_file_location("acq_server_skill_runtime", str(sr_path))
    if spec is None or spec.loader is None:
        raise RuntimeError("无法加载 skill_runtime 模块")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["acq_server_skill_runtime"] = mod
    spec.loader.exec_module(mod)
    _CACHED_SKILL_RUNTIME = mod
    return mod


def _ensure_draft_access(db, user: User, draft_id: str) -> Record:
    row = db.get(Record, draft_id)
    if not row or row.kind != "drafts" or not live_record(row, "drafts"):
        raise HTTPException(404, "对应稿件不存在或已删除")
    if user.role != "admin" and row.owner_id and row.owner_id != user.id:
        # Allow team/visible drafts if same IP or shared, otherwise forbid other users' private drafts
        if not row.ip_id:
            raise HTTPException(403, "无权访问该稿件")
    return row


def _ensure_tree_node_access(db, user: User, node_id: str) -> Record:
    row = db.get(Record, node_id)
    if not row or row.kind != TREE_NODE_KIND:
        raise HTTPException(404, "小样版本节点不存在")
    if user.role != "admin" and row.owner_id != user.id:
        draft_id = str((row.payload or {}).get("draft_id") or "")
        if draft_id:
            _ensure_draft_access(db, user, draft_id)
        else:
            raise HTTPException(403, "无权访问他人媒体制作节点")
    return row


def _brand_visual_record_id(user_id: str) -> str:
    return f"brand-visual-{user_id}"


def get_user_brand_visual(db, user: User) -> dict[str, Any]:
    """Read personal brand visual defaults (available to ALL roles including admin)."""
    rec = db.get(Record, _brand_visual_record_id(user.id))
    raw = dict(rec.payload or {}) if rec and rec.kind == BRAND_VISUAL_KIND else {}
    primary = normalize_hex_color(raw.get("primary_color")) or "#226448"
    surface_mode = str(raw.get("surface_mode") or "light").strip().lower()
    if surface_mode not in ("light", "dark", "auto"):
        surface_mode = "light"
    layout_archetype = str(raw.get("layout_archetype") or "editorial_framed").strip()
    if layout_archetype not in LAYOUT_ARCHETYPES:
        layout_archetype = "editorial_framed"
    enabled = bool(raw.get("enabled", True))
    palette = derive_semantic_palette(primary, tone_mode=surface_mode)
    return {
        "user_id": user.id,
        "scope": "personal",
        "enabled": enabled,
        "primary_color": primary,
        "surface_mode": surface_mode,
        "layout_archetype": layout_archetype,
        "palette": palette,
        "updated_at": (rec.updated_at if rec else None),
    }


def save_user_brand_visual(
    db,
    user: User,
    *,
    primary_color: str | None = None,
    surface_mode: str | None = None,
    layout_archetype: str | None = None,
    enabled: bool | None = None,
) -> dict[str, Any]:
    cur = get_user_brand_visual(db, user)
    next_color = cur["primary_color"]
    if primary_color is not None and str(primary_color).strip():
        norm = normalize_hex_color(primary_color)
        if not norm:
            raise HTTPException(422, f"无效的十六进制主色调: {primary_color}")
        next_color = norm
    next_surface = cur["surface_mode"]
    if surface_mode is not None:
        sm = str(surface_mode).strip().lower()
        if sm not in ("light", "dark", "auto"):
            raise HTTPException(422, "底色倾向仅支持 light / dark / auto")
        next_surface = sm
    next_layout = cur["layout_archetype"]
    if layout_archetype is not None:
        la = str(layout_archetype).strip()
        if la not in LAYOUT_ARCHETYPES:
            raise HTTPException(422, f"不支持的版式骨架: {la}")
        next_layout = la
    next_enabled = cur["enabled"] if enabled is None else bool(enabled)

    ts = now()
    rec_id = _brand_visual_record_id(user.id)
    payload = {
        "user_id": user.id,
        "scope": "personal",
        "enabled": next_enabled,
        "primary_color": next_color,
        "surface_mode": next_surface,
        "layout_archetype": next_layout,
        "updated_at": ts,
    }
    rec = db.get(Record, rec_id)
    if rec:
        rec.payload = payload
        flag_modified(rec, "payload")
        rec.updated_at = ts
    else:
        db.add(Record(id=rec_id, kind=BRAND_VISUAL_KIND, owner_id=user.id, payload=payload, created_at=ts, updated_at=ts))
    db.commit()
    return get_user_brand_visual(db, user)


def parse_timestamp_comments(feedback_text: str) -> list[dict[str, Any]]:
    """Extract structured timestamped video modification comments like '12.5秒附近修改意见: ...'."""
    out: list[dict[str, Any]] = []
    for m in _TIMESTAMP_COMMENT_RE.finditer(str(feedback_text or "")):
        try:
            sec = round(float(m.group(1)), 2)
        except ValueError:
            continue
        note = m.group(2).strip()
        if note:
            out.append({"sec": sec, "note": note})
    return out

def is_visual_only_feedback(feedback_text: str) -> bool:
    """Strictly classify whether feedback can be served via 0-AI Visual Restyle channel."""
    text = str(feedback_text or "").strip()
    if not text:
        return True
    if _SEMANTIC_FEEDBACK_RE.search(text):
        return False
    if _VISUAL_FEEDBACK_RE.search(text):
        return True
    return False


def _format_delta_summary(raw: Any, fallback: str = "") -> str:
    """Safely format summary strings or list[str] returned by parse_feedback_to_overlay_delta."""
    if isinstance(raw, (list, tuple)):
        joined = "、".join(str(x).strip() for x in raw if str(x).strip())
        return joined or fallback
    text = str(raw or "").strip()
    return text or fallback


_CN_COLOR_HINTS: tuple[tuple[tuple[str, ...], str, str], ...] = (
    (("中国红", "正红", "大红", "朱红", "红色", "红底", "喜庆", "红金", "绯红", "酒红", "深红"), "#C8442C", "红色"),
    (("科技蓝", "深蓝", "海军蓝", "蓝色", "蓝底", "靛蓝", "商务蓝", "宝蓝"), "#1D4ED8", "蓝色"),
    (("森绿", "翡翠", "墨绿", "绿色", "绿底", "青绿"), "#15803D", "绿色"),
    (("暖金", "金色", "黄色", "金黄", "鎏金", "琥珀"), "#D97706", "金色"),
    (("紫色", "紫底", "紫金", "薰衣草"), "#6D28D9", "紫色"),
    (("活力橙", "橙色", "橘色", "暖橙"), "#EA580C", "橙色"),
    (("粉色", "玫瑰", "玫红", "桃红"), "#DB2777", "粉红色"),
)


def _ai_interpret_refine_feedback(
    app,
    db,
    *,
    feedback_text: str,
    modality: str,
    engine_scheme: str,
    current_overlay: dict[str, Any],
    ts_comments: list[dict[str, Any]],
) -> dict[str, Any]:
    """Use configured LLM (with smart deterministic fallback) to interpret user refine comments into structured actions."""
    fb = str(feedback_text or "").strip()
    delta, raw_delta_summary = parse_feedback_to_overlay_delta(fb, base_skill={"id": engine_scheme or modality})
    st_tok = delta.get("style_tokens") if isinstance(delta, dict) else {}
    det_color = normalize_hex_color(st_tok.get("primary_color")) if isinstance(st_tok, dict) else None
    det_color_name = ""
    if not det_color:
        for kws, hx, cname in _CN_COLOR_HINTS:
            if any(k in fb for k in kws):
                det_color = hx
                det_color_name = cname
                break
    det_surface: str | None = None
    if isinstance(st_tok, dict) and st_tok.get("tone_mode") in ("light", "dark", "auto"):
        det_surface = str(st_tok["tone_mode"])
    if any(k in fb for k in ("暗黑", "深色", "黑底", "鎏金", "暗色")):
        det_surface = "dark"
    elif any(k in fb for k in ("浅色", "白底", "亮底", "纸感")):
        det_surface = "light"

    det_font_delta = 0.0
    if any(k in fb for k in ("字号大", "更大", "放大字", "大字")):
        det_font_delta = 0.12
    elif any(k in fb for k in ("字号小", "更小", "缩小字", "小字")):
        det_font_delta = -0.10

    det_layout: str | None = None
    if isinstance(st_tok, dict) and st_tok.get("layout_archetype") in LAYOUT_ARCHETYPES:
        det_layout = str(st_tok["layout_archetype"])
    elif "网格" in fb or "商务" in fb:
        det_layout = "grid_business" if "grid_business" in LAYOUT_ARCHETYPES else next(iter(LAYOUT_ARCHETYPES))

    supports_brand_color = (modality == "card") or (engine_scheme in ("flat", "lanshu", "markmap"))

    # Call configured LLM first so natural-language comments (including typos/nuance) are genuinely understood by AI
    try:
        cfg = _resolve_model_config(app, db)
        if cfg and cfg.get("api_key") and cfg.get("base_url") and cfg.get("model"):
            import httpx

            sys_prompt = (
                "你是获客空间媒体导演助理，负责解析用户对视频/图文小样的修改评论，输出严格 JSON 决策。\n"
                "JSON 字段：\n"
                '- "action": "visual_restyle"（仅改配色/底色/字号/风格基调，不改文案和分镜结构）'
                ' | "semantic_refine"（涉及文案/节奏/画面元素/图表/特定时间点镜头内容调整）'
                ' | "hybrid"（同时需要改配色和重编画面/分镜）\n'
                '- "summary": 简明中文说明本次调整（12-28字，不要输出代码或列表括号）\n'
                '- "brand_primary_color": 若用户指定了主色调（如红/蓝/绿/金/紫/橙等，注意容忍错别字如“已红色为主”=“以红色为主”），输出规范6位十六进制颜色如 "#C8442C"；未提颜色则 null\n'
                '- "brand_surface_mode": "light" | "dark" | null\n'
                '- "font_scale_delta": -0.2 到 0.25 之间的数字，未提字号则 0\n'
                '- "director_instruction": 给 AI 导演的明确中文画面/分镜修改指令（纯 visual_restyle 且引擎支持主色覆盖时可为空字符串）\n'
                "只输出一个合法 JSON 对象，不要 markdown 代码块或额外解释。"
            )
            user_prompt = (
                f"当前内容类型：{modality}，渲染引擎：{engine_scheme or '通用'}\n"
                f"当前引擎是否原生支持主色调覆盖：{'是' if supports_brand_color else '否（需通过导演指令重编）'}\n"
                f"当前样式参数：{json.dumps({k: current_overlay.get(k) for k in ('brand_primary_color', 'brand_surface_mode', 'variant', 'theme') if current_overlay.get(k)}, ensure_ascii=False)}\n"
                f"是否包含时间戳意见：{'是（' + str(len(ts_comments)) + '处）' if ts_comments else '否'}\n"
                f"用户评论原文：{fb}"
            )
            resp = httpx.post(
                cfg["base_url"].rstrip("/") + "/chat/completions",
                headers={"Authorization": f"Bearer {cfg['api_key']}", "Content-Type": "application/json"},
                json={
                    "model": cfg["model"],
                    "temperature": 0.1,
                    "messages": [
                        {"role": "system", "content": sys_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                },
                timeout=15.0,
            )
            if resp.status_code == 200:
                raw_out = (((resp.json().get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
                m = re.search(r"\{.*\}", raw_out, re.S)
                if m:
                    parsed = json.loads(m.group(0))
                    act = str(parsed.get("action") or "").strip().lower()
                    if act not in ("visual_restyle", "semantic_refine", "hybrid"):
                        act = "semantic_refine"
                    if ts_comments and act == "visual_restyle":
                        act = "hybrid"
                    ai_color = normalize_hex_color(parsed.get("brand_primary_color")) or det_color
                    ai_surface = str(parsed.get("brand_surface_mode") or "").strip().lower()
                    if ai_surface not in ("light", "dark", "auto"):
                        ai_surface = det_surface or ""
                    try:
                        ai_font_delta = max(-0.2, min(0.25, float(parsed.get("font_scale_delta") or 0.0)))
                    except (TypeError, ValueError):
                        ai_font_delta = det_font_delta
                    if not supports_brand_color and act == "visual_restyle":
                        act = "semantic_refine"
                    ai_summary = str(parsed.get("summary") or "").strip()[:48] or fb[:32]
                    ai_dir = str(parsed.get("director_instruction") or "").strip()
                    if act in ("semantic_refine", "hybrid") and not ai_dir:
                        ai_dir = fb
                    return {
                        "action": act,
                        "summary": ai_summary,
                        "brand_primary_color": ai_color,
                        "brand_surface_mode": ai_surface or None,
                        "font_scale_delta": ai_font_delta,
                        "layout_archetype": det_layout,
                        "director_instruction": ai_dir,
                        "ai_interpreted": True,
                    }
    except Exception as exc:
        LOG.info("Refine AI interpreter fallback to deterministic parser: %s", exc)

    # Deterministic fallback when LLM is not configured (e.g. unit tests / offline env)
    has_visual_cue = bool(det_color or det_surface or det_font_delta != 0.0 or det_layout or is_visual_only_feedback(fb))
    is_pure_visual = bool(not ts_comments and is_visual_only_feedback(fb) and has_visual_cue)
    if is_pure_visual and supports_brand_color:
        act = "visual_restyle"
    elif has_visual_cue and (ts_comments or _SEMANTIC_FEEDBACK_RE.search(fb)):
        act = "hybrid"
    else:
        act = "semantic_refine"

    summary_parts: list[str] = []
    if det_color:
        summary_parts.append(f"主色调调整为{det_color_name or det_color}")
    if det_surface == "dark":
        summary_parts.append("切换深色底")
    elif det_surface == "light":
        summary_parts.append("切换浅色底")
    if det_font_delta > 0:
        summary_parts.append("放大字号")
    elif det_font_delta < 0:
        summary_parts.append("缩小字号")
    clean_fallback = "、".join(summary_parts) or _format_delta_summary(raw_delta_summary, fb[:32])
    return {
        "action": act,
        "summary": clean_fallback,
        "brand_primary_color": det_color,
        "brand_surface_mode": det_surface,
        "font_scale_delta": det_font_delta,
        "layout_archetype": det_layout,
        "director_instruction": "" if act == "visual_restyle" else fb,
        "ai_interpreted": False,
    }


def _next_version_label(existing_nodes: list[dict[str, Any]], parent_node_id: str) -> str:
    if not parent_node_id:
        roots = [n for n in existing_nodes if not n.get("parent_node_id")]
        return "v0" if not roots else f"v0-{len(roots) + 1}"
    parent = next((n for n in existing_nodes if n.get("node_id") == parent_node_id), None)
    parent_label = str((parent or {}).get("version_label") or "v0")
    siblings = [n for n in existing_nodes if str(n.get("parent_node_id") or "") == parent_node_id]
    idx = len(siblings) + 1
    if parent_label == "v0":
        return f"v{idx}"
    return f"{parent_label}.{idx}"


def _build_initial_content_manifest(
    *,
    title: str,
    body: str,
    modality: str,
    max_items: int = 5,
    seconds_per_slide: float = 3.0,
) -> dict[str, Any]:
    clean_title = str(title or "未命名内容").strip() or "未命名内容"
    clean_body = str(body or clean_title).strip() or clean_title
    cards = _split_into_cards(clean_title, clean_body, max_cards=max(2, min(6, int(max_items or 5))))
    scenes = [
        {
            "index": c["index"],
            "tag": c["eyebrow"],
            "heading": c["heading"],
            "lines": list(c.get("bullets") or []),
            "duration_sec": max(1.5, min(8.0, float(seconds_per_slide or 3.0))),
            "caption": ((c.get("bullets") or [c["heading"]])[0])[:44],
        }
        for c in cards
    ]
    return {
        "title": clean_title,
        "subtitle": "",
        "modality": modality,
        "source_text": clean_body,
        "cards": cards,
        "scenes": scenes,
        "audio_asset_ref": None,
    }


def _apply_semantic_adjustment(
    app,
    db,
    manifest: dict[str, Any],
    feedback_text: str,
    *,
    ignore_cache: bool = False,
) -> tuple[dict[str, Any], str, bool]:
    """Adjust content_manifest semantically (calls configured LLM when available, deterministic fallback otherwise).
    Supports cross-task stage fingerprint caching (`semantic_refine`) unless `ignore_cache=True`.
    """
    from .stage_cache import compute_stage_fingerprint, get_cached_stage, save_cached_stage

    next_manifest = copy.deepcopy(manifest)
    fb = str(feedback_text or "").strip()
    if not fb:
        return next_manifest, "保持内容不变", False

    cache_dir = Path(getattr(getattr(app, "state", None), "data_dir", "")) if app is not None else None
    sem_fp = compute_stage_fingerprint(
        "semantic_refine",
        {"manifest": manifest, "feedback_text": fb},
    )
    if cache_dir is not None:
        cached_sem = get_cached_stage(cache_dir, "semantic_refine", sem_fp, ignore_cache=ignore_cache)
        if cached_sem and isinstance(cached_sem.get("json_payload"), dict):
            jp = cached_sem["json_payload"]
            if isinstance(jp.get("content_manifest"), dict):
                return (
                    copy.deepcopy(jp["content_manifest"]),
                    f"⚡ 命中语义微调缓存：{jp.get('summary') or '已复用'}",
                    False,
                )

    # Check page count instruction first (works both with and without LLM)
    page_match = re.search(r"([2-6])\s*[页张镜段]", fb)
    desired_pages = int(page_match.group(1)) if page_match else None

    # Attempt real LLM structured refinement if text model configured
    try:
        cfg = _resolve_model_config(app, db)
        if cfg and cfg.get("api_key") and cfg.get("base_url") and cfg.get("model"):
            import httpx

            cur_cards = next_manifest.get("cards") or []
            sys_prompt = (
                "你是获客空间媒体分镜与图文卡片编辑。根据用户的修改意见，对现有卡片/分镜文案做精准语义修改。"
                "严格输出 JSON 对象，格式：{\"summary\":\"一句话总结改动\",\"cards\":[{\"eyebrow\":\"标签\",\"heading\":\"标题\",\"bullets\":[\"要点1\",\"要点2\"],\"footer\":\"底部\"}]}。"
                "只返回合法 JSON，不要额外说明。"
            )
            user_prompt = (
                f"当前标题：{next_manifest.get('title')}\n"
                f"当前卡片/分镜：{json.dumps(cur_cards, ensure_ascii=False)}\n"
                f"用户修改意见：{fb}\n"
                + (f"目标页数：{desired_pages} 页\n" if desired_pages else "")
            )
            url = cfg["base_url"].rstrip("/") + "/chat/completions"
            resp = httpx.post(
                url,
                headers={"Authorization": f"Bearer {cfg['api_key']}", "Content-Type": "application/json"},
                json={
                    "model": cfg["model"],
                    "temperature": 0.4,
                    "messages": [
                        {"role": "system", "content": sys_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                },
                timeout=25.0,
            )
            if resp.status_code == 200:
                content = (((resp.json().get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
                m = re.search(r"\{.*\}", content, re.S)
                if m:
                    parsed = json.loads(m.group(0))
                    raw_cards = parsed.get("cards")
                    if isinstance(raw_cards, list) and raw_cards:
                        rebuilt = []
                        for idx, c in enumerate(raw_cards[:6], start=1):
                            if not isinstance(c, dict):
                                continue
                            bullets = [str(b).strip()[:90] for b in (c.get("bullets") or []) if str(b).strip()][:4]
                            heading = str(c.get("heading") or f"要点 {idx}").strip()[:42]
                            rebuilt.append({
                                "index": idx,
                                "eyebrow": str(c.get("eyebrow") or (f"要点 {idx:02d}" if idx > 1 else "核心观点")).strip()[:14],
                                "heading": heading,
                                "bullets": bullets or [heading],
                                "footer": str(c.get("footer") or "获客空间 · 统一媒体工作台").strip()[:28],
                            })
                        if rebuilt:
                            next_manifest["cards"] = rebuilt
                            next_manifest["scenes"] = [
                                {
                                    "index": c["index"],
                                    "tag": c["eyebrow"],
                                    "heading": c["heading"],
                                    "lines": list(c["bullets"]),
                                    "duration_sec": 3.0,
                                    "caption": (c["bullets"][0] if c["bullets"] else c["heading"])[:44],
                                }
                                for c in rebuilt
                            ]
                            summary = str(parsed.get("summary") or f"已按意见语义改写：{fb[:28]}")
                            if cache_dir is not None:
                                try:
                                    save_cached_stage(
                                        cache_dir,
                                        "semantic_refine",
                                        sem_fp,
                                        json_payload={"content_manifest": next_manifest, "summary": summary},
                                    )
                                except Exception:
                                    pass
                            return next_manifest, summary, True
    except Exception as exc:
        LOG.info("Media tree LLM refine skipped/fallback: %s", exc)

    # Deterministic structured semantic fallback (guarantees tests & offline LLM work cleanly)
    cards = list(next_manifest.get("cards") or [])
    if desired_pages and len(cards) != desired_pages:
        cards = _split_into_cards(
            str(next_manifest.get("title") or ""),
            str(next_manifest.get("source_text") or ""),
            max_cards=desired_pages,
        )
        # If text was short so _split_into_cards returned fewer than desired_pages, expand remaining bullets cleanly
        if len(cards) < desired_pages:
            raw_lines = [ln.strip() for ln in str(next_manifest.get("source_text") or "").splitlines() if ln.strip()]
            while len(cards) < desired_pages and raw_lines:
                line = raw_lines[min(len(cards) - 1, len(raw_lines) - 1)]
                cards.append({
                    "index": len(cards) + 1,
                    "kind": "content",
                    "eyebrow": f"要点 {len(cards):02d}",
                    "heading": line[:20],
                    "bullets": [line[:60]],
                    "footer": "获客空间 · 统一媒体工作台",
                })
    if any(k in fb for k in ("精简", "简短", "提炼", "浓缩", "口语")):
        for c in cards:
            c["bullets"] = [str(b)[:34].rstrip("，。；") for b in (c.get("bullets") or [])[:2]]
            if len(str(c.get("heading") or "")) > 18:
                c["heading"] = str(c["heading"])[:18]
    if any(k in fb for k in ("犀利", "金句", "痛点", "钩子", "抓人")) and cards:
        h0 = str(cards[0].get("heading") or "")
        if not h0.startswith("别再") and "真相" not in h0:
            cards[0]["heading"] = f"先看结论：{h0[:22]}"
            cards[0]["eyebrow"] = "核心金句"

    for idx, c in enumerate(cards, start=1):
        c["index"] = idx
    next_manifest["cards"] = cards
    next_manifest["scenes"] = [
        {
            "index": c["index"],
            "tag": c.get("eyebrow") or f"要点 {c['index']:02d}",
            "heading": c.get("heading") or "",
            "lines": list(c.get("bullets") or []),
            "duration_sec": 3.0,
            "caption": ((c.get("bullets") or [c.get("heading") or ""])[0])[:44],
        }
        for c in cards
    ]
    summary = f"已按语义意见更新文案结构：{fb[:36]}"
    return next_manifest, summary, True


def _compile_plan_from_manifest(
    *,
    job_id: str,
    modality: str,
    skill_id: str,
    content_manifest: dict[str, Any],
    style_overlay: dict[str, Any],
    render_spec: dict[str, Any],
) -> dict[str, Any]:
    """Compile a deterministic Execution Plan strictly from locked content_manifest + style_overlay + render_spec (ZERO AI)."""
    ov = dict(style_overlay or {})
    primary_color = normalize_hex_color(ov.get("brand_primary_color")) or normalize_hex_color(ov.get("primary_color"))
    surface_mode = str(ov.get("brand_surface_mode") or ov.get("tone_mode") or "light").strip().lower()
    if surface_mode not in ("light", "dark", "auto"):
        surface_mode = "light"
    font_scale = max(0.8, min(1.35, float(ov.get("font_scale") or 1.0)))
    layout_archetype = str(ov.get("layout_archetype") or "editorial_framed").strip()
    if layout_archetype not in LAYOUT_ARCHETYPES:
        layout_archetype = "editorial_framed"

    theme_opts = {
        "theme": ov.get("theme") or ("arcade" if modality == "video" else "bone_vermilion"),
        "primary_color": primary_color or "",
        "tone_mode": surface_mode,
        "layout_archetype": layout_archetype,
    }

    if modality == "card":
        theme = resolve_effective_card_theme(theme_opts)
        cards = copy.deepcopy(content_manifest.get("cards") or [])
        if not cards:
            cards = _split_into_cards(
                str(content_manifest.get("title") or "图文卡片"),
                str(content_manifest.get("source_text") or ""),
                max_cards=4,
            )
        plan = {
            "protocol_version": "v1",
            "job_id": job_id,
            "skill_id": skill_id or "workshop-social-card-local",
            "render_spec": copy.deepcopy(render_spec),
            "pack_requirements": {},
            "optional_packs": ["pack-fonts-cjk"],
            "steps": [
                {
                    "step_id": "render_cards",
                    "op": "image.render_social_cards",
                    "params": {
                        "deck_format": render_spec.get("deck_format") or ov.get("deck_format") or "xhs_3x4",
                        "width": int(render_spec["width"]),
                        "height": int(render_spec["height"]),
                        "image_format": str(render_spec.get("image_format") or "webp"),
                        "jpeg_quality": int(render_spec.get("jpeg_quality") or 82),
                        "max_file_mb": float(render_spec.get("max_file_mb") or 5.0),
                        "render_tier": str(render_spec.get("render_tier") or "demo"),
                        "theme": theme,
                        "layout_archetype": layout_archetype,
                        "font_scale": font_scale,
                        "cards": cards,
                    },
                }
            ],
        }
        audit_execution_plan(plan)
        return plan

    # Video modality
    v_theme = resolve_effective_video_theme(theme_opts)
    scenes = copy.deepcopy(content_manifest.get("scenes") or [])
    if not scenes:
        cards = content_manifest.get("cards") or _split_into_cards(
            str(content_manifest.get("title") or "讲解视频"),
            str(content_manifest.get("source_text") or ""),
            max_cards=4,
        )
        scenes = [
            {
                "index": c["index"],
                "tag": c.get("eyebrow") or f"镜 {c['index']:02d}",
                "heading": c.get("heading") or "",
                "lines": list(c.get("bullets") or []),
                "duration_sec": 2.5,
                "caption": ((c.get("bullets") or [c.get("heading") or ""])[0])[:44],
            }
            for c in cards
        ]
    # Demo clips stay crisp & fast (cap per-slide duration to <= 2.2s in demo tier)
    if render_spec.get("render_tier") == "demo":
        for sc in scenes:
            sc["duration_sec"] = min(float(sc.get("duration_sec") or 2.2), 2.2)

    width, height = int(render_spec["width"]), int(render_spec["height"])
    fps = int(render_spec.get("fps") or (12 if render_spec.get("render_tier") == "demo" else 30))
    safe_area = str(ov.get("safe_area") or render_spec.get("safe_area") or "none")
    plan = {
        "protocol_version": "v1",
        "job_id": job_id,
        "skill_id": skill_id or "workshop-media-video-local",
        "render_spec": copy.deepcopy(render_spec),
        "pack_requirements": {
            "pack-media-core": "^1.0.0",
            "pack-fonts-cjk": "^1.0.0",
        },
        "optional_packs": [],
        "steps": [
            {
                "step_id": "render_frames",
                "op": "image.render_storyboard_frames",
                "params": {
                    "width": width,
                    "height": height,
                    "safe_area": safe_area,
                    "render_tier": str(render_spec.get("render_tier") or "demo"),
                    "theme": v_theme,
                    "font_scale": font_scale,
                    "slides": scenes,
                },
            },
            {
                "step_id": "assemble_mp4",
                "op": "media.assemble_video",
                "params": {
                    "frames_manifest": "@step:render_frames.frames_manifest",
                    "width": width,
                    "height": height,
                    "fps": fps,
                    "crf": int(render_spec.get("crf") or 28),
                    "ffmpeg_preset": str(render_spec.get("ffmpeg_preset") or "veryfast"),
                    "target_bitrate_kbps": int(render_spec.get("target_bitrate_kbps") or 1200),
                    "max_file_mb": float(render_spec.get("max_file_mb") or 20.0),
                    "render_tier": str(render_spec.get("render_tier") or "demo"),
                    "prefer_hw_encode": True,
                    "extract_cover": True,
                },
            },
        ],
    }
    audit_execution_plan(plan)
    return plan


def _resolve_timeline_scheme_for_skill(db, skill_id: str) -> str | None:
    """Return 'flat' | 'markmap' | 'lanshu' | 'pixel' when skill_id maps to a client-bundled video engine."""
    sid = str(skill_id or "").strip().lower()
    if sid in ("workshop-timeline-flat", "copy-flat-vector-video"):
        return "flat"
    if sid in ("workshop-timeline-markmap", "copy-markmap-mindmap-video"):
        return "markmap"
    if sid in ("workshop-timeline-lanshu", "copy-lanshu-explainer"):
        return "lanshu"
    if sid in ("copy-pixel-explainer", "pixel-explainer-video"):
        return "pixel"
    resolved = resolve_any_workshop_skill(db, skill_id) if sid else None
    if not isinstance(resolved, dict):
        return None
    ck = str(resolved.get("compiler_kind") or "").lower()
    if ck.startswith("timeline_"):
        cand = ck.removeprefix("timeline_")
        if cand in ("flat", "markmap", "lanshu"):
            return cand
    if ck in ("pixel_jaycen", "pixel_video"):
        return "pixel"
    parent_id = str(resolved.get("parent_skill_id") or "").strip().lower()
    if parent_id and parent_id != sid:
        return _resolve_timeline_scheme_for_skill(db, parent_id)
    return None


def _prepare_media_tree_timeline_plan(
    app,
    db,
    user: User,
    *,
    job_id: str,
    scheme: str,
    title: str,
    body: str,
    style_overlay: dict[str, Any],
    render_spec: dict[str, Any],
    node_info: dict[str, Any] | None,
    existing_timeline_bundle: dict[str, Any] | None = None,
    rebuild_storyboard: bool = False,
    rebuild_bundle_only: bool = False,
    progress_cb: Any = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    """Build or reuse a browser-timeline bundle + Execution Plan for Unified Media Studio."""
    from .render_profiles import DEMO_PROFILE_SPEC
    from .timeline_bundler import build_timeline_dispatch_payload, prepare_workshop_timeline_inputs

    ov = dict(style_overlay or {})
    tier = "demo" if str(render_spec.get("render_tier") or "demo").lower() == "demo" else "final"

    bundle_info: dict[str, Any] | None = None
    bundle_job_id = job_id
    if tier == "final" and not isinstance(existing_timeline_bundle, dict):
        raise HTTPException(409, "未找到小样工程，请先生成并确认小样")
    if isinstance(existing_timeline_bundle, dict) and not rebuild_storyboard and not rebuild_bundle_only:
        if existing_timeline_bundle.get("directed") is not True or existing_timeline_bundle.get("engine") != scheme:
            raise HTTPException(409, "旧版小样无法确认分镜来源，请先按当前文案重新生成小样")
        b_arch = Path(str(existing_timeline_bundle.get("bundle_archive") or ""))
        b_aud = Path(str(existing_timeline_bundle.get("audio_file") or ""))
        if not b_arch.is_file() or not b_aud.is_file():
            raise HTTPException(409, "小样动画工程或配音已丢失，请重新生成小样")
        bundle_info = {
            **existing_timeline_bundle,
            "bundle_archive": b_arch,
            "audio_file": b_aud,
        }
        bundle_job_id = str(existing_timeline_bundle.get("bundle_job_id") or job_id)

    if bundle_info is None:
        tl_work = Path(app.state.data_dir) / "pixel-media" / job_id
        tl_work.mkdir(parents=True, exist_ok=True)
        # Reuse saved narration.wav & captions.json (0 extra TTS); when rebuild_bundle_only, also reuse directed storyboard/plans
        if (rebuild_storyboard or rebuild_bundle_only) and isinstance(existing_timeline_bundle, dict):
            prev_jid = str(existing_timeline_bundle.get("bundle_job_id") or "").strip()
            if prev_jid:
                prev_dir = Path(app.state.data_dir) / "pixel-media" / prev_jid
                reusable_files = ["narration.wav", "captions.json"]
                if rebuild_bundle_only:
                    reusable_files.extend([
                        "flat_plan.json",
                        "flat_blueprint.json",
                        "flat_canvas_scene.js",
                        "storyboard.json",
                        "custom_beats.js",
                        "markmap_outline.md",
                        "markmap_storyboard_plan.json",
                        "whisper_words.json",
                    ])
                for reusable in reusable_files:
                    src_f = prev_dir / reusable
                    if src_f.is_file() and not (tl_work / reusable).is_file():
                        shutil.copy2(src_f, tl_work / reusable)
        if rebuild_bundle_only:
            ov["_skip_director"] = True
        audio_src: Path | None = None
        if not (tl_work / "narration.wav").is_file():
            raw_audio = str(ov.get("audio_source_path") or "").strip()
            if raw_audio and Path(raw_audio).is_file():
                audio_src = Path(raw_audio)
            elif ov.get("audio_asset_id"):
                cand = Path(app.state.data_dir) / "assets" / str(ov["audio_asset_id"])
                if cand.is_file():
                    audio_src = cand
        bundle_info = prepare_workshop_timeline_inputs(
            app,
            db,
            user.id,
            tl_work,
            scheme=scheme,
            title=title,
            source_text=body,
            options=ov,
            audio_source_path=audio_src,
            node_info=node_info,
            progress_cb=progress_cb,
        )
        bundle_job_id = job_id

    max_demo_dur: float | None = None
    if tier == "demo" and ov.get("max_duration_sec"):
        max_demo_dur = float(ov["max_duration_sec"])

    dispatch = build_timeline_dispatch_payload(
        data_dir=app.state.data_dir,
        job_id=bundle_job_id,
        bundle_info=bundle_info,
        node_info=node_info or {},
        render_tier=tier,
        max_duration_sec=max_demo_dur,
        generate_covers=(tier != "demo"),
        upload_to_server=False,
    )
    plan = dispatch["plan"]
    plan["job_id"] = job_id
    # Respect custom/preset final dimensions & fps from render_spec
    step_params = plan["steps"][0]["params"]
    step_params["width"] = int(render_spec["width"])
    step_params["height"] = int(render_spec["height"])
    step_params["fps"] = int(render_spec.get("fps") or (12 if tier == "demo" else 30))
    plan["render_spec"] = copy.deepcopy(render_spec)

    digests = {ref["filename"]: ref["sha256"] for ref in dispatch["media_refs"]}
    if isinstance(existing_timeline_bundle, dict) and not rebuild_storyboard and not rebuild_bundle_only:
        if digests != existing_timeline_bundle.get("digests"):
            raise HTTPException(409, "小样动画工程或配音已变化，请重新预览后导出")
    saved_bundle = {
        "directed": True,
        "digests": digests,
        "engine": str(bundle_info["engine"]),
        "entry_html": str(bundle_info.get("entry_html") or "index.html"),
        "bundle_archive": str(bundle_info["bundle_archive"]),
        "audio_file": str(bundle_info["audio_file"]),
        "duration_sec": float(bundle_info.get("duration_sec") or 5.0),
        "cover_title": str(bundle_info.get("cover_title") or title),
        "cover_at_sec": bundle_info.get("cover_at_sec"),
        "client_preprocess": bool(bundle_info.get("client_preprocess", False)),
        "bundle_job_id": bundle_job_id,
    }
    return plan, list(dispatch["media_refs"]), saved_bundle


_NO_ONLINE_AGENT_MSG = (
    "当前未检测到在线本机执行端（已关闭自动回落服务器渲染以保护线上稳定）。"
    "请先启动或配对本机执行端后重试；如需临时过渡请显式开启服务器渲染。"
)


def _require_agent_or_explicit_fallback(best_agent: Any, *, force_server_fallback: bool) -> None:
    if best_agent is None and not force_server_fallback:
        raise HTTPException(409, _NO_ONLINE_AGENT_MSG)


def _execute_plan_server_fallback(
    data_dir: Path,
    *,
    node_id: str,
    run_id: str,
    plan: dict[str, Any],
    media_refs: list[dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """Execute the exact same atomic Execution Plan on the server ONLY when explicitly requested via force_server_fallback=True."""
    t0 = time.monotonic()
    sr = _get_server_skill_runtime()
    tree_root = Path(data_dir) / "media-studio-tree"
    state_dir = tree_root / "_runtime"
    state_dir.mkdir(parents=True, exist_ok=True)
    run_out_dir = tree_root / node_id / run_id
    run_out_dir.mkdir(parents=True, exist_ok=True)

    pm = sr.PluginManager(state_dir)
    _orig_resolve_entry = pm.resolve_entry

    def _host_aware_resolve_entry(pack_id: str, entry: str, version_spec: str | None = None):
        found = _orig_resolve_entry(pack_id, entry, version_spec)
        if found:
            return found
        if pack_id == "pack-media-core" and entry in ("ffmpeg", "ffprobe"):
            host_bin = shutil.which(entry)
            if host_bin:
                bp = Path(host_bin)
                return (bp.parent, bp)
        return None

    pm.resolve_entry = _host_aware_resolve_entry
    reg = sr.LocalAssetRegistry(state_dir)
    runner = sr.SkillRunner(state_dir, pm, reg)

    # Server fallback uses host ffmpeg/fonts directly instead of client plugin packs
    has_ffmpeg = bool(shutil.which("ffmpeg") or pm.resolve_entry("pack-media-core", "ffmpeg"))
    exec_plan = copy.deepcopy(plan)
    exec_plan["pack_requirements"] = {}
    if media_refs:
        token_to_local: dict[str, str] = {}
        for ref in media_refs:
            aid = str(ref.get("asset_id") or "")
            tok = f"$ASSET:{aid}"
            if aid.startswith("timeline_bundle:") or aid.startswith("timeline_bundle__"):
                sep = ":" if aid.startswith("timeline_bundle:") else "__"
                parts = aid.split(sep, 2)
                if len(parts) == 3:
                    cand = Path(data_dir) / "pixel-media" / parts[1] / parts[2]
                    if cand.is_file():
                        token_to_local[tok] = str(cand)
        if token_to_local:
            for st in exec_plan.get("steps") or []:
                prm = st.get("params") or {}
                for k, v in list(prm.items()):
                    if isinstance(v, str) and v in token_to_local:
                        prm[k] = token_to_local[v]
    if not has_ffmpeg:
        exec_plan["steps"] = [s for s in exec_plan.get("steps") or [] if s.get("op") != "media.assemble_video"]

    res = runner.run_plan(
        job_id=str(exec_plan.get("job_id") or uid()),
        plan=exec_plan,
        ensure_packs=[],
        download_pack_fn=lambda *_a, **_kw: None,
        progress_cb=lambda *_a, **_kw: None,
    )
    elapsed_ms = max(1, int((time.monotonic() - t0) * 1000))

    outputs: list[dict[str, Any]] = []
    for item in res.get("outputs") or []:
        src_path = Path(str(item.get("local_path") or ""))
        if not src_path.is_file():
            continue
        safe_fn = Path(str(item.get("filename") or src_path.name)).name
        dst_path = run_out_dir / safe_fn
        if src_path.resolve() != dst_path.resolve():
            shutil.copy2(src_path, dst_path)
        size_bytes = dst_path.stat().st_size
        modality = str(item.get("modality") or ("video" if dst_path.suffix.lower() in (".mp4", ".webm", ".mov") else "image"))
        role = str(item.get("role") or ("video" if modality == "video" else "image"))
        outputs.append({
            "filename": safe_fn,
            "run_id": run_id,
            "role": role,
            "modality": modality,
            "width": item.get("width"),
            "height": item.get("height"),
            "duration_sec": item.get("duration_sec"),
            "size_bytes": size_bytes,
            "storage_mode": "server_temp",
            "server_rel_path": f"{node_id}/{run_id}/{safe_fn}",
            "preview_url": f"/api/media-studio/nodes/{node_id}/files/{run_id}/{safe_fn}",
            "local_asset_id": "",
            "local_path": "",
            "local_port": 18899,
            "label": str(item.get("title") or item.get("label") or safe_fn),
        })

    # If ffmpeg wasn't installed in minimal test env and only storyboard frames exist, expose cover frame cleanly
    if not outputs and not has_ffmpeg:
        scratch_frames = sorted((state_dir / "jobs" / str(exec_plan.get("job_id") or "") / "scratch").glob("*.png"))
        for idx, fp in enumerate(scratch_frames[:5], start=1):
            dst_path = run_out_dir / fp.name
            shutil.copy2(fp, dst_path)
            outputs.append({
                "filename": fp.name,
                "run_id": run_id,
                "role": "cover" if idx == 1 else "image",
                "modality": "image",
                "width": (plan.get("render_spec") or {}).get("width"),
                "height": (plan.get("render_spec") or {}).get("height"),
                "size_bytes": dst_path.stat().st_size,
                "storage_mode": "server_temp",
                "server_rel_path": f"{node_id}/{run_id}/{fp.name}",
                "preview_url": f"/api/media-studio/nodes/{node_id}/files/{run_id}/{fp.name}",
                "local_asset_id": "",
                "local_path": "",
                "local_port": 18899,
                "label": f"分镜预览 {idx}",
            })
    return outputs, elapsed_ms


def _dispatch_plan_to_local_agent(
    app,
    db,
    user: User,
    *,
    node: ExecutorNode,
    plan: dict[str, Any],
    title: str,
    skill_id: str,
    skill_name: str,
    render_spec: dict[str, Any],
    modality: str,
    draft_id: str,
    tree_node_id: str,
    media_refs: list[dict[str, Any]] | None = None,
    publish_deadline_at: str | None = None,
    resume_from_job_id: str | None = None,
    ignore_local_checkpoint: bool = False,
    reused_stages: list[str] | None = None,
    stage_fingerprints: dict[str, str] | None = None,
    dirty_cache_warnings: list[str] | None = None,
) -> dict[str, Any]:
    """Dispatch an Execution Plan onto the user's online vcat_agent and track it in workshop_jobs (visible in global queue!)."""
    from .deadline_scheduler import evaluate_and_apply_node_deadline_schedule, resolve_queue_routing
    from .packs import STANDARD_PACK_SPECS, ensure_pack_artifact, installed_pack_satisfies
    from .service import estimate_plan_render_duration

    node_info = serialize_workshop_node(node)
    catalog = load_pack_catalog(app.state.data_dir)
    installed_packs = node_info["installed_packs"] or {}
    plat_key = node_info["platform_key"] or catalog.get("host_platform") or ""
    needed_packs: list[dict[str, Any]] = []
    req_map = plan.get("pack_requirements") or {}
    for pack_id in list(req_map.keys()) + list(plan.get("optional_packs") or []):
        is_required = pack_id in req_map
        vspec = req_map.get(pack_id) if is_required else None
        pack_entry = (catalog.get("packs") or {}).get(pack_id) or {}
        latest_ver = str(pack_entry.get("latest_version") or (STANDARD_PACK_SPECS.get(pack_id) or {}).get("default_version") or "")
        if installed_pack_satisfies(installed_packs, pack_id, target_version=latest_ver or None, version_spec=vspec):
            continue
        artifacts = pack_entry.get("artifacts") or {}
        art = artifacts.get(plat_key) or artifacts.get("noarch")
        art_outdated = bool(
            art and latest_ver and not installed_pack_satisfies({pack_id: {"version": art.get("version")}}, pack_id, target_version=latest_ver, version_spec=vspec)
        )
        if (not art or art_outdated) and not (STANDARD_PACK_SPECS.get(pack_id) or {}).get("optional_only"):
            art = ensure_pack_artifact(app.state.data_dir, pack_id, plat_key)
        if art and not installed_pack_satisfies(installed_packs, pack_id, target_version=str(art.get("version") or ""), version_spec=vspec):
            needed_packs.append({
                "pack_id": pack_id,
                "version": art["version"],
                "platform_key": art.get("platform") or plat_key or "noarch",
                "sha256": art["sha256"],
                "size_bytes": art["size_bytes"],
                "download_path": art["download_path"],
                "required": is_required,
            })

    job_id = str(plan["job_id"])
    action_id = f"workshop-{job_id}"
    ts = now()
    eff_media_refs = list(media_refs or [])
    primary_mod = "video" if modality == "video" else "image"
    eff_tier = str(render_spec.get("render_tier") or "demo")
    est_info = estimate_plan_render_duration(
        db,
        node=node,
        plan=plan,
        render_spec=render_spec,
        primary_modality=primary_mod,
    )
    routing = resolve_queue_routing(
        node,
        render_tier=eff_tier,
        primary_modality=primary_mod,
        estimated_render_sec=est_info["estimated_render_sec"],
        publish_deadline_at=publish_deadline_at,
    )
    cmd = enqueue_agent_workshop_command(
        app,
        db,
        node_id=node.id,
        action_id=action_id,
        tool_name="skill_plan_run",
        arguments={
            "job_id": job_id,
            "plan": plan,
            "ensure_packs": needed_packs,
            "queue_lane": routing["queue_lane"],
            "estimated_render_sec": est_info["estimated_render_sec"],
            "resume_from_job_id": resume_from_job_id or None,
            "ignore_local_checkpoint": bool(ignore_local_checkpoint),
        },
        media_refs=eff_media_refs,
        lane=routing["effective_lane"],
        priority=routing["priority"],
    )
    job_payload = {
        "job_id": job_id,
        "action_id": action_id,
        "command_id": cmd.id,
        "skill_id": skill_id,
        "skill_name": skill_name,
        "execution_mode": "client_hybrid",
        "node_id": node.id,
        "node_name": node.name,
        "node_local_port": node_info["local_port"],
        "status": "queued",
        "stage": "queued",
        "percent": 8,
        "detail": f"已派发本机【{node.name}】渲染：{render_spec.get('preset_label') or ''}",
        "title": title,
        "draft_id": draft_id,
        "tree_node_id": tree_node_id,
        "render_tier": eff_tier,
        "render_spec": render_spec,
        "master_plan": plan,
        "master_media_refs": eff_media_refs,
        "primary_modality": primary_mod,
        "queue_lane": routing["queue_lane"],
        "effective_lane": routing["effective_lane"],
        "queue_priority": routing["priority"],
        "routing_reason": routing["routing_reason"],
        "estimated_render_sec": est_info["estimated_render_sec"],
        "estimation_meta": est_info,
        "publish_deadline_at": publish_deadline_at or None,
        "reused_stages": list(reused_stages or []),
        "stage_fingerprints": dict(stage_fingerprints or {}),
        "dirty_cache_warnings": list(dirty_cache_warnings or []),
        "preempted_count": 0,
        "zero_ai_retarget": True,
        "outputs": [],
        "created_by": user.id,
        "created_at": ts,
        "finished_at": None,
        "error_message": None,
    }
    db.add(Record(id=job_id, kind=JOB_KIND, owner_id=user.id, payload=job_payload, created_at=ts, updated_at=ts))
    try:
        db.flush()
        evaluate_and_apply_node_deadline_schedule(app, db, node.id)
    except Exception:
        pass
    return job_payload


_PREP_SEMAPHORE = threading.Semaphore(4)


def _pick_best_online_agent(db, user: User, *, relay_bus=None) -> ExecutorNode | None:
    nodes = list_workshop_nodes(db, user=user, relay_bus=relay_bus)
    best = next((n for n in nodes if n.get("workshop_ready")), None)
    if not best:
        return None
    return db.get(ExecutorNode, best["id"])


def _update_tree_node_fields(app, node_id: str, patch: dict[str, Any]) -> None:
    """Apply a short-lived transactional update onto a media tree node record."""
    try:
        with app.state.Session() as bg_db:
            row = bg_db.get(Record, node_id)
            if not row or row.kind != TREE_NODE_KIND:
                return
            cur = dict(row.payload or {})
            cur.update(patch)
            ts = now()
            cur["updated_at"] = ts
            row.payload = cur
            flag_modified(row, "payload")
            row.updated_at = ts
            bg_db.commit()
    except Exception:
        LOG.warning("更新媒体工作台节点进度失败: node_id=%s", node_id, exc_info=True)


def _start_async_timeline_node_prep(
    app,
    *,
    user_id: str,
    node_id: str,
    job_id: str,
    draft_id: str,
    version_label: str,
    modality: str,
    effective_skill_id: str,
    skill_name: str,
    tl_scheme: str,
    title: str,
    body: str,
    manifest: dict[str, Any],
    style_overlay: dict[str, Any],
    demo_spec: dict[str, Any],
    force_server_fallback: bool,
    existing_timeline_bundle: dict[str, Any] | None = None,
    rebuild_storyboard: bool = False,
    rebuild_bundle_only: bool = False,
    deferred_semantic_feedback: str = "",
    ts_comment_count: int = 0,
    is_refine: bool = False,
) -> threading.Thread:
    """Run cloud TTS / AI storyboard / timeline bundling & dispatch asynchronously in a background thread."""

    def _worker() -> None:
        with _PREP_SEMAPHORE:
            t_prep_start = time.monotonic()
            last_prog_ts = [0.0]
            last_prog_pct = [-1]

            def _progress_cb(stage: str, pct: int, label: str) -> None:
                now_m = time.monotonic()
                clean_pct = max(5, min(95, int(pct)))
                if clean_pct != last_prog_pct[0] or (now_m - last_prog_ts[0]) >= 1.5:
                    last_prog_pct[0] = clean_pct
                    last_prog_ts[0] = now_m
                    _update_tree_node_fields(
                        app,
                        node_id,
                        {
                            "demo_status": "preparing",
                            "demo_stage": stage,
                            "demo_stage_label": label,
                            "demo_percent": clean_pct,
                        },
                    )

            try:
                eff_manifest = copy.deepcopy(manifest)
                eff_change_summary: str | None = None
                eff_ai_invoked: bool | None = None

                if deferred_semantic_feedback.strip():
                    _progress_cb("semantic_refine", 10, "AI 正在解析修改意见并调整文案结构…")
                    with app.state.Session() as sem_db:
                        eff_manifest, csum, ai_used = _apply_semantic_adjustment(
                            app,
                            sem_db,
                            eff_manifest,
                            deferred_semantic_feedback,
                        )
                    eff_ai_invoked = bool(ai_used or ts_comment_count > 0)
                    if is_refine:
                        eff_change_summary = (
                            f"✨ 按 {ts_comment_count} 处时间点意见优化：{csum}"
                            if ts_comment_count > 0
                            else f"✨ AI 语义微调：{csum}"
                        )
                    else:
                        eff_change_summary = csum

                with app.state.Session() as prep_db:
                    bg_user = prep_db.get(User, user_id)
                    if not bg_user:
                        raise RuntimeError("发起任务的用户不存在")
                    relay_bus = getattr(app.state, "relay_bus", None)
                    hint_agent = None if force_server_fallback else _pick_best_online_agent(prep_db, bg_user, relay_bus=relay_bus)
                    node_info_hint = serialize_workshop_node(hint_agent) if hint_agent is not None else {}
                    plan, media_refs, saved_tl_bundle = _prepare_media_tree_timeline_plan(
                        app,
                        prep_db,
                        bg_user,
                        job_id=job_id,
                        scheme=tl_scheme,
                        title=str(eff_manifest.get("title") or title or "讲解视频"),
                        body=str(eff_manifest.get("source_text") or body or ""),
                        style_overlay=style_overlay,
                        render_spec=demo_spec,
                        node_info=node_info_hint,
                        existing_timeline_bundle=existing_timeline_bundle,
                        rebuild_storyboard=rebuild_storyboard,
                        progress_cb=_progress_cb,
                        **({"rebuild_bundle_only": True} if rebuild_bundle_only else {}),
                    )

                # Re-check best online agent right before dispatch so long prep never dispatches to a stale node
                with app.state.Session() as disp_db:
                    bg_user = disp_db.get(User, user_id)
                    if not bg_user:
                        raise RuntimeError("发起任务的用户不存在")
                    relay_bus = getattr(app.state, "relay_bus", None)
                    best_agent = None if force_server_fallback else _pick_best_online_agent(disp_db, bg_user, relay_bus=relay_bus)
                    if best_agent is not None:
                        job_payload = _dispatch_plan_to_local_agent(
                            app,
                            disp_db,
                            bg_user,
                            node=best_agent,
                            plan=plan,
                            title=f"{eff_manifest.get('title') or title} · 小样 {version_label}",
                            skill_id=effective_skill_id,
                            skill_name=skill_name,
                            render_spec=demo_spec,
                            modality=modality,
                            draft_id=draft_id,
                            tree_node_id=node_id,
                            media_refs=media_refs,
                        )
                        prepare_elapsed_ms = max(1, int((time.monotonic() - t_prep_start) * 1000))
                        patch: dict[str, Any] = {
                            "timeline_bundle": saved_tl_bundle,
                            "content_manifest": eff_manifest,
                            "execution_mode": "local_agent",
                            "agent_node_id": best_agent.id,
                            "agent_node_name": best_agent.name,
                            "agent_local_port": int((best_agent.capabilities_json or {}).get("local_port") or 18899),
                            "demo_job_id": job_payload["job_id"],
                            "demo_status": "queued",
                            "demo_stage": "queued",
                            "demo_stage_label": f"已派发本机【{best_agent.name}】排队渲染",
                            "demo_percent": 12,
                            "prepare_elapsed_ms": prepare_elapsed_ms,
                            "demo_error": None,
                        }
                        if eff_change_summary is not None:
                            patch["change_summary"] = eff_change_summary
                        if eff_ai_invoked is not None:
                            patch["ai_invoked"] = eff_ai_invoked
                        row = disp_db.get(Record, node_id)
                        if row and row.kind == TREE_NODE_KIND:
                            cur = dict(row.payload or {})
                            cur.update(patch)
                            ts_done = now()
                            cur["updated_at"] = ts_done
                            row.payload = cur
                            flag_modified(row, "payload")
                            row.updated_at = ts_done
                        disp_db.commit()
                        return

                if not force_server_fallback:
                    _update_tree_node_fields(
                        app,
                        node_id,
                        {
                            "timeline_bundle": saved_tl_bundle,
                            "content_manifest": eff_manifest,
                            "execution_mode": "local_agent",
                            "demo_status": "failed",
                            "demo_stage": "failed",
                            "demo_stage_label": "本机执行端离线",
                            "demo_percent": 0,
                            "demo_error": _NO_ONLINE_AGENT_MSG,
                        },
                    )
                    return

                # Explicit server transition fallback runs outside DB session so SQLite is never locked during render
                _update_tree_node_fields(
                    app,
                    node_id,
                    {
                        "timeline_bundle": saved_tl_bundle,
                        "content_manifest": eff_manifest,
                        "execution_mode": "server_fallback",
                        "demo_status": "preparing",
                        "demo_stage": "rendering",
                        "demo_stage_label": "已手动启用服务器过渡渲染，正在云端生成小样…",
                        "demo_percent": 90,
                    },
                )
                demo_outputs, demo_elapsed_ms = _execute_plan_server_fallback(
                    app.state.data_dir,
                    node_id=node_id,
                    run_id="demo",
                    plan=plan,
                    media_refs=media_refs,
                )
                done_patch: dict[str, Any] = {
                    "timeline_bundle": saved_tl_bundle,
                    "content_manifest": eff_manifest,
                    "execution_mode": "server_fallback",
                    "agent_node_id": "",
                    "agent_node_name": "",
                    "demo_job_id": "",
                    "demo_status": "succeeded",
                    "demo_stage": "completed",
                    "demo_stage_label": "云端兜底小样已生成",
                    "demo_percent": 100,
                    "demo_elapsed_ms": demo_elapsed_ms,
                    "demo_outputs": demo_outputs,
                    "demo_error": None,
                }
                if eff_change_summary is not None:
                    done_patch["change_summary"] = eff_change_summary
                if eff_ai_invoked is not None:
                    done_patch["ai_invoked"] = eff_ai_invoked
                _update_tree_node_fields(app, node_id, done_patch)
            except Exception as exc:
                LOG.warning("后台准备时间轴小样失败: node_id=%s err=%s", node_id, exc, exc_info=True)
                _update_tree_node_fields(
                    app,
                    node_id,
                    {
                        "demo_status": "failed",
                        "demo_stage": "failed",
                        "demo_stage_label": "云端准备失败",
                        "demo_percent": 0,
                        "demo_error": f"云端准备失败：{str(exc)[:300]}",
                    },
                )

    t = threading.Thread(
        target=_worker,
        daemon=True,
        name=f"media-tree-prep-{node_id[:10]}",
    )
    tracked = getattr(app.state, "_media_tree_prep_threads", None)
    if not isinstance(tracked, list):
        tracked = []
        app.state._media_tree_prep_threads = tracked
    # Prune finished threads before appending
    tracked[:] = [th for th in tracked if th.is_alive()]
    tracked.append(t)
    t.start()
    return t


def _sync_tree_node_state(db, row: Record) -> dict[str, Any]:
    """Refresh any live local_agent job states (demo + final_exports) onto the tree node."""
    p = copy.deepcopy(row.payload or {})
    changed = False

    demo_job_id = str(p.get("demo_job_id") or "")
    if demo_job_id and p.get("demo_status") in ("queued", "running"):
        jrow = db.get(Record, demo_job_id)
        if jrow and jrow.kind == JOB_KIND:
            synced = sync_workshop_job(db, jrow)
            st = str(synced.get("status") or "queued")
            pct = int(synced.get("percent") or 0)
            if st != p.get("demo_status") or pct != p.get("demo_percent"):
                p["demo_status"] = st
                p["demo_percent"] = 100 if st == "succeeded" else pct
                p["demo_error"] = synced.get("error_message")
                # Persist accurate client execution duration onto the tree node (fixes 0.00s display)
                rm = synced.get("runner_metrics") if isinstance(synced.get("runner_metrics"), dict) else {}
                elapsed_ms = 0
                if isinstance(rm.get("elapsed_sec"), (int, float)) and float(rm["elapsed_sec"]) > 0:
                    elapsed_ms = max(1, int(round(float(rm["elapsed_sec"]) * 1000)))
                elif isinstance(rm.get("elapsed_ms"), (int, float)) and float(rm["elapsed_ms"]) > 0:
                    elapsed_ms = max(1, int(round(float(rm["elapsed_ms"]))))
                elif synced.get("started_at") and synced.get("finished_at"):
                    try:
                        from datetime import datetime
                        dt0 = datetime.fromisoformat(str(synced["started_at"]).replace("Z", "+00:00"))
                        dt1 = datetime.fromisoformat(str(synced["finished_at"]).replace("Z", "+00:00"))
                        diff_ms = int(round((dt1 - dt0).total_seconds() * 1000))
                        if diff_ms > 0:
                            elapsed_ms = diff_ms
                    except ValueError:
                        pass
                if elapsed_ms > 0:
                    p["demo_elapsed_ms"] = elapsed_ms
                if synced.get("outputs"):
                    p["demo_outputs"] = [
                        {
                            "filename": str(o.get("filename") or Path(str(o.get("local_path") or "demo")).name),
                            "role": str(o.get("role") or ("video" if o.get("modality") == "video" else "image")),
                            "modality": str(o.get("modality") or "image"),
                            "width": o.get("width"),
                            "height": o.get("height"),
                            "duration_sec": o.get("duration_sec"),
                            "size_bytes": o.get("size_bytes"),
                            "storage_mode": "local_path",
                            "preview_url": "",
                            "local_asset_id": str(o.get("local_asset_id") or ""),
                            "local_path": str(o.get("local_path") or ""),
                            "local_port": int(synced.get("node_local_port") or p.get("agent_local_port") or 18899),
                            "label": str(o.get("title") or o.get("filename") or "小样预览"),
                        }
                        for o in (synced.get("outputs") or [])
                    ]
                changed = True

    exports = list(p.get("final_exports") or [])
    for exp in exports:
        ejid = str(exp.get("job_id") or "")
        if ejid and exp.get("status") in ("queued", "running", "paused_preempted"):
            jrow = db.get(Record, ejid)
            if jrow and jrow.kind == JOB_KIND:
                synced = sync_workshop_job(db, jrow)
                st = str(synced.get("status") or "queued")
                pct = int(synced.get("percent") or 0)
                if (
                    st != exp.get("status")
                    or pct != exp.get("percent")
                    or synced.get("detail") != exp.get("detail")
                    or synced.get("queue_lane") != exp.get("queue_lane")
                ):
                    exp["status"] = st
                    exp["stage"] = str(synced.get("stage") or st)
                    exp["detail"] = str(synced.get("detail") or "")
                    exp["percent"] = 100 if st == "succeeded" else pct
                    exp["error_message"] = synced.get("error_message")
                    exp["finished_at"] = synced.get("finished_at")
                    exp["queue_lane"] = str(synced.get("queue_lane") or exp.get("queue_lane") or "slow")
                    exp["estimated_render_sec"] = synced.get("estimated_render_sec") or exp.get("estimated_render_sec")
                    exp["publish_deadline_at"] = synced.get("publish_deadline_at")
                    exp["projected_finish_at"] = synced.get("projected_finish_at")
                    exp["deadline_at_risk"] = bool(synced.get("deadline_at_risk", False))
                    exp["preempted_count"] = int(synced.get("preempted_count") or 0)
                    exp["reused_stages"] = list(synced.get("reused_stages") or [])
                    if synced.get("outputs"):
                        exp["outputs"] = [
                            {
                                "filename": str(o.get("filename") or Path(str(o.get("local_path") or "final")).name),
                                "role": str(o.get("role") or ("video" if o.get("modality") == "video" else "image")),
                                "modality": str(o.get("modality") or "image"),
                                "width": o.get("width"),
                                "height": o.get("height"),
                                "duration_sec": o.get("duration_sec"),
                                "size_bytes": o.get("size_bytes"),
                                "storage_mode": "local_path",
                                "preview_url": "",
                                "local_asset_id": str(o.get("local_asset_id") or ""),
                                "local_path": str(o.get("local_path") or ""),
                                "local_port": int(synced.get("node_local_port") or p.get("agent_local_port") or 18899),
                                "label": str(o.get("title") or o.get("filename") or "高清正片"),
                            }
                            for o in (synced.get("outputs") or [])
                        ]
                    changed = True

    if changed:
        p["final_exports"] = exports
        p["updated_at"] = now()
        row.payload = p
        flag_modified(row, "payload")
        row.updated_at = p["updated_at"]
        db.commit()
    return p


def on_workshop_job_settled(app, db, *, job_id: str, tree_node_id: str, job_payload: dict[str, Any]) -> None:
    """Sync a settled workshop job onto its media tree node and settle any WAITING_MEDIA pre-publishes."""
    row = db.get(Record, tree_node_id)
    if not row or row.kind != TREE_NODE_KIND:
        return
    p = _sync_tree_node_state(db, row)
    exports = list(p.get("final_exports") or [])
    matched_exp = next((e for e in exports if str(e.get("job_id") or "") == job_id), None)
    if matched_exp is not None and (matched_exp.get("pre_publish_targets") or []):
        from .pre_publish import settle_waiting_media_publishes

        settle_waiting_media_publishes(
            app,
            db,
            tree_node_row=row,
            export_entry=matched_exp,
            export_status=str(matched_exp.get("status") or job_payload.get("status") or "failed"),
            error_message=matched_exp.get("error_message") or job_payload.get("error_message"),
        )


def summarize_draft_tree(db, draft_id: str, draft_version: int, modality: str) -> dict[str, Any]:
    """Return lightweight read-only stats of a draft's media version tree for default studio tab selection."""
    rows = db.scalars(
        select(Record).where(
            Record.kind == TREE_NODE_KIND,
            Record.payload["draft_id"].as_string() == str(draft_id),
        )
    ).all()
    node_count = 0
    active_count = 0
    latest_at = ""
    for r in rows:
        if not live_record(r, TREE_NODE_KIND):
            continue
        p = r.payload or {}
        if int(p.get("draft_version") or 1) != int(draft_version):
            continue
        if str(p.get("modality") or "") != str(modality):
            continue
        node_count += 1
        demo_status = str(p.get("demo_status") or "").lower()
        exports = p.get("final_exports") if isinstance(p.get("final_exports"), list) else []
        export_active = any(
            isinstance(ex, dict) and str(ex.get("status") or "").lower() in ("queued", "preparing", "running", "dispatched")
            for ex in exports
        )
        if demo_status in ("queued", "preparing", "running", "dispatched") or export_active:
            active_count += 1
        ts = str(r.updated_at or r.created_at or p.get("created_at") or "")
        if ts > latest_at:
            latest_at = ts
    return {
        "node_count": node_count,
        "active_count": active_count,
        "latest_at": latest_at or None,
    }


def _list_draft_tree_nodes(db, draft_id: str, draft_version: int, modality: str) -> list[dict[str, Any]]:
    rows = db.scalars(
        select(Record).where(Record.kind == TREE_NODE_KIND).order_by(Record.created_at.asc())
    ).all()
    matched: list[dict[str, Any]] = []
    for r in rows:
        p = r.payload or {}
        if (
            str(p.get("draft_id") or "") == draft_id
            and int(p.get("draft_version") or 1) == int(draft_version)
            and str(p.get("modality") or "") == modality
        ):
            matched.append(_sync_tree_node_state(db, r))
    return matched


def _build_effect_input_schema(
    *,
    kind: str,
    supported_aspects: list[str] | None = None,
) -> dict[str, Any]:
    """Declarative input contract matching legacy PixelMediaPanel / SocialCardPanel 1-to-1."""
    if kind in ("pixel", "lanshu", "flat", "markmap"):
        badges = ["需选配音", "支持自录MP3"]
        if kind == "markmap":
            badges.append("名牌/大纲")
        elif kind in ("flat", "lanshu"):
            badges.append("双画质档")
        return {
            "requires_audio": True,
            "allow_custom_audio": True,
            "allow_chanjing_main_voice": False,
            "digital_human_mode": "transition_optional",
            "allow_quality_tier": kind in ("flat", "lanshu"),
            "allow_markmap_options": kind == "markmap",
            "allow_cover_ratios": True,
            "allow_director_prompt": True,
            "supported_aspects": supported_aspects or ["16:9"],
            "required_badges": badges,
        }
    if kind == "framevideo":
        return {
            "requires_audio": True,
            "allow_custom_audio": False,
            "allow_chanjing_main_voice": True,
            "digital_human_mode": "presenter",
            "allow_quality_tier": False,
            "allow_markmap_options": False,
            "allow_cover_ratios": True,
            "allow_director_prompt": True,
            "supported_aspects": ["16:9"],
            "required_badges": ["需选数字人形象", "需选配音", "增强包装 0蝉豆"],
        }
    if kind == "ffmpeg_local":
        return {
            "requires_audio": False,
            "allow_custom_audio": False,
            "allow_chanjing_main_voice": False,
            "digital_human_mode": "none",
            "allow_quality_tier": False,
            "allow_markmap_options": False,
            "allow_cover_ratios": False,
            "allow_director_prompt": False,
            "supported_aspects": ["9:16", "16:9", "3:4"],
            "required_badges": ["0 AI · 本机合片"],
        }
    # Card schemas
    return {
        "requires_audio": False,
        "allow_custom_audio": False,
        "digital_human_mode": "none",
        "allow_card_count": kind in ("editorial", "grid", "moments_card", "wechat_full"),
        "allow_wechat_titles": kind == "wechat_full",
        "allow_moments_mode": kind == "moments_card",
        "allow_existing_photo": True,
        "required_badges": ["0 AI · 本机出图"],
    }


_VIDEO_GROUP_SORT_ORDER: dict[str, int] = {
    "像素风": 1,
    "信息图": 2,
    "思维导图": 3,
    "平涂矢量": 4,
    "数字人口播": 5,
    "本机快速合片": 6,
    "其他模板": 90,
}


def _build_server_style_video_demo(
    scheme: str,
    variant: str,
    display_name: str,
    summary: str,
) -> dict[str, Any]:
    """Build a video Demo entry pointing directly to the official Server MP4 style demo endpoint."""
    from scripts.style_demos import demo_version_for

    ver = demo_version_for(scheme)
    asset_url = f"/api/assets/pixel/demos/{scheme}/{variant}?v={ver}"
    poster_url = f"/api/assets/pixel/demos/{scheme}/{variant}/poster?v={ver}"
    return {
        "demo_id": f"server-style-demo-{scheme}-{variant}",
        "title": f"{display_name} · 真实视频效果 Demo",
        "summary": summary,
        "source_type": "server_style_demo",
        "is_default": True,
        "cover": {
            "modality": "image",
            "filename": f"{scheme}_{variant}.poster.jpg",
            "storage_mode": "local_server",
            "asset_url": poster_url,
            "mime_type": "image/jpeg",
            "source": "server_style_poster",
        },
        "outputs": [
            {
                "modality": "video",
                "title": f"{display_name}（真实演示视频）",
                "asset_url": asset_url,
                "poster_url": poster_url,
                "mime_type": "video/mp4",
                "filename": f"{scheme}_{variant}.mp4",
            }
        ],
    }


def _resolve_root_node_display_meta(
    modality: str,
    effective_skill_id: str,
    skill_name: str,
    overlay: dict[str, Any],
) -> tuple[str, str]:
    """Return human-readable (template_label, voice_label) for version-tree root cards."""
    from scripts.video_schemes import FLAT_STYLES, FRAMEVIDEO_STYLES, LANSHU_STYLES, MARKMAP_STYLES, PIXEL_STYLES

    sid_l = str(effective_skill_id or "").strip().lower()
    variant = str(overlay.get("variant") or "").strip().lower()
    card_variant = str(overlay.get("card_variant") or "").strip().lower()

    if modality == "video":
        if sid_l == "copy-pixel-explainer":
            vname = PIXEL_STYLES.get(variant, PIXEL_STYLES["arcade"])[0]
            tpl_label = f"像素风 · {vname}"
        elif sid_l in ("copy-lanshu-explainer", "workshop-timeline-lanshu"):
            vname = LANSHU_STYLES.get(variant, LANSHU_STYLES["editorial"])[0]
            tpl_label = f"信息图 · {vname}"
        elif sid_l in ("workshop-timeline-markmap", "copy-markmap-mindmap-video"):
            tpl_label = MARKMAP_STYLES["mindmap"][0]
        elif sid_l in ("workshop-timeline-flat", "copy-flat-vector-video"):
            tpl_label = FLAT_STYLES["vector"][0]
        elif sid_l == "copy-framevideo-compositor":
            pmode = "经典模式" if str(overlay.get("packaging_mode") or "") == "classic" else "增强包装"
            tpl_label = f"{FRAMEVIDEO_STYLES['presenter'][0]} · {pmode}"
        elif sid_l == "workshop-media-video-local":
            tpl_label = "本机快速合片"
        else:
            tpl_label = re.sub(r"[（(]副本[^）)]*[）)]", "", str(skill_name or "短视频")).strip() or "短视频"

        voice_raw = str(overlay.get("voice") or "").strip().lower()
        if sid_l == "workshop-media-video-local":
            voice_label = "0 AI · FFmpeg"
        elif voice_raw == "custom_audio":
            voice_label = "自录配音"
        elif voice_raw.startswith("chanjing"):
            voice_label = "蝉镜音频"
        elif overlay.get("reuse_audio"):
            voice_label = "复用原配音"
        else:
            voice_label = "MiniMax"
        return tpl_label, voice_label

    card_names = {
        "editorial": "杂志留白 · 3:4 组图",
        "grid": "商务网格 · 干货卡",
        "moments_card": "朋友圈 · 金句卡",
        "wechat_full": "公众号 · 封面与信息卡",
    }
    tpl_label = card_names.get(card_variant) or re.sub(r"[（(]副本[^）)]*[）)]", "", str(skill_name or "图文卡片")).strip() or "图文卡片"
    return tpl_label, ""


def _list_unified_templates(app, db, user: User, modality: str) -> list[dict[str, Any]]:
    """Aggregate platform published templates + user's personal templates for Unified Media Studio.

    Expands multi-style skills into exact 1-to-1 legacy effect template cards (17 video + 4 card)
    in strict Server mode order (像素风 -> 信息图 -> 思维导图 -> 平涂矢量 -> 数字人口播 -> 本机快速合片),
    attaches official Server MP4 style demos directly, and includes built-in official baselines for
    pixel & digital-human skills so they are never gated behind manual Skill Studio publishing.
    Strictly excludes `workshop-style-clone-local` per user decision.
    """
    from scripts.video_schemes import FLAT_STYLES, FRAMEVIDEO_STYLES, LANSHU_STYLES, MARKMAP_STYLES, PIXEL_STYLES
    from .studio import list_official_baseline_video_skills

    published_studio = list_studio_skills(db, only_published=True)
    published_ids = {str(ps.get("id") or "").lower() for ps in published_studio}

    # Include official baseline video skills (copy-pixel-explainer, copy-framevideo-compositor)
    # whenever they are not yet published in Skill Studio DB so the 17-item Server parity catalog is always complete.
    baseline_additions: list[dict[str, Any]] = []
    if modality == "video":
        for bs in list_official_baseline_video_skills():
            if str(bs.get("id") or "").lower() not in published_ids:
                baseline_additions.append(bs)

    all_studio = [*published_studio, *baseline_additions]

    # Deduplicate timeline pilot templates when the corresponding Skill Studio copy is already published
    published_tl_schemes: set[str] = set()
    for ps in all_studio:
        ck = str(ps.get("compiler_kind") or "").lower()
        ps_id = str(ps.get("id") or "").lower()
        if ck == "timeline_flat" or ps_id == "copy-flat-vector-video":
            published_tl_schemes.add("flat")
        elif ck == "timeline_markmap" or ps_id == "copy-markmap-mindmap-video":
            published_tl_schemes.add("markmap")
        elif ck == "timeline_lanshu" or ps_id == "copy-lanshu-explainer":
            published_tl_schemes.add("lanshu")
    deduped_pilots = [
        s for s in PILOT_SKILLS
        if not (
            str(s.get("id") or "").startswith("workshop-timeline-")
            and str(s.get("id") or "").removeprefix("workshop-timeline-") in published_tl_schemes
        )
    ]
    all_platform = [
        s for s in [*deduped_pilots, *all_studio]
        if str(s.get("id") or "") not in EXCLUDED_MAIN_SKILL_IDS
    ]
    demo_map = ensure_default_demos(app.state.data_dir, db, user.id, all_platform)

    def _matches_modality(skill: dict[str, Any]) -> bool:
        outs = [str(x).lower() for x in ((skill.get("tags") or {}).get("output_modalities") or [])]
        sid = str(skill.get("id") or "").lower()
        if modality == "video":
            return (
                any("video" in o for o in outs)
                or "video" in sid
                or "pixel" in sid
                or "lanshu" in sid
                or "timeline-" in sid
                or "markmap" in sid
                or "flat" in sid
            )
        return any(k in o for o in outs for k in ("card", "image", "cover")) or "card" in sid or "cover" in sid

    out: list[dict[str, Any]] = []
    for s in all_platform:
        if not _matches_modality(s):
            continue
        sid = str(s["id"])
        sid_l = sid.lower()
        ck = str(s.get("compiler_kind") or "").lower()
        demos = demo_map.get(sid, [])
        default_demo = next((d for d in demos if d.get("is_default")), demos[0] if demos else None)

        if modality == "video":
            if sid_l == "copy-pixel-explainer" or ck == "pixel_jaycen":
                for v_idx, (var_key, (var_name, var_desc)) in enumerate(PIXEL_STYLES.items()):
                    disp = f"像素风 · {var_name}"
                    srv_demo = _build_server_style_video_demo("pixel", var_key, disp, var_desc)
                    out.append({
                        **s,
                        "id": f"{sid}:{var_key}",
                        "base_skill_id": sid,
                        "template_group": "像素风",
                        "default_variant": var_key,
                        "engine_scheme": "pixel",
                        "name": disp,
                        "summary": var_desc,
                        "input_schema": _build_effect_input_schema(kind="pixel"),
                        "is_customer_skill": False,
                        "demos": [srv_demo],
                        "default_demo": srv_demo,
                        "demo_count": 1,
                        "_sort_order": (_VIDEO_GROUP_SORT_ORDER["像素风"], v_idx),
                    })
                continue
            if sid_l in ("copy-lanshu-explainer", "workshop-timeline-lanshu") or ck == "timeline_lanshu":
                for v_idx, (var_key, (var_name, var_desc)) in enumerate(LANSHU_STYLES.items()):
                    disp = f"信息图 · {var_name}"
                    srv_demo = _build_server_style_video_demo("lanshu", var_key, disp, var_desc)
                    out.append({
                        **s,
                        "id": f"{sid}:{var_key}",
                        "base_skill_id": sid,
                        "template_group": "信息图",
                        "default_variant": var_key,
                        "engine_scheme": "lanshu",
                        "name": disp,
                        "summary": var_desc,
                        "input_schema": _build_effect_input_schema(kind="lanshu"),
                        "is_customer_skill": False,
                        "demos": [srv_demo],
                        "default_demo": srv_demo,
                        "demo_count": 1,
                        "_sort_order": (_VIDEO_GROUP_SORT_ORDER["信息图"], v_idx),
                    })
                continue
            if sid_l in ("workshop-timeline-flat", "copy-flat-vector-video") or ck == "timeline_flat":
                var_name, var_desc = FLAT_STYLES["vector"]
                srv_demo = _build_server_style_video_demo("flat", "vector", var_name, var_desc)
                out.append({
                    **s,
                    "id": sid,
                    "base_skill_id": sid,
                    "template_group": "平涂矢量",
                    "default_variant": "vector",
                    "engine_scheme": "flat",
                    "name": var_name,
                    "summary": var_desc,
                    "input_schema": _build_effect_input_schema(kind="flat"),
                    "is_customer_skill": False,
                    "demos": [srv_demo],
                    "default_demo": srv_demo,
                    "demo_count": 1,
                    "_sort_order": (_VIDEO_GROUP_SORT_ORDER["平涂矢量"], 0),
                })
                continue
            if sid_l in ("workshop-timeline-markmap", "copy-markmap-mindmap-video") or ck == "timeline_markmap":
                var_name, var_desc = MARKMAP_STYLES["mindmap"]
                srv_demo = _build_server_style_video_demo("markmap", "mindmap", var_name, var_desc)
                out.append({
                    **s,
                    "id": sid,
                    "base_skill_id": sid,
                    "template_group": "思维导图",
                    "default_variant": "mindmap",
                    "engine_scheme": "markmap",
                    "name": var_name,
                    "summary": var_desc,
                    "input_schema": _build_effect_input_schema(kind="markmap"),
                    "is_customer_skill": False,
                    "demos": [srv_demo],
                    "default_demo": srv_demo,
                    "demo_count": 1,
                    "_sort_order": (_VIDEO_GROUP_SORT_ORDER["思维导图"], 0),
                })
                continue
            if sid_l == "copy-framevideo-compositor" or ck == "framevideo_polish":
                var_name, var_desc = FRAMEVIDEO_STYLES["presenter"]
                out.append({
                    **s,
                    "id": sid,
                    "base_skill_id": sid,
                    "template_group": "数字人口播",
                    "default_variant": "presenter",
                    "engine_scheme": "framevideo",
                    "name": var_name,
                    "summary": f"{var_desc}（支持默认增强包装模式：字幕/重点贴片/-16 LUFS 响度归一，额外 0 蝉豆）",
                    "input_schema": _build_effect_input_schema(kind="framevideo"),
                    "is_customer_skill": False,
                    "demos": demos,
                    "default_demo": default_demo,
                    "demo_count": len(demos),
                    "_sort_order": (_VIDEO_GROUP_SORT_ORDER["数字人口播"], 0),
                })
                continue
            if sid_l == "workshop-media-video-local":
                out.append({
                    **s,
                    "id": sid,
                    "base_skill_id": sid,
                    "template_group": "本机快速合片",
                    "default_variant": "default",
                    "engine_scheme": "",
                    "name": "短视频合成与二次加工 · 本机 FFmpeg",
                    "input_schema": _build_effect_input_schema(kind="ffmpeg_local"),
                    "is_customer_skill": False,
                    "demos": demos,
                    "default_demo": default_demo,
                    "demo_count": len(demos),
                    "_sort_order": (_VIDEO_GROUP_SORT_ORDER["本机快速合片"], 0),
                })
                continue
        else:
            if sid_l == "copy-guizang-social-card" or ck == "guizang_html_card":
                out.append({
                    **s,
                    "id": f"{sid}:editorial",
                    "base_skill_id": sid,
                    "template_group": "杂志留白",
                    "default_variant": "editorial",
                    "name": "杂志留白 · 3:4 竖版组图",
                    "summary": "克制留白、纤细分割线与社论级字距，适合观点、故事与专业顾问小红书/图文贴组图",
                    "input_schema": _build_effect_input_schema(kind="editorial"),
                    "is_customer_skill": False,
                    "demos": demos,
                    "default_demo": default_demo,
                    "demo_count": len(demos),
                })
                continue
            if sid_l == "workshop-social-card-local":
                card_variants = [
                    ("grid", "商务网格", "商务网格 · 结构化干货卡", "结构网格、强对比大字与清晰模块卡，适合干货拆解、对比清单与方法论"),
                    ("moments_card", "朋友圈", "朋友圈 · 单图金句卡", "适合朋友圈高频发布的精炼金句单图或轻量组图，支持一键切换单卡/组图"),
                    ("wechat_full", "公众号", "公众号 · 双比例封面对 + 正文信息卡", "同步生成 2.35:1 主封面、1:1 方图封面与正文结构化信息卡"),
                ]
                for cv_key, cv_grp, cv_name, cv_desc in card_variants:
                    out.append({
                        **s,
                        "id": f"{sid}:{cv_key}",
                        "base_skill_id": sid,
                        "template_group": cv_grp,
                        "default_variant": cv_key,
                        "name": cv_name,
                        "summary": cv_desc,
                        "input_schema": _build_effect_input_schema(kind=cv_key),
                        "is_customer_skill": False,
                        "demos": demos,
                        "default_demo": default_demo,
                        "demo_count": len(demos),
                    })
                continue

        out.append({
            **s,
            "base_skill_id": sid,
            "template_group": "其他模板",
            "default_variant": "",
            "input_schema": _build_effect_input_schema(kind="ffmpeg_local" if modality == "video" else "editorial"),
            "is_customer_skill": False,
            "demos": demos,
            "default_demo": default_demo,
            "demo_count": len(demos),
            "_sort_order": (_VIDEO_GROUP_SORT_ORDER["其他模板"], len(out)),
        })

    if modality == "video":
        out.sort(key=lambda item: item.get("_sort_order", (99, 0)))
        for item in out:
            item.pop("_sort_order", None)

    for cs in list_visible_customer_skills(db, user, resolve_any_workshop_skill):
        if str(cs.get("parent_skill_id") or "") in EXCLUDED_MAIN_SKILL_IDS:
            continue
        if not _matches_modality(cs):
            continue
        own_demos = (
            ensure_skill_demos_covers(app.state.data_dir, db, user.id, cs["id"])
            if db is not None
            else get_skill_demos(db, cs["id"], data_dir=app.state.data_dir)
        )
        demos = own_demos or demo_map.get(str(cs.get("parent_skill_id") or ""), [])
        default_demo = next((d for d in demos if d.get("is_default")), demos[0] if demos else None)
        out.insert(0, {
            **cs,
            "base_skill_id": str(cs.get("parent_skill_id") or cs["id"]),
            "template_group": "我的常用",
            "is_customer_skill": True,
            "demos": demos,
            "default_demo": default_demo,
            "demo_count": len(demos),
        })
    return out


# ---------- Request Models ----------


class BrandVisualUpdateReq(BaseModel):
    enabled: bool | None = None
    primary_color: str | None = None
    surface_mode: str | None = None
    layout_archetype: str | None = None


class PersonalTemplatePatchReq(BaseModel):
    name: str | None = None
    summary: str | None = None


class CreateRootNodeReq(BaseModel):
    modality: str = Field(default="card")
    draft_version: int | None = None
    skill_id: str | None = None
    style_overlay: dict[str, Any] = Field(default_factory=dict)
    custom_instructions: str = ""
    force_server_fallback: bool = False


class RestyleNodeReq(BaseModel):
    brand_primary_color: str | None = None
    brand_surface_mode: str | None = None
    layout_archetype: str | None = None
    font_scale: float | None = None
    safe_area: str | None = None
    theme: str | None = None
    style_reference_id: str | None = None
    change_summary: str | None = None
    force_server_fallback: bool = False


class RefineNodeReq(BaseModel):
    feedback_text: str = Field(min_length=1, max_length=4000)
    force_server_fallback: bool = False


class ExportFinalsReq(BaseModel):
    preset_ids: list[str] = Field(default_factory=list)
    custom_spec: dict[str, Any] | None = None
    force: bool = False
    force_server_fallback: bool = False


class DeliverExportReq(BaseModel):
    mark_publish_post_id: str | None = None


class SaveNodeTemplateReq(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    summary: str = ""
    pin_demo: bool = True


class RetryMediaReq(BaseModel):
    ignore_cache: bool = False


class PrePublishExportReq(BaseModel):
    platform: str
    account_id: str | None = None
    planned_at: str | None = None
    mode: str = Field(default="draft", pattern="^(draft|publish)$")
    schedule_mode: str | None = None
    prepublish_lead_minutes: int | None = None
    platform_options: dict[str, Any] = Field(default_factory=dict)
    title: str = ""
    tags: list[str] = Field(default_factory=list)
    comment: str | None = None


class UpdatePrePublishReq(BaseModel):
    planned_at: str | None = None
    mode: str | None = Field(default=None, pattern="^(draft|publish)$")
    account_id: str | None = None


class ExportAndPrePublishReq(BaseModel):
    preset_id: str
    platform: str | None = None
    account_id: str | None = None
    planned_at: str | None = None
    mode: str = Field(default="draft", pattern="^(draft|publish)$")
    schedule_mode: str | None = None
    prepublish_lead_minutes: int | None = None
    platform_options: dict[str, Any] = Field(default_factory=dict)
    title: str = ""
    tags: list[str] = Field(default_factory=list)
    comment: str | None = None
    force_server_fallback: bool = False


# ---------- Route Registration ----------


def register_media_tree_routes(app, get_db, current, audit):
    """Register Unified Media Studio + Personal Brand Visual APIs (available to ALL logged-in users)."""

    @app.get("/api/me/brand-visual")
    def get_my_brand_visual(user: User = Depends(current), db=Depends(get_db)):
        bv = get_user_brand_visual(db, user)
        my_templates = []
        for cs in list_visible_customer_skills(db, user, resolve_any_workshop_skill):
            if str(cs.get("owner_id") or "") == user.id or user.role == "admin":
                own_demos = (
            ensure_skill_demos_covers(app.state.data_dir, db, user.id, cs["id"])
            if db is not None
            else get_skill_demos(db, cs["id"], data_dir=app.state.data_dir)
        )
                parent_demos = get_skill_demos(db, str(cs.get("parent_skill_id") or ""), data_dir=app.state.data_dir)
                demos = own_demos or parent_demos
                default_demo = next((d for d in demos if d.get("is_default")), demos[0] if demos else None)
                my_templates.append({
                    **cs,
                    "demos": demos,
                    "default_demo": default_demo,
                })
        return {
            **bv,
            "color_presets": BRAND_COLOR_PRESETS,
            "layout_archetypes": [{"id": k, "label": v} for k, v in LAYOUT_ARCHETYPES.items()],
            "my_templates": my_templates,
        }

    @app.put("/api/me/brand-visual")
    def update_my_brand_visual(req: BrandVisualUpdateReq, user: User = Depends(current), db=Depends(get_db)):
        res = save_user_brand_visual(
            db,
            user,
            primary_color=req.primary_color,
            surface_mode=req.surface_mode,
            layout_archetype=req.layout_archetype,
            enabled=req.enabled,
        )
        audit(db, user, "更新个人默认品牌视觉配置", _brand_visual_record_id(user.id))
        return res

    @app.patch("/api/me/templates/{template_id}")
    def patch_my_template(template_id: str, req: PersonalTemplatePatchReq, user: User = Depends(current), db=Depends(get_db)):
        row = db.get(Record, template_id)
        if not row or row.kind != CUSTOMER_SKILL_KIND:
            raise HTTPException(404, "常用模板不存在")
        if user.role != "admin" and row.owner_id != user.id:
            raise HTTPException(403, "仅可管理本人收藏的常用模板")
        p = dict(row.payload or {})
        if req.name is not None and req.name.strip():
            p["name"] = req.name.strip()[:80]
        if req.summary is not None:
            p["summary"] = req.summary.strip()[:240]
        p["updated_at"] = now()
        row.payload = p
        flag_modified(row, "payload")
        row.updated_at = p["updated_at"]
        db.commit()
        audit(db, user, "更新我的常用模板", template_id)
        return p

    @app.delete("/api/me/templates/{template_id}")
    def delete_my_template(template_id: str, user: User = Depends(current), db=Depends(get_db)):
        row = db.get(Record, template_id)
        if not row or row.kind != CUSTOMER_SKILL_KIND:
            raise HTTPException(404, "常用模板不存在")
        if user.role != "admin" and row.owner_id != user.id:
            raise HTTPException(403, "仅可删除本人收藏的常用模板")
        db.delete(row)
        db.commit()
        audit(db, user, "删除我的常用模板", template_id)
        return {"ok": True, "deleted": template_id}

    @app.post("/api/media-studio/custom-audio")
    async def upload_media_studio_custom_audio(
        audio: UploadFile = File(...),
        srt: UploadFile | None = File(default=None),
        user: User = Depends(current),
    ):
        """Upload custom narration audio (MP3/WAV/M4A/AAC/FLAC <=200MB) and optional .srt subtitle (<=2MB)."""
        allowed_exts = {".mp3", ".wav", ".m4a", ".aac", ".flac"}
        a_name = Path(str(audio.filename or "narration.mp3")).name
        a_ext = Path(a_name).suffix.lower()
        if a_ext not in allowed_exts:
            raise HTTPException(422, f"不支持的自录音频格式（{a_ext or '未知'}），仅支持 MP3 / WAV / M4A / AAC / FLAC")
        raw_audio = await audio.read()
        if not raw_audio or len(raw_audio) > 200 * 1024 * 1024:
            raise HTTPException(422, "自录音频文件为空或超过 200 MB 上限")
        assets_dir = Path(app.state.data_dir) / "assets"
        assets_dir.mkdir(parents=True, exist_ok=True)
        audio_asset_id = f"caud-{uid()[:14]}{a_ext}"
        (assets_dir / audio_asset_id).write_bytes(raw_audio)

        srt_asset_id = ""
        srt_name = ""
        if srt is not None and srt.filename:
            raw_srt = await srt.read()
            if len(raw_srt) > 2 * 1024 * 1024:
                raise HTTPException(422, "配套字幕 .srt 文件超过 2 MB 上限")
            if raw_srt:
                srt_name = Path(str(srt.filename)).name
                srt_asset_id = f"csrt-{uid()[:14]}.srt"
                (assets_dir / srt_asset_id).write_bytes(raw_srt)
        return {
            "audio_asset_id": audio_asset_id,
            "audio_name": a_name,
            "srt_asset_id": srt_asset_id,
            "srt_name": srt_name,
        }

    @app.post("/api/media-studio/style-reference")
    async def upload_media_studio_style_ref(
        file: UploadFile = File(...),
        user: User = Depends(current),
        db=Depends(get_db),
    ):
        """Extract dominant brand palette from a reference image (0-AI color extraction; no clone-card generation)."""
        raw = await file.read()
        if not raw or len(raw) > 12 * 1024 * 1024:
            raise HTTPException(422, "参考图文件无效或超过 12 MB")
        prof = analyze_and_store_style_reference(
            app.state.data_dir,
            db,
            user.id,
            raw,
            file.filename or "ref.png",
        )
        return prof

    @app.get("/api/media-studio/drafts/{draft_id}/tree")
    def get_draft_media_tree(
        draft_id: str,
        modality: str = "card",
        version: int | None = None,
        user: User = Depends(current),
        db=Depends(get_db),
    ):
        mod = "video" if str(modality or "card").lower() == "video" else "card"
        draft = _ensure_draft_access(db, user, draft_id)
        dp = draft.payload or {}
        eff_ver = int(version if version is not None else (dp.get("version") or 1))
        draft_skill = str(dp.get("skill") or "")
        nodes = _list_draft_tree_nodes(db, draft_id, eff_ver, mod)

        presets = [p for p in PLATFORM_EXPORT_PRESETS if p["modality"] == ("video" if mod == "video" else "image")]
        default_preset_id = DRAFT_SKILL_DEFAULT_PRESET.get(
            (draft_skill, mod),
            "douyin_portrait_1080p" if mod == "video" else "xhs_cards_3x4",
        )
        relay_bus = getattr(app.state, "relay_bus", None)
        ws_nodes = list_workshop_nodes(db, user=user, relay_bus=relay_bus)
        active_agent_info = next((n for n in ws_nodes if n.get("workshop_ready")), None)
        brand_visual = get_user_brand_visual(db, user)
        templates = _list_unified_templates(app, db, user, mod)

        return {
            "draft": {
                "id": draft.id,
                "ip_id": draft.ip_id or "",
                "title": str(dp.get("cover") or dp.get("title") or "未命名稿件"),
                "version": eff_ver,
                "skill": draft_skill,
                "approved_version": dp.get("approved_version"),
                "body_preview": str(dp.get("content") or dp.get("body") or "")[:240],
                "recommended_preset_id": default_preset_id,
                "recommended_platform": PRESET_TO_SCHEDULE_PLATFORM.get(default_preset_id, "小红书" if mod == "card" else "抖音"),
            },
            "modality": mod,
            "nodes": nodes,
            "active_agent": active_agent_info,
            "presets": presets,
            "default_preset_id": default_preset_id,
            "brand_visual": brand_visual,
            "color_presets": BRAND_COLOR_PRESETS,
            "layout_archetypes": [{"id": k, "label": v} for k, v in LAYOUT_ARCHETYPES.items()],
            "card_themes": list(CARD_THEMES.values()),
            "video_themes": list(VIDEO_THEMES.values()),
            "templates": templates,
        }

    @app.post("/api/media-studio/drafts/{draft_id}/nodes")
    def create_root_media_node(
        draft_id: str,
        req: CreateRootNodeReq,
        user: User = Depends(current),
        db=Depends(get_db),
    ):
        mod = "video" if str(req.modality or "card").lower() == "video" else "card"
        draft = _ensure_draft_access(db, user, draft_id)
        dp = draft.payload or {}
        eff_ver = int(req.draft_version if req.draft_version is not None else (dp.get("version") or 1))
        draft_skill = str(dp.get("skill") or "")
        title = str(dp.get("cover") or dp.get("title") or "未命名稿件").strip()
        body = str(dp.get("content") or dp.get("body") or title).strip()

        # Inherit personal default brand visual when enabled and not explicitly overridden
        bv = get_user_brand_visual(db, user)
        overlay = dict(req.style_overlay or {})
        if bv.get("enabled"):
            overlay.setdefault("brand_primary_color", bv["primary_color"])
            overlay.setdefault("brand_surface_mode", bv["surface_mode"])
            overlay.setdefault("layout_archetype", bv["layout_archetype"])

        # Resolve selected template (supports composite `<skill_id>:<variant>` effect IDs + personal templates)
        raw_chosen_id = str(req.skill_id or "").strip()
        chosen_skill_id = raw_chosen_id
        preset_variant = ""
        if ":" in raw_chosen_id and not raw_chosen_id.startswith("cs-"):
            base_part, var_part = raw_chosen_id.split(":", 1)
            if base_part.strip() and var_part.strip():
                chosen_skill_id = base_part.strip()
                preset_variant = var_part.strip()
        if chosen_skill_id in EXCLUDED_MAIN_SKILL_IDS:
            raise HTTPException(422, "参考图仿版卡片暂未接入主流程")
        if preset_variant:
            if mod == "video":
                overlay.setdefault("variant", preset_variant)
            else:
                overlay.setdefault("card_variant", preset_variant)
                if preset_variant in ("editorial", "grid"):
                    overlay.setdefault("layout_archetype", "editorial_framed" if preset_variant == "editorial" else "grid_structured")
                elif preset_variant == "moments_card":
                    overlay.setdefault("deck_format", "moments_square_1x1")
                elif preset_variant == "wechat_full":
                    overlay.setdefault("deck_format", "wechat_mp_cover")
        skill_name = "图文卡片 · 本机极速出图" if mod == "card" else "像素风 · 街机闯关"
        effective_skill_id = chosen_skill_id or ("workshop-social-card-local" if mod == "card" else "workshop-media-video-local")
        if chosen_skill_id:
            resolved = resolve_any_workshop_skill(db, chosen_skill_id)
            if resolved:
                skill_name = str(resolved.get("name") or skill_name)
                if resolved.get("is_customer_skill") and isinstance(resolved.get("overlay"), dict):
                    merged_ov = dict(resolved["overlay"])
                    merged_ov.update({k: v for k, v in overlay.items() if v is not None and v != ""})
                    overlay = merged_ov
                    effective_skill_id = str(resolved.get("parent_skill_id") or effective_skill_id)

        # Validate digital-human presenter input contract (matches PixelMediaPanel rules)
        if effective_skill_id == "copy-framevideo-compositor":
            req_voice = str(overlay.get("voice") or "").strip().lower()
            if req_voice == "custom_audio":
                raise HTTPException(422, "数字人口播暂不支持自录配音，请改选 MiniMax 音频或蝉镜音频")
            if overlay.get("transition_person"):
                raise HTTPException(422, "数字人口播不支持叠加数字人转场")
            overlay.setdefault("packaging_mode", "enhanced")

        # Validate Chanjing main-site voice (source=1) restriction on animation schemes
        if str(overlay.get("voice") or "").strip().lower() == "chanjing" and int(overlay.get("chanjing_voice_source") or 0) == 1:
            if effective_skill_id != "copy-framevideo-compositor":
                raise HTTPException(422, "蝉镜主站个人音色（source=1）仅支持数字人口播，动画方案请改选公共音色或 OpenAPI 定制音色")

        # Pull palette from style_reference_id if provided
        if overlay.get("style_reference_id"):
            ref_prof = load_style_reference_profile(db, str(overlay["style_reference_id"]))
            if ref_prof and ref_prof.get("primary_color"):
                overlay["brand_primary_color"] = ref_prof["primary_color"]
                if ref_prof.get("tone_mode"):
                    overlay["brand_surface_mode"] = ref_prof["tone_mode"]

        default_preset = DRAFT_SKILL_DEFAULT_PRESET.get(
            (draft_skill, mod),
            "douyin_portrait_1080p" if mod == "video" else "xhs_cards_3x4",
        )
        preset_obj = PLATFORM_PRESETS_BY_ID.get(default_preset) or {}
        overlay.setdefault("deck_format", preset_obj.get("deck_format") or "xhs_3x4")
        overlay.setdefault("aspect_ratio", preset_obj.get("aspect_ratio") or "9:16")
        overlay.setdefault("font_scale", 1.0)
        overlay.setdefault("safe_area", preset_obj.get("safe_area") or "none")
        overlay.setdefault("theme", "arcade" if mod == "video" else "bone_vermilion")

        manifest = _build_initial_content_manifest(title=title, body=body, modality=mod, max_items=5)
        tl_scheme = _resolve_timeline_scheme_for_skill(db, effective_skill_id) if mod == "video" else None
        if tl_scheme or effective_skill_id == "copy-framevideo-compositor":
            overlay["aspect_ratio"] = "16:9"
        template_label, voice_label = _resolve_root_node_display_meta(mod, effective_skill_id, skill_name, overlay)
        aspect_label = str(overlay.get("aspect_ratio") or ("16:9" if mod == "video" else "3:4"))
        base_summary = " · ".join(p for p in (template_label, voice_label, aspect_label if mod == "video" else "") if p)
        ai_invoked = False
        change_summary = base_summary or template_label
        deferred_semantic_fb = ""
        if req.custom_instructions.strip():
            overlay["custom_instructions"] = req.custom_instructions.strip()[:500]
            if not is_visual_only_feedback(req.custom_instructions):
                if tl_scheme:
                    deferred_semantic_fb = req.custom_instructions.strip()
                    ai_invoked = True
                    change_summary = f"{template_label} · {req.custom_instructions.strip()[:28]}"
                else:
                    manifest, change_summary, ai_invoked = _apply_semantic_adjustment(app, db, manifest, req.custom_instructions)
            else:
                delta, csum = parse_feedback_to_overlay_delta(req.custom_instructions, base_skill={"id": effective_skill_id})
                if delta.get("style_tokens"):
                    st_tok = delta["style_tokens"]
                    if st_tok.get("primary_color"):
                        overlay["brand_primary_color"] = st_tok["primary_color"]
                    if st_tok.get("tone_mode"):
                        overlay["brand_surface_mode"] = st_tok["tone_mode"]
                change_summary = f"{template_label}（{_format_delta_summary(csum, req.custom_instructions[:24])}）"

        existing = _list_draft_tree_nodes(db, draft_id, eff_ver, mod)
        # Support `reuse_audio` by copying saved narration.wav & captions.json from latest sibling node
        reuse_bundle_src: dict[str, Any] | None = None
        if tl_scheme and overlay.get("reuse_audio"):
            for prev_n in reversed(existing):
                tb = prev_n.get("timeline_bundle")
                if isinstance(tb, dict) and tb.get("bundle_job_id"):
                    reuse_bundle_src = tb
                    break
        version_label = _next_version_label(existing, "")
        node_id = f"mtn-{uid()[:12]}"
        job_id = f"ws-{uid()[:12]}"
        demo_spec = resolve_render_spec(
            render_tier="demo",
            modality="video" if mod == "video" else "image",
            deck_format=str(overlay.get("deck_format") or "xhs_3x4"),
            aspect_ratio="16:9" if tl_scheme else str(overlay.get("aspect_ratio") or "9:16"),
        )
        relay_bus = getattr(app.state, "relay_bus", None)
        best_agent = None if req.force_server_fallback else _pick_best_online_agent(db, user, relay_bus=relay_bus)
        _require_agent_or_explicit_fallback(best_agent, force_server_fallback=bool(req.force_server_fallback))
        palette = derive_semantic_palette(
            str(overlay.get("brand_primary_color") or "#226448"),
            tone_mode=str(overlay.get("brand_surface_mode") or "light"),
        )
        ts = now()

        if tl_scheme:
            # Non-blocking fast return: prepare cloud TTS + AI director + timeline bundle in background thread
            payload = {
                "node_id": node_id,
                "parent_node_id": "",
                "version_label": version_label,
                "draft_id": draft_id,
                "draft_version": eff_ver,
                "modality": mod,
                "skill_id": chosen_skill_id or effective_skill_id,
                "effective_skill_id": effective_skill_id,
                "skill_name": skill_name,
                "template_label": template_label,
                "voice_label": voice_label,
                "timeline_scheme": tl_scheme,
                "timeline_bundle": None,
                "channel_type": "initial",
                "ai_invoked": ai_invoked,
                "tts_reused": False,
                "execution_mode": "local_agent" if best_agent is not None else "server_fallback",
                "agent_node_id": best_agent.id if best_agent is not None else "",
                "agent_node_name": best_agent.name if best_agent is not None else "",
                "agent_local_port": int((best_agent.capabilities_json or {}).get("local_port") or 18899) if best_agent is not None else 18899,
                "feedback_text": req.custom_instructions.strip(),
                "change_summary": change_summary,
                "content_manifest": manifest,
                "style_overlay": overlay,
                "palette": palette,
                "demo_render_spec": demo_spec,
                "demo_job_id": "",
                "demo_status": "preparing",
                "demo_stage": "preparing",
                "demo_stage_label": "正在云端准备配音、分镜与舞台资源…",
                "demo_percent": 5,
                "demo_elapsed_ms": 0,
                "demo_outputs": [],
                "demo_error": None,
                "final_exports": [],
                "saved_template_id": "",
                "created_by": user.id,
                "created_at": ts,
                "updated_at": ts,
            }
            db.add(Record(id=node_id, kind=TREE_NODE_KIND, owner_id=user.id, payload=payload, created_at=ts, updated_at=ts))
            db.commit()
            audit(db, user, f"统一媒体工作台异步准备小样 ({mod} {version_label})", node_id)
            _start_async_timeline_node_prep(
                app,
                user_id=user.id,
                node_id=node_id,
                job_id=job_id,
                draft_id=draft_id,
                version_label=version_label,
                modality=mod,
                effective_skill_id=effective_skill_id,
                skill_name=skill_name,
                tl_scheme=tl_scheme,
                title=title,
                body=body,
                manifest=manifest,
                style_overlay=overlay,
                demo_spec=demo_spec,
                force_server_fallback=bool(req.force_server_fallback),
                existing_timeline_bundle=reuse_bundle_src,
                rebuild_storyboard=bool(reuse_bundle_src),
                deferred_semantic_feedback=deferred_semantic_fb,
            )
            return {"node": payload, "nodes": _list_draft_tree_nodes(db, draft_id, eff_ver, mod)}

        media_refs: list[dict[str, Any]] = []
        saved_tl_bundle: dict[str, Any] | None = None
        plan = _compile_plan_from_manifest(
            job_id=job_id,
            modality=mod,
            skill_id=effective_skill_id,
            content_manifest=manifest,
            style_overlay=overlay,
            render_spec=demo_spec,
        )

        if best_agent is not None:
            job_payload = _dispatch_plan_to_local_agent(
                app,
                db,
                user,
                node=best_agent,
                plan=plan,
                title=f"{title} · 小样 {version_label}",
                skill_id=effective_skill_id,
                skill_name=skill_name,
                render_spec=demo_spec,
                modality=mod,
                draft_id=draft_id,
                tree_node_id=node_id,
                media_refs=media_refs,
            )
            exec_mode = "local_agent"
            demo_status = "queued"
            demo_percent = 10
            demo_elapsed_ms = 0
            demo_outputs: list[dict[str, Any]] = []
            demo_job_id = job_payload["job_id"]
            agent_id = best_agent.id
            agent_name = best_agent.name
            agent_port = int((best_agent.capabilities_json or {}).get("local_port") or 18899)
        else:
            demo_outputs, demo_elapsed_ms = _execute_plan_server_fallback(
                app.state.data_dir,
                node_id=node_id,
                run_id="demo",
                plan=plan,
                media_refs=media_refs,
            )
            exec_mode = "server_fallback"
            demo_status = "succeeded"
            demo_percent = 100
            demo_job_id = ""
            agent_id = ""
            agent_name = ""
            agent_port = 18899

        payload = {
            "node_id": node_id,
            "parent_node_id": "",
            "version_label": version_label,
            "draft_id": draft_id,
            "draft_version": eff_ver,
            "modality": mod,
            "skill_id": chosen_skill_id or effective_skill_id,
            "effective_skill_id": effective_skill_id,
            "skill_name": skill_name,
            "template_label": template_label,
            "voice_label": voice_label,
            "timeline_scheme": tl_scheme or "",
            "timeline_bundle": saved_tl_bundle,
            "channel_type": "initial",
            "ai_invoked": ai_invoked,
            "tts_reused": False,
            "execution_mode": exec_mode,
            "agent_node_id": agent_id,
            "agent_node_name": agent_name,
            "agent_local_port": agent_port,
            "feedback_text": req.custom_instructions.strip(),
            "change_summary": change_summary,
            "content_manifest": manifest,
            "style_overlay": overlay,
            "palette": palette,
            "demo_render_spec": demo_spec,
            "demo_job_id": demo_job_id,
            "demo_status": demo_status,
            "demo_percent": demo_percent,
            "demo_elapsed_ms": demo_elapsed_ms,
            "demo_outputs": demo_outputs,
            "final_exports": [],
            "saved_template_id": "",
            "created_by": user.id,
            "created_at": ts,
            "updated_at": ts,
        }
        db.add(Record(id=node_id, kind=TREE_NODE_KIND, owner_id=user.id, payload=payload, created_at=ts, updated_at=ts))
        db.commit()
        audit(db, user, f"统一媒体工作台生成小样 ({mod} {version_label})", node_id)
        return {"node": payload, "nodes": _list_draft_tree_nodes(db, draft_id, eff_ver, mod)}

    def _spawn_child_node(
        db,
        user: User,
        parent_row: Record,
        *,
        channel_type: str,
        ai_invoked: bool,
        tts_reused: bool,
        new_manifest: dict[str, Any],
        new_overlay: dict[str, Any],
        feedback_text: str,
        change_summary: str,
        force_server_fallback: bool = False,
        rebuild_storyboard: bool = False,
        rebuild_bundle_only: bool = False,
        deferred_semantic_feedback: str = "",
        ts_comment_count: int = 0,
    ) -> dict[str, Any]:
        pp = dict(parent_row.payload or {})
        draft_id = str(pp["draft_id"])
        eff_ver = int(pp.get("draft_version") or 1)
        mod = str(pp.get("modality") or "card")
        parent_id = str(pp["node_id"])
        existing = _list_draft_tree_nodes(db, draft_id, eff_ver, mod)
        version_label = _next_version_label(existing, parent_id)
        node_id = f"mtn-{uid()[:12]}"
        job_id = f"ws-{uid()[:12]}"

        effective_skill_id = str(pp.get("effective_skill_id") or pp.get("skill_id") or "")
        tl_scheme = str(pp.get("timeline_scheme") or "") or (
            _resolve_timeline_scheme_for_skill(db, effective_skill_id) if mod == "video" else None
        )
        demo_spec = resolve_render_spec(
            render_tier="demo",
            modality="video" if mod == "video" else "image",
            deck_format=str(new_overlay.get("deck_format") or "xhs_3x4"),
            aspect_ratio="16:9" if tl_scheme else str(new_overlay.get("aspect_ratio") or "9:16"),
        )
        relay_bus = getattr(app.state, "relay_bus", None)
        best_agent = None if force_server_fallback else _pick_best_online_agent(db, user, relay_bus=relay_bus)
        _require_agent_or_explicit_fallback(best_agent, force_server_fallback=bool(force_server_fallback))
        palette = derive_semantic_palette(
            str(new_overlay.get("brand_primary_color") or "#226448"),
            tone_mode=str(new_overlay.get("brand_surface_mode") or "light"),
        )
        ts = now()

        if tl_scheme:
            payload = {
                "node_id": node_id,
                "parent_node_id": parent_id,
                "version_label": version_label,
                "draft_id": draft_id,
                "draft_version": eff_ver,
                "modality": mod,
                "timeline_scheme": tl_scheme,
                "timeline_bundle": None,
                "skill_id": pp.get("skill_id") or effective_skill_id,
                "effective_skill_id": effective_skill_id,
                "skill_name": pp.get("skill_name") or "",
                "channel_type": channel_type,
                "ai_invoked": ai_invoked,
                "tts_reused": tts_reused,
                "execution_mode": "local_agent" if best_agent is not None else "server_fallback",
                "agent_node_id": best_agent.id if best_agent is not None else "",
                "agent_node_name": best_agent.name if best_agent is not None else "",
                "agent_local_port": int((best_agent.capabilities_json or {}).get("local_port") or 18899) if best_agent is not None else 18899,
                "feedback_text": feedback_text,
                "change_summary": change_summary,
                "content_manifest": new_manifest,
                "style_overlay": new_overlay,
                "palette": palette,
                "demo_render_spec": demo_spec,
                "demo_job_id": "",
                "demo_status": "preparing",
                "demo_stage": "preparing",
                "demo_stage_label": (
                    "正在云端重新编排分镜与打包…"
                    if rebuild_storyboard
                    else "正在应用新配色并打包动画工程…"
                    if rebuild_bundle_only
                    else "正在准备时间轴渲染…"
                ),
                "demo_percent": 5,
                "demo_elapsed_ms": 0,
                "demo_outputs": [],
                "demo_error": None,
                "final_exports": [],
                "saved_template_id": "",
                "created_by": user.id,
                "created_at": ts,
                "updated_at": ts,
            }
            db.add(Record(id=node_id, kind=TREE_NODE_KIND, owner_id=user.id, payload=payload, created_at=ts, updated_at=ts))
            db.commit()
            _start_async_timeline_node_prep(
                app,
                user_id=user.id,
                node_id=node_id,
                job_id=job_id,
                draft_id=draft_id,
                version_label=version_label,
                modality=mod,
                effective_skill_id=effective_skill_id,
                skill_name=str(pp.get("skill_name") or ""),
                tl_scheme=tl_scheme,
                title=str(new_manifest.get("title") or "讲解视频"),
                body=str(new_manifest.get("source_text") or ""),
                manifest=new_manifest,
                style_overlay=new_overlay,
                demo_spec=demo_spec,
                force_server_fallback=bool(force_server_fallback),
                existing_timeline_bundle=pp.get("timeline_bundle") if tts_reused else None,
                rebuild_storyboard=rebuild_storyboard,
                rebuild_bundle_only=rebuild_bundle_only,
                deferred_semantic_feedback=deferred_semantic_feedback,
                ts_comment_count=ts_comment_count,
                is_refine=(channel_type == "semantic_refine"),
            )
            return payload

        media_refs: list[dict[str, Any]] = []
        saved_tl_bundle: dict[str, Any] | None = None
        plan = _compile_plan_from_manifest(
            job_id=job_id,
            modality=mod,
            skill_id=effective_skill_id,
            content_manifest=new_manifest,
            style_overlay=new_overlay,
            render_spec=demo_spec,
        )

        if best_agent is not None:
            job_payload = _dispatch_plan_to_local_agent(
                app,
                db,
                user,
                node=best_agent,
                plan=plan,
                title=f"{new_manifest.get('title') or '小样'} · {version_label}",
                skill_id=effective_skill_id,
                skill_name=str(pp.get("skill_name") or ""),
                render_spec=demo_spec,
                modality=mod,
                draft_id=draft_id,
                tree_node_id=node_id,
                media_refs=media_refs,
            )
            exec_mode = "local_agent"
            demo_status = "queued"
            demo_percent = 10
            demo_elapsed_ms = 0
            demo_outputs: list[dict[str, Any]] = []
            demo_job_id = job_payload["job_id"]
            agent_id = best_agent.id
            agent_name = best_agent.name
            agent_port = int((best_agent.capabilities_json or {}).get("local_port") or 18899)
        else:
            demo_outputs, demo_elapsed_ms = _execute_plan_server_fallback(
                app.state.data_dir,
                node_id=node_id,
                run_id="demo",
                plan=plan,
                media_refs=media_refs,
            )
            exec_mode = "server_fallback"
            demo_status = "succeeded"
            demo_percent = 100
            demo_job_id = ""
            agent_id = ""
            agent_name = ""
            agent_port = 18899

        payload = {
            "node_id": node_id,
            "parent_node_id": parent_id,
            "version_label": version_label,
            "draft_id": draft_id,
            "draft_version": eff_ver,
            "modality": mod,
            "timeline_scheme": tl_scheme or "",
            "timeline_bundle": saved_tl_bundle,
            "skill_id": pp.get("skill_id") or effective_skill_id,
            "effective_skill_id": effective_skill_id,
            "skill_name": pp.get("skill_name") or "",
            "channel_type": channel_type,
            "ai_invoked": ai_invoked,
            "tts_reused": tts_reused,
            "execution_mode": exec_mode,
            "agent_node_id": agent_id,
            "agent_node_name": agent_name,
            "agent_local_port": agent_port,
            "feedback_text": feedback_text,
            "change_summary": change_summary,
            "content_manifest": new_manifest,
            "style_overlay": new_overlay,
            "palette": palette,
            "demo_render_spec": demo_spec,
            "demo_job_id": demo_job_id,
            "demo_status": demo_status,
            "demo_percent": demo_percent,
            "demo_elapsed_ms": demo_elapsed_ms,
            "demo_outputs": demo_outputs,
            "final_exports": [],
            "saved_template_id": "",
            "created_by": user.id,
            "created_at": ts,
            "updated_at": ts,
        }
        db.add(Record(id=node_id, kind=TREE_NODE_KIND, owner_id=user.id, payload=payload, created_at=ts, updated_at=ts))
        db.commit()
        return payload

    @app.post("/api/media-studio/nodes/{node_id}/restyle")
    def restyle_media_node(
        node_id: str,
        req: RestyleNodeReq,
        user: User = Depends(current),
        db=Depends(get_db),
    ):
        """⚡ 0 AI Visual Hot Re-render Channel: NEVER calls any LLM, NEVER re-runs TTS."""
        parent_row = _ensure_tree_node_access(db, user, node_id)
        pp = dict(parent_row.payload or {})
        new_overlay = copy.deepcopy(pp.get("style_overlay") or {})
        changes: list[str] = []

        if req.style_reference_id:
            ref_prof = load_style_reference_profile(db, req.style_reference_id)
            if ref_prof and ref_prof.get("primary_color"):
                new_overlay["brand_primary_color"] = ref_prof["primary_color"]
                new_overlay["style_reference_id"] = req.style_reference_id
                if ref_prof.get("tone_mode"):
                    new_overlay["brand_surface_mode"] = ref_prof["tone_mode"]
                changes.append(f"参考图吸色 {ref_prof['primary_color']}")
        if req.brand_primary_color is not None and req.brand_primary_color.strip():
            norm = normalize_hex_color(req.brand_primary_color)
            if not norm:
                raise HTTPException(422, f"无效的十六进制主色调: {req.brand_primary_color}")
            new_overlay["brand_primary_color"] = norm
            changes.append(f"换主色 {norm}")
        if req.brand_surface_mode is not None:
            sm = str(req.brand_surface_mode).strip().lower()
            if sm not in ("light", "dark", "auto"):
                raise HTTPException(422, "底色倾向仅支持 light / dark / auto")
            new_overlay["brand_surface_mode"] = sm
            changes.append("深色底" if sm == "dark" else "浅色底" if sm == "light" else "自动底色")
        if req.layout_archetype is not None:
            if req.layout_archetype not in LAYOUT_ARCHETYPES:
                raise HTTPException(422, f"不支持的版式骨架: {req.layout_archetype}")
            new_overlay["layout_archetype"] = req.layout_archetype
            changes.append(f"版式:{LAYOUT_ARCHETYPES[req.layout_archetype]}")
        if req.font_scale is not None:
            fs = max(0.8, min(1.35, float(req.font_scale)))
            new_overlay["font_scale"] = round(fs, 2)
            changes.append(f"字号 {int(round(fs * 100))}%")
        if req.safe_area is not None:
            new_overlay["safe_area"] = str(req.safe_area)
            changes.append(f"安全区:{req.safe_area}")
        if req.theme is not None and req.theme.strip():
            new_overlay["theme"] = req.theme.strip()
            changes.append(f"主题:{req.theme.strip()}")

        eff_sid = str(pp.get("effective_skill_id") or pp.get("skill_id") or "")
        tl_parent_scheme = str(pp.get("timeline_scheme") or "") or (
            _resolve_timeline_scheme_for_skill(db, eff_sid) if str(pp.get("modality") or "") == "video" else ""
        )
        summary = req.change_summary or (" · ".join(changes) if changes else "0 AI 视觉换肤重渲")
        child = _spawn_child_node(
            db,
            user,
            parent_row,
            channel_type="visual_restyle",
            ai_invoked=False,
            tts_reused=True,
            new_manifest=copy.deepcopy(pp.get("content_manifest") or {}),
            new_overlay=new_overlay,
            feedback_text=summary,
            change_summary=f"⚡ 0 AI 换肤：{summary}",
            force_server_fallback=req.force_server_fallback,
            rebuild_bundle_only=bool(tl_parent_scheme in ("flat", "lanshu", "markmap")),
        )
        audit(db, user, f"0 AI 视觉热重渲 ({child['version_label']})", child["node_id"])
        return {
            "node": child,
            "nodes": _list_draft_tree_nodes(db, child["draft_id"], child["draft_version"], child["modality"]),
        }

    @app.post("/api/media-studio/nodes/{node_id}/refine")
    def refine_media_node(
        node_id: str,
        req: RefineNodeReq,
        user: User = Depends(current),
        db=Depends(get_db),
    ):
        """AI-first comment interpreter & router: understands natural-language feedback before deciding visual restyle vs storyboard refine."""
        parent_row = _ensure_tree_node_access(db, user, node_id)
        pp = dict(parent_row.payload or {})
        fb = req.feedback_text.strip()
        new_overlay = copy.deepcopy(pp.get("style_overlay") or {})
        ts_comments = parse_timestamp_comments(fb)
        eff_sid = str(pp.get("effective_skill_id") or pp.get("skill_id") or "")
        mod = str(pp.get("modality") or "card")
        tl_parent_scheme = str(pp.get("timeline_scheme") or "") or (
            _resolve_timeline_scheme_for_skill(db, eff_sid) if mod == "video" else ""
        )

        decision = _ai_interpret_refine_feedback(
            app,
            db,
            feedback_text=fb,
            modality=mod,
            engine_scheme=tl_parent_scheme,
            current_overlay=new_overlay,
            ts_comments=ts_comments,
        )

        if decision.get("brand_primary_color"):
            new_overlay["brand_primary_color"] = decision["brand_primary_color"]
        if decision.get("brand_surface_mode"):
            new_overlay["brand_surface_mode"] = decision["brand_surface_mode"]
        if decision.get("layout_archetype"):
            new_overlay["layout_archetype"] = decision["layout_archetype"]
        f_delta = float(decision.get("font_scale_delta") or 0.0)
        if abs(f_delta) > 1e-4:
            new_overlay["font_scale"] = max(0.8, min(1.35, round(float(new_overlay.get("font_scale") or 1.0) + f_delta, 2)))

        act = str(decision.get("action") or "semantic_refine")
        clean_summary = str(decision.get("summary") or fb[:32]).strip()
        ai_interpreted = bool(decision.get("ai_interpreted"))

        if act == "visual_restyle":
            prefix = "🎨 AI 视觉换色：" if ai_interpreted else "⚡ 0 AI 视觉换肤："
            child = _spawn_child_node(
                db,
                user,
                parent_row,
                channel_type="visual_restyle",
                ai_invoked=ai_interpreted,
                tts_reused=True,
                new_manifest=copy.deepcopy(pp.get("content_manifest") or {}),
                new_overlay=new_overlay,
                feedback_text=fb,
                change_summary=f"{prefix}{clean_summary}",
                force_server_fallback=req.force_server_fallback,
                rebuild_bundle_only=bool(tl_parent_scheme in ("flat", "lanshu", "markmap")),
            )
            audit(db, user, f"评论视觉换肤 ({child['version_label']}): {clean_summary}", child["node_id"])
        else:
            if ts_comments:
                new_overlay["timestamp_comments"] = ts_comments
            dir_inst = str(decision.get("director_instruction") or fb).strip()
            base_prompt = str(new_overlay.get("prompt") or "").strip()
            new_overlay["prompt"] = f"{base_prompt}\n{dir_inst}".strip() if base_prompt else dir_inst
            if tl_parent_scheme:
                summary_label = (
                    f"✨ 按 {len(ts_comments)} 处时间点意见优化：{clean_summary}"
                    if ts_comments
                    else f"✨ AI 意见优化：{clean_summary}"
                )
                child = _spawn_child_node(
                    db,
                    user,
                    parent_row,
                    channel_type="semantic_refine",
                    ai_invoked=True,
                    tts_reused=True,
                    new_manifest=copy.deepcopy(pp.get("content_manifest") or {}),
                    new_overlay=new_overlay,
                    feedback_text=fb,
                    change_summary=summary_label,
                    force_server_fallback=req.force_server_fallback,
                    rebuild_storyboard=True,
                    deferred_semantic_feedback=dir_inst,
                    ts_comment_count=len(ts_comments),
                )
            else:
                new_manifest, csum, ai_used = _apply_semantic_adjustment(
                    app,
                    db,
                    copy.deepcopy(pp.get("content_manifest") or {}),
                    dir_inst,
                )
                summary_label = (
                    f"✨ 按 {len(ts_comments)} 处时间点意见优化：{csum}"
                    if ts_comments
                    else f"✨ AI 语义微调：{csum}"
                )
                child = _spawn_child_node(
                    db,
                    user,
                    parent_row,
                    channel_type="semantic_refine",
                    ai_invoked=ai_used or ai_interpreted or bool(ts_comments),
                    tts_reused=True,
                    new_manifest=new_manifest,
                    new_overlay=new_overlay,
                    feedback_text=fb,
                    change_summary=summary_label,
                    force_server_fallback=req.force_server_fallback,
                    rebuild_storyboard=True,
                )
            audit(db, user, f"AI 语义微调小样 ({child['version_label']})", child["node_id"])

        return {
            "node": child,
            "nodes": _list_draft_tree_nodes(db, child["draft_id"], child["draft_version"], child["modality"]),
        }

    @app.post("/api/media-studio/nodes/{node_id}/export-finals")
    def export_node_finals(
        node_id: str,
        req: ExportFinalsReq,
        user: User = Depends(current),
        db=Depends(get_db),
    ):
        """0 AI Multi-Size Formal Export: reuses locked content_manifest + style_overlay at full platform/custom resolution."""
        row = _ensure_tree_node_access(db, user, node_id)
        p = _sync_tree_node_state(db, row)
        if p.get("demo_status") == "preparing":
            raise HTTPException(409, "小样仍在云端准备中，请等待准备完成后再导出高清正片")
        mod = str(p.get("modality") or "card")
        targets: list[tuple[str, dict[str, Any]]] = []

        for pid in req.preset_ids or []:
            clean_pid = str(pid or "").strip()
            if not clean_pid:
                continue
            preset = PLATFORM_PRESETS_BY_ID.get(clean_pid)
            if not preset:
                raise HTTPException(422, f"未知的正式规格预设: {clean_pid}")
            spec = resolve_render_spec(
                render_tier="final",
                modality="video" if mod == "video" else "image",
                platform_preset=clean_pid,
                quality_tier="standard",
            )
            targets.append((clean_pid, spec))

        if req.custom_spec and isinstance(req.custom_spec, dict):
            cs = req.custom_spec
            spec = resolve_render_spec(
                render_tier="final",
                modality="video" if mod == "video" else "image",
                custom_width=int(cs.get("width") or (1080 if mod == "video" else 1080)),
                custom_height=int(cs.get("height") or (1920 if mod == "video" else 1440)),
                custom_fps=int(cs["fps"]) if cs.get("fps") else None,
                quality_tier=str(cs.get("quality_tier") or "standard"),
                max_file_mb=float(cs["max_file_mb"]) if cs.get("max_file_mb") else None,
                image_format=str(cs.get("image_format") or "") or None,
            )
            custom_key = f"custom_{spec['width']}x{spec['height']}"
            targets.append((custom_key, spec))

        if not targets:
            raise HTTPException(422, "请至少勾选 1 个正式成品规格或填写自定义尺寸")

        exports = list(p.get("final_exports") or [])
        relay_bus = getattr(app.state, "relay_bus", None)
        best_agent = None if req.force_server_fallback else _pick_best_online_agent(db, user, relay_bus=relay_bus)
        _require_agent_or_explicit_fallback(best_agent, force_server_fallback=bool(req.force_server_fallback))
        created_exports: list[dict[str, Any]] = []
        ts = now()

        for preset_key, final_spec in targets:
            existing_ok = next(
                (e for e in exports if e.get("preset_id") == preset_key and e.get("status") == "succeeded"),
                None,
            )
            if existing_ok and not req.force:
                created_exports.append(existing_ok)
                continue

            export_id = f"exp-{uid()[:10]}"
            job_id = f"ws-{uid()[:12]}"
            eff_sid = str(p.get("effective_skill_id") or p.get("skill_id") or "")
            tl_scheme = str(p.get("timeline_scheme") or "") or (
                _resolve_timeline_scheme_for_skill(db, eff_sid) if mod == "video" else None
            )
            export_media_refs: list[dict[str, Any]] = []
            if tl_scheme:
                if p.get("demo_status") != "succeeded":
                    raise HTTPException(409, "请等待视频小样生成成功后再导出正片")
                node_info_hint = serialize_workshop_node(best_agent) if best_agent is not None else {}
                plan, export_media_refs, _ = _prepare_media_tree_timeline_plan(
                    app,
                    db,
                    user,
                    job_id=job_id,
                    scheme=tl_scheme,
                    title=str((p.get("content_manifest") or {}).get("title") or "正式成品"),
                    body=str((p.get("content_manifest") or {}).get("source_text") or ""),
                    style_overlay=p.get("style_overlay") or {},
                    render_spec=final_spec,
                    node_info=node_info_hint,
                    existing_timeline_bundle=p.get("timeline_bundle"),
                )
            else:
                plan = _compile_plan_from_manifest(
                    job_id=job_id,
                    modality=mod,
                    skill_id=eff_sid,
                    content_manifest=p.get("content_manifest") or {},
                    style_overlay=p.get("style_overlay") or {},
                    render_spec=final_spec,
                )
            platform_label = PRESET_TO_SCHEDULE_PLATFORM.get(
                preset_key,
                "抖音" if mod == "video" else "小红书",
            )
            if best_agent is not None:
                job_payload = _dispatch_plan_to_local_agent(
                    app,
                    db,
                    user,
                    node=best_agent,
                    plan=plan,
                    title=f"{(p.get('content_manifest') or {}).get('title') or '正式成品'} · {final_spec.get('preset_label')}",
                    skill_id=eff_sid,
                    skill_name=str(p.get("skill_name") or ""),
                    render_spec=final_spec,
                    modality=mod,
                    draft_id=str(p.get("draft_id") or ""),
                    tree_node_id=node_id,
                    media_refs=export_media_refs,
                )
                entry = {
                    "export_id": export_id,
                    "preset_id": preset_key,
                    "preset_label": final_spec.get("preset_label") or preset_key,
                    "platform": platform_label,
                    "render_spec": final_spec,
                    "ai_invoked": False,
                    "tts_reused": True,
                    "execution_mode": "local_agent",
                    "agent_node_id": best_agent.id,
                    "job_id": job_payload["job_id"],
                    "queue_lane": job_payload.get("queue_lane") or ("fast" if mod != "video" else "slow"),
                    "estimated_render_sec": job_payload.get("estimated_render_sec"),
                    "status": "queued",
                    "stage": "queued",
                    "detail": job_payload.get("detail") or "排队等待本机处理",
                    "percent": 10,
                    "elapsed_ms": 0,
                    "outputs": [],
                    "attached_asset_ids": [],
                    "publish_post_id": "",
                    "pre_publish_targets": [],
                    "created_at": ts,
                    "finished_at": None,
                    "error_message": None,
                }
            else:
                out_files, elapsed_ms = _execute_plan_server_fallback(
                    app.state.data_dir,
                    node_id=node_id,
                    run_id=export_id,
                    plan=plan,
                    media_refs=export_media_refs,
                )
                entry = {
                    "export_id": export_id,
                    "preset_id": preset_key,
                    "preset_label": final_spec.get("preset_label") or preset_key,
                    "platform": platform_label,
                    "render_spec": final_spec,
                    "ai_invoked": False,
                    "tts_reused": True,
                    "execution_mode": "server_fallback",
                    "agent_node_id": "",
                    "job_id": "",
                    "queue_lane": "fast" if mod != "video" else "slow",
                    "estimated_render_sec": max(1, int(round(elapsed_ms / 1000.0))),
                    "status": "succeeded",
                    "stage": "completed",
                    "detail": "云端兜底成品已生成",
                    "percent": 100,
                    "elapsed_ms": elapsed_ms,
                    "outputs": out_files,
                    "attached_asset_ids": [],
                    "publish_post_id": "",
                    "pre_publish_targets": [],
                    "created_at": ts,
                    "finished_at": ts,
                    "error_message": None,
                }
            # Replace previous non-succeeded export for same preset_id or prepend
            exports = [e for e in exports if not (e.get("preset_id") == preset_key and e.get("status") != "succeeded")]
            exports.append(entry)
            created_exports.append(entry)

        p["final_exports"] = exports
        p["updated_at"] = ts
        row.payload = p
        flag_modified(row, "payload")
        row.updated_at = ts
        db.commit()
        audit(db, user, f"0 AI 导出 {len(created_exports)} 项高清正式成品", node_id)
        return {
            "exports": created_exports,
            "node": p,
            "nodes": _list_draft_tree_nodes(db, p["draft_id"], p["draft_version"], p["modality"]),
        }

    @app.post("/api/media-studio/nodes/{node_id}/exports/{export_id}/deliver")
    def deliver_node_export_to_draft(
        node_id: str,
        export_id: str,
        req: DeliverExportReq,
        user: User = Depends(current),
        db=Depends(get_db),
    ):
        """Attach a verified high-res final export (NEVER a Demo preview!) onto the draft's Assets table."""
        row = _ensure_tree_node_access(db, user, node_id)
        p = _sync_tree_node_state(db, row)
        draft = _ensure_draft_access(db, user, str(p["draft_id"]))
        dp = draft.payload or {}
        cur_ver = int(dp.get("version") or 1)
        exports = list(p.get("final_exports") or [])
        exp = next((e for e in exports if str(e.get("export_id") or "") == export_id), None)
        if not exp:
            raise HTTPException(404, "未找到对应的正式成品导出记录（预览小样禁止直接关联或发布）")
        if exp.get("status") != "succeeded":
            raise HTTPException(409, "该正式成品尚未渲染完成，请等待完成后再关联或发布")
        outputs = list(exp.get("outputs") or [])
        if not outputs:
            raise HTTPException(409, "正式成品产物为空，请重新导出")

        mod = str(p.get("modality") or "card")
        ts = now()
        attached_ids: list[str] = []
        attached_records: list[dict[str, Any]] = []

        # Determine next sort_order for images
        existing_assets = db.scalars(select(Record).where(Record.kind == "assets")).all()
        base_order = sum(
            1 for a in existing_assets
            if live_record(a, "assets")
            and (a.payload or {}).get("draft_id") == draft.id
            and int((a.payload or {}).get("draft_version") or 0) == cur_ver
            and (a.payload or {}).get("type") == "image"
        )

        storage_mgr = getattr(app.state, "storage", None)
        assets_dir = Path(app.state.data_dir) / "assets"
        assets_dir.mkdir(parents=True, exist_ok=True)
        tree_root = Path(app.state.data_dir) / "media-studio-tree"

        for idx, out in enumerate(outputs):
            out_mod = str(out.get("modality") or ("video" if mod == "video" else "image"))
            out_role = str(out.get("role") or ("video" if out_mod == "video" else "image"))
            if out_mod == "video":
                asset_type = "video"
            elif out_role in ("cover", "cover2"):
                asset_type = out_role
            else:
                asset_type = "image"

            asset_id = uid()
            filename = Path(str(out.get("filename") or f"{asset_id}.bin")).name
            if out.get("storage_mode") == "local_path" and out.get("local_path"):
                asset_payload: dict[str, Any] = {
                    "draft_id": draft.id,
                    "draft_version": cur_ver,
                    "type": asset_type,
                    "filename": filename,
                    "bytes": int(out.get("size_bytes") or 0),
                    "storage_mode": "local_path",
                    "local_path": str(out["local_path"]),
                    "local_asset_id": str(out.get("local_asset_id") or ""),
                    "owner_node_id": str(exp.get("agent_node_id") or p.get("agent_node_id") or ""),
                    "source": "unified_media_studio",
                    "tree_node_id": node_id,
                    "export_id": export_id,
                    "preset_id": exp.get("preset_id") or "",
                    "sort_order": base_order + idx if asset_type == "image" else 0,
                }
            else:
                rel = str(out.get("server_rel_path") or "")
                src_file = (tree_root / rel).resolve()
                if not src_file.is_file() or not str(src_file).startswith(str(tree_root.resolve())):
                    raise HTTPException(404, f"成品文件不存在: {filename}")
                ext = src_file.suffix.lower() or (".mp4" if asset_type == "video" else ".png")
                stored_name = f"{asset_id}{ext}"
                local_target = assets_dir / stored_name
                ct = mimetypes.guess_type(filename)[0] or ("video/mp4" if asset_type == "video" else "image/png")
                storage_meta: dict[str, Any] = {}
                if storage_mgr is not None:
                    storage_meta = storage_mgr.save_file(
                        f"assets/{stored_name}",
                        src_file,
                        local_target=local_target,
                        content_type=ct,
                        db=db,
                    )
                else:
                    shutil.copy2(src_file, local_target)
                asset_payload = {
                    "draft_id": draft.id,
                    "draft_version": cur_ver,
                    "type": asset_type,
                    "filename": filename,
                    "stored_name": stored_name,
                    "bytes": src_file.stat().st_size,
                    "storage_mode": "server",
                    "source": "unified_media_studio",
                    "tree_node_id": node_id,
                    "export_id": export_id,
                    "preset_id": exp.get("preset_id") or "",
                    "sort_order": base_order + idx if asset_type == "image" else 0,
                    **storage_meta,
                }
            a_row = Record(
                id=asset_id,
                kind="assets",
                ip_id=draft.ip_id,
                owner_id=user.id,
                payload=asset_payload,
                created_at=ts,
                updated_at=ts,
            )
            db.add(a_row)
            attached_ids.append(asset_id)
            attached_records.append({"id": asset_id, **asset_payload})

        exp["attached_asset_ids"] = attached_ids
        if req.mark_publish_post_id:
            exp["publish_post_id"] = req.mark_publish_post_id
        p["final_exports"] = exports
        p["updated_at"] = ts
        row.payload = p
        flag_modified(row, "payload")
        row.updated_at = ts
        db.commit()
        audit(db, user, f"关联正式成品到待发布任务 ({len(attached_ids)} 项)", draft.id)
        return {
            "ok": True,
            "draft_id": draft.id,
            "draft_version": cur_ver,
            "attached_asset_ids": attached_ids,
            "attached_assets": attached_records,
            "recommended_platform": str(exp.get("platform") or ("抖音" if mod == "video" else "小红书")),
            "content_type": "video" if mod == "video" else "image",
            "node": p,
        }

    @app.post("/api/media-studio/nodes/{node_id}/save-template")
    def save_node_as_personal_template(
        node_id: str,
        req: SaveNodeTemplateReq,
        user: User = Depends(current),
        db=Depends(get_db),
    ):
        """⭐ Save a version tree node's visual style & overlay as a reusable personal template."""
        row = _ensure_tree_node_access(db, user, node_id)
        p = _sync_tree_node_state(db, row)
        parent_skill_id = str(p.get("effective_skill_id") or p.get("skill_id") or "workshop-social-card-local")
        ov = dict(p.get("style_overlay") or {})
        structured_overlay = sanitize_overlay({
            "style_tokens": {
                "primary_color": ov.get("brand_primary_color") or "",
                "tone_mode": ov.get("brand_surface_mode") or "light",
                "layout_archetype": ov.get("layout_archetype") or "editorial_framed",
                "font_scale": ov.get("font_scale") or 1.0,
            },
            "param_overrides": {
                "theme": ov.get("theme") or "",
                "deck_format": ov.get("deck_format") or "",
                "aspect_ratio": ov.get("aspect_ratio") or "",
                "safe_area": ov.get("safe_area") or "none",
            },
            "custom_instructions": ov.get("custom_instructions") or p.get("feedback_text") or "",
        })
        # Also keep raw media_studio_overlay for lossless restoration
        structured_overlay["brand_primary_color"] = ov.get("brand_primary_color") or ""
        structured_overlay["brand_surface_mode"] = ov.get("brand_surface_mode") or "light"
        structured_overlay["layout_archetype"] = ov.get("layout_archetype") or "editorial_framed"
        structured_overlay["font_scale"] = ov.get("font_scale") or 1.0

        cskill_id = f"cskill-{uid()[:12]}"
        ts = now()
        tpl_payload = {
            "id": cskill_id,
            "name": req.name.strip()[:80],
            "summary": (req.summary.strip() or f"来自小样 {p.get('version_label')} · {p.get('change_summary') or ''}")[:240],
            "parent_skill_id": parent_skill_id,
            "parent_skill_name": str(p.get("skill_name") or ""),
            "modality": p.get("modality") or "card",
            "status": "active",
            "visible_in_creation": True,
            "scope_type": "user",
            "scope_id": user.id,
            "version": 1,
            "visibility": "private",
            "owner_id": user.id,
            "overlays": structured_overlay,
            "overlay": structured_overlay,
            "palette": p.get("palette") or {},
            "source_tree_node_id": node_id,
            "created_at": ts,
            "updated_at": ts,
        }
        db.add(Record(id=cskill_id, kind=CUSTOMER_SKILL_KIND, owner_id=user.id, payload=tpl_payload, created_at=ts, updated_at=ts))

        # Pin first server-rendered Demo preview onto this personal template so it shows visually in selector!
        if req.pin_demo:
            tree_root = Path(app.state.data_dir) / "media-studio-tree"
            first_demo = next((d for d in (p.get("demo_outputs") or []) if d.get("server_rel_path")), None)
            if first_demo:
                fp = (tree_root / str(first_demo["server_rel_path"])).resolve()
                if fp.is_file() and str(fp).startswith(str(tree_root.resolve())):
                    try:
                        mime_t = mimetypes.guess_type(fp.name)[0] or "image/webp"
                        upsert_manual_demo(
                            app.state.data_dir,
                            db,
                            user.id,
                            skill_id=cskill_id,
                            title=req.name.strip()[:60],
                            summary=f"收藏自 {p.get('version_label')}",
                            uploaded_files=[(fp.name, fp.read_bytes(), mime_t)],
                        )
                    except Exception as exc:
                        LOG.warning("Pinning template demo skipped: %s", exc)

        p["saved_template_id"] = cskill_id
        p["updated_at"] = ts
        row.payload = p
        flag_modified(row, "payload")
        row.updated_at = ts
        db.commit()
        audit(db, user, f"收藏小样为个人常用模板 ({req.name.strip()})", cskill_id)
        return {"template": tpl_payload, "node": p}

    @app.get("/api/media-studio/nodes/{node_id}/files/{run_id}/{filename}")
    def stream_media_studio_file(
        node_id: str,
        run_id: str,
        filename: str,
        request: Request,
        user: User = Depends(current),
        db=Depends(get_db),
    ):
        """Authenticated Range-capable preview stream for server-fallback rendered demo/final files."""
        _ensure_tree_node_access(db, user, node_id)
        safe_run = Path(run_id).name
        safe_fn = Path(filename).name
        tree_root = (Path(app.state.data_dir) / "media-studio-tree").resolve()
        target = (tree_root / Path(node_id).name / safe_run / safe_fn).resolve()
        if not str(target).startswith(str(tree_root)) or not target.is_file():
            raise HTTPException(404, "媒体文件不存在")
        media_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        total = target.stat().st_size
        range_header = request.headers.get("range")
        if not range_header or not range_header.startswith("bytes="):
            return FileResponse(target, media_type=media_type, headers={"Accept-Ranges": "bytes", "Cache-Control": "private, max-age=300"})
        spec = range_header[6:].split(",", 1)[0].strip()
        start_s, _, end_s = spec.partition("-")
        start = int(start_s) if start_s.isdigit() else 0
        end = int(end_s) if end_s.isdigit() else total - 1
        start = max(0, min(start, total - 1))
        end = max(start, min(end, total - 1))
        length = end - start + 1

        def _iter():
            with target.open("rb") as fh:
                fh.seek(start)
                rem = length
                while rem > 0:
                    chunk = fh.read(min(65536, rem))
                    if not chunk:
                        break
                    rem -= len(chunk)
                    yield chunk

        return StreamingResponse(
            _iter(),
            status_code=206,
            media_type=media_type,
            headers={
                "Accept-Ranges": "bytes",
                "Content-Range": f"bytes {start}-{end}/{total}",
                "Content-Length": str(length),
                "Cache-Control": "private, max-age=300",
            },
        )

    @app.delete("/api/media-studio/nodes/{node_id}")
    def delete_media_tree_node(
        node_id: str,
        user: User = Depends(current),
        db=Depends(get_db),
    ):
        """Remove a failed or unwanted non-active media studio tree node and return refreshed tree."""
        row = _ensure_tree_node_access(db, user, node_id)
        p = dict(row.payload or {})
        if str(p.get("demo_status") or "") in ("preparing", "queued", "running"):
            raise HTTPException(409, "节点正在生成中，请等待完成或取消后再移除")
        draft_id = str(p.get("draft_id") or "")
        draft_version = int(p.get("draft_version") or 1)
        modality = str(p.get("modality") or "video")
        # Detach any children referencing this node so tree stays intact
        siblings = db.scalars(select(Record).where(Record.kind == TREE_NODE_KIND)).all()
        for sib in siblings:
            if sib.id == row.id:
                continue
            sp = dict(sib.payload or {})
            if sp.get("parent_node_id") == node_id:
                sp["parent_node_id"] = p.get("parent_node_id") or ""
                sib.payload = sp
                sib.updated_at = now()
        db.delete(row)
        db.commit()
        audit(db, user, "移除统一工作台小样节点", f"{draft_id}:{node_id}")
        return {
            "ok": True,
            "deleted_node_id": node_id,
            "nodes": _list_draft_tree_nodes(db, draft_id, draft_version, modality) if draft_id else [],
        }

    @app.post("/api/media-studio/nodes/{node_id}/retry-demo")
    def retry_media_tree_demo(
        node_id: str,
        req: RetryMediaReq = RetryMediaReq(),
        user: User = Depends(current),
        db=Depends(get_db),
    ):
        """Retry a failed/cancelled demo node, reusing cached AI/TTS stages and local checkpoint by default."""
        from .service import retry_workshop_job

        row = _ensure_tree_node_access(db, user, node_id)
        p = _sync_tree_node_state(db, row)
        demo_job_id = str(p.get("demo_job_id") or "")
        if demo_job_id and p.get("demo_status") in ("failed", "cancelled", "expired", "paused_preempted"):
            retried = retry_workshop_job(app, db, user, job_id=demo_job_id, ignore_cache=bool(req.ignore_cache))
            p["demo_status"] = "queued"
            p["demo_stage"] = "queued"
            p["demo_stage_label"] = retried.get("detail") or "已发起断点续跑"
            p["demo_percent"] = int(retried.get("percent") or 10)
            p["demo_error"] = None
            p["updated_at"] = now()
            row.payload = p
            flag_modified(row, "payload")
            row.updated_at = p["updated_at"]
            db.commit()
            return {
                "node": p,
                "nodes": _list_draft_tree_nodes(db, p["draft_id"], p["draft_version"], p["modality"]),
            }
        raise HTTPException(409, "当前小样状态不支持断点重试，请重新发起生成")

    @app.post("/api/media-studio/nodes/{node_id}/exports/{export_id}/retry")
    def retry_media_tree_export(
        node_id: str,
        export_id: str,
        req: RetryMediaReq = RetryMediaReq(),
        user: User = Depends(current),
        db=Depends(get_db),
    ):
        """Retry a failed formal export (reusing master plan + local checkpoint) and restore blocked pre-publishes."""
        from .pre_publish import reactivate_blocked_publishes_for_retry
        from .service import retry_workshop_job

        row = _ensure_tree_node_access(db, user, node_id)
        p = _sync_tree_node_state(db, row)
        exports = list(p.get("final_exports") or [])
        exp = next((e for e in exports if str(e.get("export_id") or "") == export_id), None)
        if not exp:
            raise HTTPException(404, "未找到对应的正式成品任务")
        ejid = str(exp.get("job_id") or "")
        if not ejid:
            raise HTTPException(409, "该正式成品缺少可重试的本机任务记录，请重新导出")
        retried = retry_workshop_job(app, db, user, job_id=ejid, ignore_cache=bool(req.ignore_cache))
        exp["status"] = "queued"
        exp["stage"] = "queued"
        exp["percent"] = int(retried.get("percent") or 10)
        exp["detail"] = retried.get("detail") or "已发起断点续跑"
        exp["error_message"] = None
        exp["finished_at"] = None
        p["final_exports"] = exports
        p["updated_at"] = now()
        row.payload = p
        flag_modified(row, "payload")
        row.updated_at = p["updated_at"]
        db.commit()

        restored = reactivate_blocked_publishes_for_retry(
            app,
            db,
            tree_node_row=row,
            export_entry=exp,
            new_job_id=ejid,
        )
        audit(db, user, f"断点重试正式成品 ({export_id}, 恢复 {restored} 项预配发布)", node_id)
        return {
            "export": exp,
            "restored_publishes": restored,
            "node": dict(row.payload or {}),
            "nodes": _list_draft_tree_nodes(db, p["draft_id"], p["draft_version"], p["modality"]),
        }

    @app.post("/api/media-studio/nodes/{node_id}/exports/{export_id}/pre-publish")
    def pre_publish_formal_export(
        node_id: str,
        export_id: str,
        req: PrePublishExportReq,
        user: User = Depends(current),
        db=Depends(get_db),
    ):
        """Configure publishing on a formal export while it is still rendering (WAITING_MEDIA) or already ready.
        Defaults to draft box (`mode="draft"`); auto-publish requires explicit `mode="publish"`.
        """
        from .pre_publish import create_waiting_media_publish, settle_waiting_media_publishes

        row = _ensure_tree_node_access(db, user, node_id)
        p = _sync_tree_node_state(db, row)
        draft = _ensure_draft_access(db, user, str(p["draft_id"]))
        exports = list(p.get("final_exports") or [])
        exp = next((e for e in exports if str(e.get("export_id") or "") == export_id), None)
        if not exp:
            raise HTTPException(404, "未找到对应的正式成品任务（预览小样禁止直接配置发布）")
        if exp.get("status") in ("failed", "cancelled", "expired"):
            raise HTTPException(409, "该正式成品已失败或取消，请先断点重试后再配置发布")

        summary_item = create_waiting_media_publish(
            app,
            db,
            user,
            draft=draft,
            tree_node_row=row,
            export_entry=exp,
            platform=req.platform,
            account_id=req.account_id,
            planned_at=req.planned_at,
            mode=req.mode,
            schedule_mode=req.schedule_mode,
            prepublish_lead_minutes=req.prepublish_lead_minutes,
            platform_options=req.platform_options,
            title=req.title,
            tags=req.tags,
            comment=req.comment,
        )

        # If the formal export was ALREADY succeeded, immediately run QC + activate into formal publish queue!
        if exp.get("status") == "succeeded":
            settled = settle_waiting_media_publishes(
                app,
                db,
                tree_node_row=row,
                export_entry=exp,
                export_status="succeeded",
            )
            if settled:
                summary_item["status"] = settled[-1].get("status", summary_item["status"])

        audit(db, user, f"预配正式成品发布 ({req.platform}/{req.mode})", f"{node_id}:{export_id}")
        return {
            "pre_publish": summary_item,
            "node": dict(row.payload or {}),
            "nodes": _list_draft_tree_nodes(db, p["draft_id"], p["draft_version"], p["modality"]),
        }

    @app.patch("/api/media-studio/nodes/{node_id}/exports/{export_id}/pre-publish/{target_id}")
    def patch_pre_publish_formal_export(
        node_id: str,
        export_id: str,
        target_id: str,
        req: UpdatePrePublishReq,
        user: User = Depends(current),
        db=Depends(get_db),
    ):
        from .pre_publish import update_waiting_media_publish

        row = _ensure_tree_node_access(db, user, node_id)
        updated = update_waiting_media_publish(
            app,
            db,
            user,
            tree_node_row=row,
            export_id=export_id,
            target_id=target_id,
            planned_at=req.planned_at,
            mode=req.mode,
            account_id=req.account_id,
            cancel=False,
        )
        p = dict(row.payload or {})
        return {
            "pre_publish": updated,
            "node": p,
            "nodes": _list_draft_tree_nodes(db, p["draft_id"], p["draft_version"], p["modality"]),
        }

    @app.delete("/api/media-studio/nodes/{node_id}/exports/{export_id}/pre-publish/{target_id}")
    def cancel_pre_publish_formal_export(
        node_id: str,
        export_id: str,
        target_id: str,
        user: User = Depends(current),
        db=Depends(get_db),
    ):
        from .pre_publish import update_waiting_media_publish

        row = _ensure_tree_node_access(db, user, node_id)
        cancelled = update_waiting_media_publish(
            app,
            db,
            user,
            tree_node_row=row,
            export_id=export_id,
            target_id=target_id,
            cancel=True,
        )
        p = dict(row.payload or {})
        return {
            "pre_publish": cancelled,
            "node": p,
            "nodes": _list_draft_tree_nodes(db, p["draft_id"], p["draft_version"], p["modality"]),
        }

    @app.post("/api/media-studio/nodes/{node_id}/export-and-prepublish")
    def export_formal_and_pre_publish(
        node_id: str,
        req: ExportAndPrePublishReq,
        user: User = Depends(current),
        db=Depends(get_db),
    ):
        """Demo shortcut 「生成正片并配置发布」: creates the formal export FIRST, then attaches WAITING_MEDIA publish onto it (never onto Demo)."""
        exp_res = export_node_finals(
            node_id,
            ExportFinalsReq(preset_ids=[req.preset_id], force=False, force_server_fallback=req.force_server_fallback),
            user=user,
            db=db,
        )
        created_exports = exp_res.get("exports") or []
        if not created_exports:
            raise HTTPException(500, "创建正式成品任务失败")
        target_exp = created_exports[0]
        eff_platform = str(req.platform or target_exp.get("platform") or "抖音")
        pre_res = pre_publish_formal_export(
            node_id,
            str(target_exp["export_id"]),
            PrePublishExportReq(
                platform=eff_platform,
                account_id=req.account_id,
                planned_at=req.planned_at,
                mode=req.mode,
                schedule_mode=req.schedule_mode,
                prepublish_lead_minutes=req.prepublish_lead_minutes,
                platform_options=req.platform_options,
                title=req.title,
                tags=req.tags,
                comment=req.comment,
            ),
            user=user,
            db=db,
        )
        return {
            "export": target_exp,
            "pre_publish": pre_res["pre_publish"],
            "node": pre_res["node"],
            "nodes": pre_res["nodes"],
        }
