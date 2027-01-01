"""Stage 1 Pilot Skills registry, cloud-side planner/compiler, and Execution Plan auditor.

All Skill logic, prompts, typography/storyboard strategies, and knowledge retrieval rules stay
100% on the cloud server. Only strongly-typed atomic Execution Plans (JSON DAG) are sent to the
client's local SkillRunner.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from .render_profiles import resolve_render_spec
from .style_tokens import LAYOUT_ARCHETYPES, derive_semantic_palette, normalize_hex_color

# Whitelist of atomic operations allowed in any client Execution Plan (NEVER exec_shell)
ALLOWED_ATOMIC_OPS = frozenset({
    "image.render_social_cards",
    "image.render_storyboard_frames",
    "render.html_snapshot",
    "render.html_frames",
    "render.timeline_video",
    "render.pixel_video",
    "media.assemble_video",
    "media.video_polish",
    "media.presenter_package",
    "media.extract_audio",
    "media.probe",
    "asr.transcribe",
    "plugin.run_signed",
})

# Security keywords that must NEVER leak into client Execution Plan payloads
_FORBIDDEN_PLAN_KEYS = frozenset({
    "skill_prompt",
    "system_prompt",
    "raw_skill_markdown",
    "api_key",
    "secret_key",
    "password",
    "master_key",
})

CARD_THEMES: dict[str, dict[str, Any]] = {
    "bone_vermilion": {
        "id": "bone_vermilion",
        "name": "暖白朱红（杂志风）",
        "bg": "#F6F2EA",
        "surface": "#FFFDF8",
        "ink": "#181613",
        "muted": "#665F56",
        "accent": "#C8442C",
        "line": "#DAD3C7",
    },
    "slate_indigo": {
        "id": "slate_indigo",
        "name": "云灰靛蓝（专业科普）",
        "bg": "#F0F4F9",
        "surface": "#FFFFFF",
        "ink": "#142136",
        "muted": "#5C6A80",
        "accent": "#22509E",
        "line": "#D4DEEC",
    },
    "sage_forest": {
        "id": "sage_forest",
        "name": "素纸森绿（健康/长期主义）",
        "bg": "#F1F5F0",
        "surface": "#FDFDFC",
        "ink": "#16241D",
        "muted": "#58695F",
        "accent": "#226448",
        "line": "#D2DED4",
    },
    "midnight_gold": {
        "id": "midnight_gold",
        "name": "暗夜鎏金（高对比干货）",
        "bg": "#111622",
        "surface": "#1A2132",
        "ink": "#F4F2EC",
        "muted": "#A2ACC0",
        "accent": "#EAB308",
        "line": "#2E3952",
    },
}

VIDEO_THEMES: dict[str, dict[str, Any]] = {
    "arcade": {
        "id": "arcade",
        "name": "街机闯关（红金霓虹）",
        "bg": "#0C0F29",
        "panel": "#1E1930",
        "ink": "#FFFFFF",
        "accent": "#FFAE3F",
        "secondary": "#FF4D6D",
    },
    "console": {
        "id": "console",
        "name": "科技终端（暗黑青绿）",
        "bg": "#0A1C24",
        "panel": "#122A31",
        "ink": "#E8FFF9",
        "accent": "#70ECC6",
        "secondary": "#38BDF8",
    },
    "editorial": {
        "id": "editorial",
        "name": "留白讲稿（暖纸朱红）",
        "bg": "#F6F2EA",
        "panel": "#FFFDF8",
        "ink": "#181613",
        "accent": "#C8442C",
        "secondary": "#22509E",
    },
}


# Stage 1 Pilot Skills (6-dimension tags + knowledge_policy)
PILOT_SKILLS: list[dict[str, Any]] = [
    {
        "id": "workshop-text-kb-enrich",
        "name": "已有文字 · 知识库精准补全",
        "version": "1.0.0",
        "summary": "输入一段已有文字，云端自动检索已核验知识库对涉及的产品/案例/事实进行精准补全，输出可直接送入下游卡片/视频加工的新文案。",
        "execution_mode": "cloud_only",
        "required_packs": [],
        "tags": {
            "input_modalities": ["text"],
            "output_modalities": ["copywriting"],
            "target_channels": ["universal", "wechat_mp", "xiaohongshu", "douyin"],
            "content_scenarios": ["knowledge_explainer", "case_review", "comparison"],
            "execution_profile": {
                "modes": ["cloud_only"],
                "required_packs": [],
                "supported_os": ["windows", "macos", "linux"],
                "duration_tier": "fast_<15s",
                "external_cost": "可选消耗平台文字模型 Token",
            },
            "creation_hints": {
                "best_length_range": "50 – 2500 字",
                "recommended_aspect": "纯文本",
                "channel_weight": {"wechat_mp": 5, "xiaohongshu": 4, "douyin": 4, "universal": 5},
            },
        },
        "knowledge_policy": {
            "enabled": True,
            "mode": "hybrid",
            "preferred_categories": ["product", "cases", "owner", "methods"],
            "verified_only": True,
        },
        "options_schema": {
            "target_channel": ["xiaohongshu", "douyin", "wechat_mp", "moments", "universal"],
            "enrich_goal": ["事实与数据补全", "口播化改写补全", "小红书干货结构化"],
        },
    },
    {
        "id": "workshop-social-card-local",
        "name": "图文卡片 · 本机极速出图",
        "version": "1.0.0",
        "summary": "云端按渠道版式拆解文案分页，下发声明式渲染指令给本机执行端，使用内置 Pillow（零重工具下载）极速生成小红书 3:4 组图或公众号封面。",
        "execution_mode": "client_hybrid",
        "required_packs": [],
        "optional_packs": ["pack-fonts-cjk"],
        "tags": {
            "input_modalities": ["text", "image"],
            "output_modalities": ["card_images", "cover_image"],
            "target_channels": ["xiaohongshu", "wechat_mp", "moments"],
            "content_scenarios": ["knowledge_explainer", "quote_card", "comparison"],
            "execution_profile": {
                "modes": ["client_hybrid"],
                "required_packs": [],
                "supported_os": ["windows", "macos"],
                "duration_tier": "fast_<15s",
                "external_cost": "零外部付费（本机算力）",
            },
            "creation_hints": {
                "best_length_range": "120 – 1200 字",
                "recommended_aspect": "3:4 组图（1080×1440）或公众号双封面",
                "channel_weight": {"xiaohongshu": 5, "wechat_mp": 5, "moments": 4},
            },
        },
        "knowledge_policy": {
            "enabled": False,
            "mode": "none",
            "preferred_categories": [],
            "verified_only": True,
        },
        "options_schema": {
            "theme": list(CARD_THEMES.keys()),
            "deck_format": ["xhs_3x4", "wechat_cover_pair", "square_1x1"],
            "max_cards": [3, 4, 6, 8],
        },
    },
    {
        "id": "workshop-media-video-local",
        "name": "短视频合成与视频二次加工 · 本机 FFmpeg",
        "version": "1.0.0",
        "summary": "云端编排分镜/加工指令，本机按需懒加载 FFmpeg 与中文字体包：支持「文案/图片 → 短视频成片」或「已有视频 → 标题条/画幅整理/高清封面抽取」。",
        "execution_mode": "client_hybrid",
        "required_packs": ["pack-media-core", "pack-fonts-cjk"],
        "tags": {
            "input_modalities": ["text", "image", "video"],
            "output_modalities": ["video_portrait", "video_landscape", "cover_image"],
            "target_channels": ["douyin", "channels", "xiaohongshu"],
            "content_scenarios": ["knowledge_explainer", "talking_head", "storytelling"],
            "execution_profile": {
                "modes": ["client_hybrid"],
                "required_packs": ["pack-media-core", "pack-fonts-cjk"],
                "supported_os": ["windows", "macos"],
                "duration_tier": "medium_1-3m",
                "external_cost": "零外部付费（本机算力 + 硬编加速）",
            },
            "creation_hints": {
                "best_length_range": "80 – 900 字或 5s – 180s 视频",
                "recommended_aspect": "9:16 竖屏 / 16:9 横屏",
                "channel_weight": {"douyin": 5, "channels": 5, "xiaohongshu": 4},
            },
        },
        "knowledge_policy": {
            "enabled": False,
            "mode": "none",
            "preferred_categories": [],
            "verified_only": True,
        },
        "options_schema": {
            "theme": list(VIDEO_THEMES.keys()),
            "aspect_ratio": ["9:16", "16:9"],
            "seconds_per_slide": [2.5, 3.5, 5.0],
        },
    },
    {
        "id": "workshop-style-clone-local",
        "name": "参考图仿版图文 · 视觉解析 + 本机高保真渲染",
        "version": "1.0.0",
        "summary": "上传 1 张爆款排版/卡片参考图并输入新文字，云端提取参考图的主色板、深浅基底与版式骨架（可选 VLM 视觉增强），编译为自适应排版指令交由本机高保真出图；支持多轮反馈微调并另存为客户级模板。",
        "execution_mode": "client_hybrid",
        "required_packs": [],
        "optional_packs": ["pack-web-render", "pack-fonts-cjk"],
        "tags": {
            "input_modalities": ["text", "image"],
            "output_modalities": ["card_images", "cover_image"],
            "target_channels": ["xiaohongshu", "wechat_mp", "moments"],
            "content_scenarios": ["style_clone", "knowledge_explainer", "comparison"],
            "execution_profile": {
                "modes": ["client_hybrid"],
                "required_packs": [],
                "supported_os": ["windows", "macos"],
                "duration_tier": "fast_<15s",
                "external_cost": "零外部绘图费用（本机精准中文字渲染）",
            },
            "creation_hints": {
                "best_length_range": "80 – 1000 字 + 1 张排版参考图",
                "recommended_aspect": "自动跟随参考图画幅（3:4 / 1:1 / 封面）",
                "channel_weight": {"xiaohongshu": 5, "wechat_mp": 5, "moments": 4},
            },
        },
        "knowledge_policy": {
            "enabled": False,
            "mode": "none",
            "preferred_categories": [],
            "verified_only": True,
        },
        "options_schema": {
            "layout_archetype": list(LAYOUT_ARCHETYPES.keys()),
            "deck_format": ["xhs_3x4", "wechat_cover_pair", "square_1x1"],
            "max_cards": [3, 4, 6],
        },
    },
    {
        "id": "workshop-timeline-flat",
        "name": "平涂矢量信息动画 · 本机 Chrome CDP 加速",
        "version": "1.0.0",
        "summary": "云端完成配音、词级对齐、AI 分镜与三轨拟真音效混音，下发轻量矢量舞台包由厚客户端 Chrome CDP + FFmpeg 本地 1920×1080@30fps 极速出片（无节点自动回落云端）。",
        "execution_mode": "client_hybrid",
        "required_packs": ["pack-media-core", "pack-web-render"],
        "optional_packs": ["pack-fonts-web", "pack-fonts-cjk"],
        "tags": {
            "input_modalities": ["text"],
            "output_modalities": ["video_landscape", "cover_image"],
            "target_channels": ["douyin", "channels", "xiaohongshu"],
            "content_scenarios": ["knowledge_explainer", "storytelling", "comparison"],
            "execution_profile": {
                "modes": ["client_hybrid"],
                "required_packs": ["pack-media-core", "pack-web-render"],
                "supported_os": ["windows", "macos"],
                "duration_tier": "medium_1-3m",
                "external_cost": "仅云端配音与导演 Token（渲染零服务器算力）",
            },
            "creation_hints": {
                "best_length_range": "200 – 2500 字",
                "recommended_aspect": "16:9 横屏（1920×1080@30fps）",
                "channel_weight": {"douyin": 5, "channels": 5, "xiaohongshu": 4},
            },
        },
        "knowledge_policy": {"enabled": False, "mode": "none", "preferred_categories": [], "verified_only": True},
        "options_schema": {"scheme": ["flat"], "variant": ["vector"], "aspect_ratio": ["16:9"]},
    },
    {
        "id": "workshop-timeline-markmap",
        "name": "思维导图动态讲解 · 本机 Chrome CDP 加速",
        "version": "1.0.0",
        "summary": "云端编译大纲、测量节点字盒并构建单文件思维导图时间轴播放器，交由厚客户端本地渲染 1920×1080@30fps 镜头推近与手绘红圈荧光标注成片。",
        "execution_mode": "client_hybrid",
        "required_packs": ["pack-media-core", "pack-web-render"],
        "optional_packs": ["pack-fonts-web", "pack-fonts-cjk"],
        "tags": {
            "input_modalities": ["text"],
            "output_modalities": ["video_landscape", "cover_image"],
            "target_channels": ["douyin", "channels", "xiaohongshu"],
            "content_scenarios": ["knowledge_explainer", "comparison"],
            "execution_profile": {
                "modes": ["client_hybrid"],
                "required_packs": ["pack-media-core", "pack-web-render"],
                "supported_os": ["windows", "macos"],
                "duration_tier": "medium_1-3m",
                "external_cost": "仅云端配音与大纲 Token（渲染零服务器算力）",
            },
            "creation_hints": {
                "best_length_range": "200 – 2500 字",
                "recommended_aspect": "16:9 横屏（1920×1080@30fps）",
                "channel_weight": {"douyin": 5, "channels": 5, "xiaohongshu": 4},
            },
        },
        "knowledge_policy": {"enabled": False, "mode": "none", "preferred_categories": [], "verified_only": True},
        "options_schema": {"scheme": ["markmap"], "variant": ["mindmap"], "aspect_ratio": ["16:9"]},
    },
    {
        "id": "workshop-timeline-lanshu",
        "name": "蓝书信息图 10 套风格 · 本机 Chrome CDP 加速",
        "version": "1.0.0",
        "summary": "覆盖留白、信号、手帐、立体书、波普漫画、图纸、黑板报、推演、案卷、小剧场 10 套风格；云端完成剧本编排与音效混音，客户端共享 pack-fonts-web 本地极速渲染成片。",
        "execution_mode": "client_hybrid",
        "required_packs": ["pack-media-core", "pack-web-render"],
        "optional_packs": ["pack-fonts-web", "pack-fonts-cjk"],
        "tags": {
            "input_modalities": ["text"],
            "output_modalities": ["video_landscape", "cover_image"],
            "target_channels": ["douyin", "channels", "xiaohongshu"],
            "content_scenarios": ["knowledge_explainer", "case_review", "comparison"],
            "execution_profile": {
                "modes": ["client_hybrid"],
                "required_packs": ["pack-media-core", "pack-web-render"],
                "supported_os": ["windows", "macos"],
                "duration_tier": "medium_1-3m",
                "external_cost": "仅云端配音与分镜 Token（渲染零服务器算力）",
            },
            "creation_hints": {
                "best_length_range": "200 – 2500 字",
                "recommended_aspect": "16:9 横屏（1920×1080@30fps）",
                "channel_weight": {"douyin": 5, "channels": 5, "xiaohongshu": 4},
            },
        },
        "knowledge_policy": {"enabled": False, "mode": "none", "preferred_categories": [], "verified_only": True},
        "options_schema": {
            "scheme": ["lanshu"],
            "variant": ["editorial", "signal", "notebook", "paper", "comic", "drafting", "chalkboard", "reasoning", "casefile", "sitcom"],
            "aspect_ratio": ["16:9"],
        },
    },
]

PILOT_SKILLS_BY_ID: dict[str, dict[str, Any]] = {s["id"]: s for s in PILOT_SKILLS}


def get_pilot_skill(skill_id: str) -> dict[str, Any] | None:
    return PILOT_SKILLS_BY_ID.get(str(skill_id or "").strip())


def _clean_text_lines(raw_text: str) -> list[str]:
    text = str(raw_text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return []
    lines = [re.sub(r"^[#>*\-•\s]+", "", ln).strip() for ln in text.split("\n")]
    return [ln for ln in lines if ln]


def _split_into_cards(title: str, raw_text: str, max_cards: int = 6) -> list[dict[str, Any]]:
    lines = _clean_text_lines(raw_text)
    if not lines:
        lines = [title or "获客空间 · 本机工坊示例卡片"]
    cover_title = (title or lines[0])[:38]
    body_lines = lines[1:] if (len(lines) > 1 and lines[0] == cover_title) else lines
    if not body_lines:
        body_lines = [cover_title]

    # Split long single paragraph into sentence bullets
    segments: list[str] = []
    for ln in body_lines:
        if len(ln) <= 68:
            segments.append(ln)
        else:
            parts = [p.strip() for p in re.split(r"(?<=[。！？!?；;])", ln) if p.strip()]
            segments.extend(parts or [ln])

    cards: list[dict[str, Any]] = [
        {
            "index": 1,
            "kind": "cover",
            "eyebrow": "核心观点 · 本机工坊",
            "heading": cover_title,
            "bullets": segments[:2],
            "footer": "左滑查看重点拆解",
        }
    ]
    remain = segments[2:] if len(segments) > 2 else segments
    max_body_cards = max(1, min(int(max_cards or 6) - 1, 7))
    chunk_size = max(2, (len(remain) + max_body_cards - 1) // max_body_cards)
    idx = 2
    for start in range(0, len(remain), chunk_size):
        chunk = remain[start : start + chunk_size]
        if not chunk:
            continue
        heading = chunk[0][:24] if len(chunk[0]) > 24 else chunk[0]
        cards.append(
            {
                "index": idx,
                "kind": "content",
                "eyebrow": f"要点 {idx - 1:02d}",
                "heading": heading,
                "bullets": chunk[:4],
                "footer": f"第 {idx} 页",
            }
        )
        idx += 1
        if len(cards) >= max(2, int(max_cards or 6)):
            break
    return cards


def resolve_effective_card_theme(opts: dict[str, Any] | None) -> dict[str, Any]:
    o = opts or {}
    hx = normalize_hex_color(o.get("primary_color"))
    if hx:
        return derive_semantic_palette(hx, str(o.get("tone_mode") or "auto"))
    theme_id = str(o.get("theme") or "bone_vermilion")
    return CARD_THEMES.get(theme_id, CARD_THEMES["bone_vermilion"])


def resolve_effective_video_theme(opts: dict[str, Any] | None) -> dict[str, Any]:
    o = opts or {}
    hx = normalize_hex_color(o.get("primary_color"))
    if hx:
        return derive_semantic_palette(hx, str(o.get("tone_mode") or "dark"))
    theme_id = str(o.get("theme") or "arcade")
    return VIDEO_THEMES.get(theme_id, VIDEO_THEMES["arcade"])


def compile_social_card_plan(
    *,
    job_id: str,
    title: str,
    source_text: str,
    image_token: str | None = None,
    options: dict[str, Any] | None = None,
    render_tier: str = "final",
) -> dict[str, Any]:
    opts = options or {}
    theme = resolve_effective_card_theme(opts)
    deck_format = str(opts.get("deck_format") or "xhs_3x4")
    if deck_format not in ("xhs_3x4", "wechat_cover_pair", "square_1x1"):
        deck_format = "xhs_3x4"
    max_cards = max(2, min(8, int(opts.get("max_cards") or 4)))
    font_scale = max(0.8, min(1.35, float(opts.get("font_scale") or 1.0)))
    layout_archetype = str(opts.get("layout_archetype") or "editorial_framed")
    if layout_archetype not in LAYOUT_ARCHETYPES:
        layout_archetype = "editorial_framed"
    cards = _split_into_cards(title, source_text, max_cards=max_cards)

    eff_tier = str(opts.get("render_tier") or render_tier or "final")
    render_spec = resolve_render_spec(
        render_tier=eff_tier,
        modality="image",
        deck_format=deck_format,
        platform_preset=opts.get("platform_preset"),
        custom_width=opts.get("custom_width"),
        custom_height=opts.get("custom_height"),
        quality_tier=str(opts.get("quality_tier") or "standard"),
        max_file_mb=opts.get("max_file_mb"),
        image_format=opts.get("image_format"),
    )

    plan = {
        "protocol_version": "v1",
        "job_id": job_id,
        "skill_id": "workshop-social-card-local",
        "render_spec": render_spec,
        "pack_requirements": {},
        "optional_packs": ["pack-fonts-cjk"],
        "steps": [
            {
                "step_id": "render_cards",
                "op": "image.render_social_cards",
                "params": {
                    "deck_format": render_spec["deck_format"],
                    "width": render_spec["width"],
                    "height": render_spec["height"],
                    "image_format": render_spec["image_format"],
                    "jpeg_quality": render_spec["jpeg_quality"],
                    "max_file_mb": render_spec["max_file_mb"],
                    "render_tier": render_spec["render_tier"],
                    "theme": theme,
                    "layout_archetype": layout_archetype,
                    "font_scale": font_scale,
                    "cards": cards,
                    "hero_image": image_token or "",
                },
            }
        ],
    }
    audit_execution_plan(plan)
    return plan


def _escape_html_inline(text: str) -> str:
    return (
        str(text or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def compile_style_clone_plan(
    *,
    job_id: str,
    title: str,
    source_text: str,
    style_profile: dict[str, Any] | None = None,
    image_token: str | None = None,
    options: dict[str, Any] | None = None,
    use_html_render: bool = False,
    render_tier: str = "final",
) -> dict[str, Any]:
    """Compile a reference-image style-cloned card deck from extracted visual DNA + user's new text."""
    opts = dict(options or {})
    prof = dict(style_profile or {})

    # Merge extracted visual DNA as defaults, while explicit user overrides win
    if prof.get("primary_color") and not opts.get("primary_color"):
        opts["primary_color"] = prof["primary_color"]
    if prof.get("tone_mode") and not opts.get("tone_mode"):
        opts["tone_mode"] = prof["tone_mode"]
    if prof.get("layout_archetype") and not opts.get("layout_archetype"):
        opts["layout_archetype"] = prof["layout_archetype"]
    if prof.get("deck_format") and not opts.get("deck_format"):
        opts["deck_format"] = prof["deck_format"]
    if prof.get("font_scale") and not opts.get("font_scale"):
        opts["font_scale"] = prof["font_scale"]

    theme = resolve_effective_card_theme(opts)
    deck_format = str(opts.get("deck_format") or "xhs_3x4")
    if deck_format not in ("xhs_3x4", "wechat_cover_pair", "square_1x1"):
        deck_format = "xhs_3x4"
    max_cards = max(2, min(6, int(opts.get("max_cards") or 4)))
    font_scale = max(0.8, min(1.35, float(opts.get("font_scale") or 1.0)))
    archetype = str(opts.get("layout_archetype") or "editorial_framed")
    if archetype not in LAYOUT_ARCHETYPES:
        archetype = "editorial_framed"
    cards = _split_into_cards(title, source_text, max_cards=max_cards)
    eyebrow_tag = (prof.get("decorations") or ["仿版精选"])[0][:10]
    for idx, c in enumerate(cards, start=1):
        c["eyebrow"] = eyebrow_tag if idx == 1 else f"要点 {idx - 1:02d}"
        c["footer"] = f"获客空间 · 仿版视觉 ({LAYOUT_ARCHETYPES.get(archetype, archetype)[:8]})"

    eff_tier = str(opts.get("render_tier") or render_tier or "final")
    render_spec = resolve_render_spec(
        render_tier=eff_tier,
        modality="image",
        deck_format=deck_format,
        platform_preset=opts.get("platform_preset"),
        custom_width=opts.get("custom_width"),
        custom_height=opts.get("custom_height"),
        quality_tier=str(opts.get("quality_tier") or "standard"),
        max_file_mb=opts.get("max_file_mb"),
        image_format=opts.get("image_format"),
    )

    if use_html_render:
        w, h = int(render_spec["width"]), int(render_spec["height"])
        steps: list[dict[str, Any]] = []
        radius = int(prof.get("border_radius") or 28)
        for idx, card in enumerate(cards, start=1):
            li_html = "".join(f"<li>{_escape_html_inline(b)}</li>" for b in (card.get("bullets") or []))
            header_css = (
                f"background:{theme['accent']};color:#fff;padding:44px 52px;border-radius:{radius}px {radius}px 0 0;margin:-64px -64px 40px -64px;"
                if archetype == "split_header"
                else f"border-left:10px solid {theme['accent']};padding-left:28px;margin-bottom:36px;"
            )
            html_doc = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><style>
*{{box-sizing:border-box;margin:0;padding:0}}
body{{width:{w}px;height:{h}px;background:{theme['bg']};color:{theme['ink']};font-family:"PingFang SC","Noto Sans SC","Microsoft YaHei",sans-serif;display:flex;align-items:center;justify-content:center;padding:56px}}
.card{{width:100%;height:100%;background:{theme['surface']};border:3px solid {theme['line']};border-radius:{radius}px;padding:64px;display:flex;flex-direction:column;justify-content:space-between;overflow:hidden}}
.hdr{{{header_css}}}
.tag{{display:inline-block;background:{'#ffffff26' if archetype == 'split_header' else theme['accent']};color:#fff;font-size:{int(26 * font_scale)}px;font-weight:700;padding:10px 24px;border-radius:999px;margin-bottom:20px}}
h1{{font-size:{int(58 * font_scale)}px;line-height:1.25;font-weight:800}}
ul{{list-style:none;display:grid;gap:24px}}
li{{font-size:{int(34 * font_scale)}px;line-height:1.55;padding:22px 26px;background:{theme['bg']};border-radius:18px;border-left:6px solid {theme['accent']}}}
footer{{border-top:2px solid {theme['line']};padding-top:24px;display:flex;justify-content:space-between;color:{theme['muted']};font-size:{int(24 * font_scale)}px}}
</style></head><body><div class="card"><div><div class="hdr"><div class="tag">{_escape_html_inline(card['eyebrow'])}</div><h1>{_escape_html_inline(card['heading'])}</h1></div><ul>{li_html}</ul></div><footer><span>{_escape_html_inline(card['footer'])}</span><span>{idx:02d} / {len(cards):02d}</span></footer></div></body></html>"""
            steps.append({
                "step_id": f"render_clone_html_{idx:02d}",
                "op": "render.html_snapshot",
                "params": {
                    "html": html_doc,
                    "width": w,
                    "height": h,
                    "render_tier": render_spec["render_tier"],
                    "output_name": f"style-clone-{idx:02d}.png",
                    "title": f"参考图仿版卡片 第 {idx} 页",
                },
            })
        plan = {
            "protocol_version": "v1",
            "job_id": job_id,
            "skill_id": "workshop-style-clone-local",
            "render_spec": render_spec,
            "pack_requirements": {"pack-web-render": "^1.0.0"},
            "optional_packs": ["pack-fonts-cjk"],
            "steps": steps,
        }
    else:
        plan = {
            "protocol_version": "v1",
            "job_id": job_id,
            "skill_id": "workshop-style-clone-local",
            "render_spec": render_spec,
            "pack_requirements": {},
            "optional_packs": ["pack-fonts-cjk"],
            "steps": [
                {
                    "step_id": "render_style_clone_cards",
                    "op": "image.render_social_cards",
                    "params": {
                        "deck_format": render_spec["deck_format"],
                        "width": render_spec["width"],
                        "height": render_spec["height"],
                        "image_format": render_spec["image_format"],
                        "jpeg_quality": render_spec["jpeg_quality"],
                        "max_file_mb": render_spec["max_file_mb"],
                        "render_tier": render_spec["render_tier"],
                        "theme": theme,
                        "layout_archetype": archetype,
                        "font_scale": font_scale,
                        "cards": cards,
                        "hero_image": image_token or "",
                    },
                }
            ],
        }
    audit_execution_plan(plan)
    return plan


def compile_media_video_plan(
    *,
    job_id: str,
    title: str,
    source_text: str,
    video_token: str | None = None,
    image_token: str | None = None,
    options: dict[str, Any] | None = None,
    render_tier: str = "final",
) -> dict[str, Any]:
    opts = options or {}
    theme = resolve_effective_video_theme(opts)
    aspect_ratio = "16:9" if str(opts.get("aspect_ratio") or "9:16") == "16:9" else "9:16"
    eff_tier = str(opts.get("render_tier") or render_tier or "final")
    render_spec = resolve_render_spec(
        render_tier=eff_tier,
        modality="video",
        aspect_ratio=aspect_ratio,
        platform_preset=opts.get("platform_preset"),
        custom_width=opts.get("custom_width"),
        custom_height=opts.get("custom_height"),
        custom_fps=opts.get("custom_fps"),
        quality_tier=str(opts.get("quality_tier") or "standard"),
        max_file_mb=opts.get("max_file_mb"),
    )
    width, height = int(render_spec["width"]), int(render_spec["height"])
    fps = int(render_spec["fps"])
    sec_per_slide = float(opts.get("seconds_per_slide") or 3.0)
    sec_per_slide = max(1.5, min(8.0, sec_per_slide))
    font_scale = max(0.8, min(1.35, float(opts.get("font_scale") or 1.0)))

    if video_token:
        # Polish / repackage an existing video on the client machine with isolated FFmpeg
        banner_title = (title or (_clean_text_lines(source_text)[0] if _clean_text_lines(source_text) else "本机工坊成片"))[:28]
        plan = {
            "protocol_version": "v1",
            "job_id": job_id,
            "skill_id": "workshop-media-video-local",
            "render_spec": render_spec,
            "pack_requirements": {
                "pack-media-core": "^1.0.0",
                "pack-fonts-cjk": "^1.0.0",
            },
            "steps": [
                {
                    "step_id": "probe_source",
                    "op": "media.probe",
                    "params": {"input_file": video_token},
                },
                {
                    "step_id": "polish_video",
                    "op": "media.video_polish",
                    "params": {
                        "input_file": video_token,
                        "width": width,
                        "height": height,
                        "fps": fps,
                        "crf": render_spec["crf"],
                        "ffmpeg_preset": render_spec["ffmpeg_preset"],
                        "target_bitrate_kbps": render_spec["target_bitrate_kbps"],
                        "max_file_mb": render_spec["max_file_mb"],
                        "safe_area": render_spec["safe_area"],
                        "render_tier": render_spec["render_tier"],
                        "banner_title": banner_title,
                        "accent_color": theme["accent"],
                        "extract_cover": True,
                    },
                },
                {
                    "step_id": "probe_output",
                    "op": "media.probe",
                    "params": {"input_file": "@step:polish_video.video_path"},
                },
            ],
        }
    else:
        cards = _split_into_cards(title, source_text, max_cards=5)
        slides = [
            {
                "index": c["index"],
                "tag": c["eyebrow"],
                "heading": c["heading"],
                "lines": c["bullets"],
                "duration_sec": sec_per_slide,
                "caption": (c["bullets"][0] if c["bullets"] else c["heading"])[:44],
            }
            for c in cards
        ]
        plan = {
            "protocol_version": "v1",
            "job_id": job_id,
            "skill_id": "workshop-media-video-local",
            "render_spec": render_spec,
            "pack_requirements": {
                "pack-media-core": "^1.0.0",
                "pack-fonts-cjk": "^1.0.0",
            },
            "steps": [
                {
                    "step_id": "render_frames",
                    "op": "image.render_storyboard_frames",
                    "params": {
                        "width": width,
                        "height": height,
                        "safe_area": render_spec["safe_area"],
                        "render_tier": render_spec["render_tier"],
                        "theme": theme,
                        "font_scale": font_scale,
                        "slides": slides,
                        "hero_image": image_token or "",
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
                        "crf": render_spec["crf"],
                        "ffmpeg_preset": render_spec["ffmpeg_preset"],
                        "target_bitrate_kbps": render_spec["target_bitrate_kbps"],
                        "max_file_mb": render_spec["max_file_mb"],
                        "render_tier": render_spec["render_tier"],
                        "prefer_hw_encode": True,
                        "extract_cover": True,
                    },
                },
                {
                    "step_id": "probe_output",
                    "op": "media.probe",
                    "params": {"input_file": "@step:assemble_mp4.video_path"},
                },
            ],
        }
    audit_execution_plan(plan)
    return plan


def audit_execution_plan(plan: dict[str, Any]) -> dict[str, Any]:
    """Verify an Execution Plan uses only whitelisted atomic ops and leaks no Skill source/secrets."""
    if not isinstance(plan, dict):
        raise ValueError("Execution Plan 必须是 JSON 对象")
    steps = plan.get("steps")
    if not isinstance(steps, list) or not steps:
        raise ValueError("Execution Plan 必须包含至少一个原子步骤")

    def _scan_keys(obj: Any) -> None:
        if isinstance(obj, dict):
            for k, v in obj.items():
                if str(k).lower() in _FORBIDDEN_PLAN_KEYS:
                    raise ValueError(f"安全审计拦截：Execution Plan 禁止包含敏感字段 {k}")
                _scan_keys(v)
        elif isinstance(obj, list):
            for item in obj:
                _scan_keys(item)

    _scan_keys(plan)
    ops: list[str] = []
    for step in steps:
        if not isinstance(step, dict):
            raise ValueError("Execution Plan 步骤必须是对象")
        op = str(step.get("op") or "").strip()
        if op not in ALLOWED_ATOMIC_OPS:
            raise ValueError(f"安全审计拦截：未授权的端侧原子操作 {op}")
        ops.append(op)

    canonical = json.dumps(plan, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return {
        "passed": True,
        "step_count": len(steps),
        "atomic_ops": ops,
        "plan_bytes": len(canonical),
        "plan_sha256": hashlib.sha256(canonical).hexdigest()[:16],
        "contains_skill_source": False,
    }
