"""Unified Render Profile Standard (`demo` lightweight tier vs `final` platform/custom tier)
and Zero-AI Master Execution Plan Retargeting.

Core architecture:
1. ONE single `demo` lightweight standard across the entire platform:
   - Skill fixed reference Demos (preset / studio verify / manual upload)
   - Customer-level Skill pinned Demos
   - Per-job fast preview before high-res final rendering & multi-round feedback
   Image demo: 0.5x scale (e.g. 540x720 for 3:4), JPEG quality 82 (~30-100 KB/card).
   Video demo: 480p short edge (480x854 or 854x480), 15fps, CRF 28, ultrafast (~0.5-1.5 MB).
2. `final` tier supports curated platform presets (Xiaohongshu, Douyin, WeChat Channels,
   WeChat Official Account, Moments, 720p fast) plus custom width/height/fps/quality/max_file_mb.
3. Zero-AI Final Rendering: `retarget_master_plan()` takes a confirmed job's saved Master Execution
   Plan and swaps ONLY the rendering dimensions/fps/codec/quality/safe-area parameters — ZERO LLM
   calls, ZERO content drift, and supports exporting multiple platform finals from one confirmed Demo.
"""
from __future__ import annotations

import copy
from typing import Any

from fastapi import HTTPException

DEMO_PROFILE_SPEC: dict[str, Any] = {
    "id": "demo_unified",
    "label": "统一极轻 Demo 标准（展示专用高压缩）",
    "image": {
        "scale": 0.44,
        "default_sizes": {
            "xhs_3x4": (480, 640),
            "square_1x1": (480, 480),
            "wechat_cover_pair": (450, 192),
        },
        "image_format": "webp",
        "jpeg_quality": 72,
        "max_file_mb": 0.25,
    },
    "video": {
        "short_edge": 360,
        "default_sizes": {
            "9:16": (360, 640),
            "16:9": (640, 360),
        },
        "fps": 12,
        "crf": 32,
        "ffmpeg_preset": "veryfast",
        "target_bitrate_kbps": 260,
        "audio_bitrate_kbps": 32,
        "max_duration_sec": 30,
        "max_file_mb": 2.0,
    },
}

QUALITY_TIER_SETTINGS: dict[str, dict[str, Any]] = {
    "fast": {"label": "轻量极速", "jpeg_quality": 85, "crf": 24, "ffmpeg_preset": "fast", "bitrate_factor": 0.72},
    "standard": {"label": "标准高清（推荐）", "jpeg_quality": 92, "crf": 20, "ffmpeg_preset": "medium", "bitrate_factor": 1.0},
    "high": {"label": "极致原画", "jpeg_quality": 96, "crf": 17, "ffmpeg_preset": "slow", "bitrate_factor": 1.35},
}

PLATFORM_EXPORT_PRESETS: list[dict[str, Any]] = [
    {
        "id": "xhs_cards_3x4",
        "platform": "xiaohongshu",
        "name": "小红书 · 爆款组图 (3:4)",
        "modality": "image",
        "deck_format": "xhs_3x4",
        "aspect_ratio": "3:4",
        "width": 1080,
        "height": 1440,
        "image_format": "png",
        "jpeg_quality": 94,
        "max_file_mb": 5.0,
        "safe_area": "none",
        "note": "官方 3:4 黄金比例，免二次裁切，单张 ≤ 5 MB",
    },
    {
        "id": "wechat_mp_cover",
        "platform": "wechat_mp",
        "name": "公众号 · 图文双封面 (2.35:1 + 1:1)",
        "modality": "image",
        "deck_format": "wechat_cover_pair",
        "aspect_ratio": "2.35:1",
        "width": 900,
        "height": 383,
        "image_format": "jpeg",
        "jpeg_quality": 92,
        "max_file_mb": 2.0,
        "safe_area": "none",
        "note": "自动输出 900×383 主封面 + 500×500 次封面，严控 ≤ 2 MB",
    },
    {
        "id": "moments_square_1x1",
        "platform": "moments",
        "name": "微信朋友圈 · 高清方图 (1:1)",
        "modality": "image",
        "deck_format": "square_1x1",
        "aspect_ratio": "1:1",
        "width": 1080,
        "height": 1080,
        "image_format": "jpeg",
        "jpeg_quality": 90,
        "max_file_mb": 2.0,
        "safe_area": "none",
        "note": "九宫格/单图不糊，单张 ≤ 2 MB",
    },
    {
        "id": "douyin_portrait_1080p",
        "platform": "douyin",
        "name": "抖音 · 高清竖屏 (1080×1920 @ 30fps)",
        "modality": "video",
        "aspect_ratio": "9:16",
        "width": 1080,
        "height": 1920,
        "fps": 30,
        "crf": 20,
        "ffmpeg_preset": "medium",
        "target_bitrate_kbps": 6500,
        "max_file_mb": 200.0,
        "safe_area": "douyin",
        "note": "H.264 + faststart，底部/右侧留出抖音 UI 安全区防字幕遮挡",
    },
    {
        "id": "xhs_video_1080p",
        "platform": "xiaohongshu",
        "name": "小红书 · 竖屏视频 (1080×1920 @ 30fps)",
        "modality": "video",
        "aspect_ratio": "9:16",
        "width": 1080,
        "height": 1920,
        "fps": 30,
        "crf": 21,
        "ffmpeg_preset": "medium",
        "target_bitrate_kbps": 5000,
        "max_file_mb": 150.0,
        "safe_area": "xiaohongshu",
        "note": "清晰度与体积均衡，底部留出小红书文案安全区",
    },
    {
        "id": "channels_portrait_1080p",
        "platform": "channels",
        "name": "微信视频号 · 竖屏 (1080×1920 @ 30fps)",
        "modality": "video",
        "aspect_ratio": "9:16",
        "width": 1080,
        "height": 1920,
        "fps": 30,
        "crf": 21,
        "ffmpeg_preset": "medium",
        "target_bitrate_kbps": 6000,
        "max_file_mb": 200.0,
        "safe_area": "channels",
        "note": "适配微信视频号转码参数，播放流畅清晰",
    },
    {
        "id": "channels_landscape_1080p",
        "platform": "channels",
        "name": "视频号 / B站 · 横屏 (1920×1080 @ 30fps)",
        "modality": "video",
        "aspect_ratio": "16:9",
        "width": 1920,
        "height": 1080,
        "fps": 30,
        "crf": 20,
        "ffmpeg_preset": "medium",
        "target_bitrate_kbps": 7000,
        "max_file_mb": 250.0,
        "safe_area": "none",
        "note": "横屏深度讲解与 PPT 图解视频标准高清档",
    },
    {
        "id": "hd_720p_fast",
        "platform": "universal",
        "name": "通用 · 720p 轻量分享 (720×1280 @ 24fps)",
        "modality": "video",
        "aspect_ratio": "9:16",
        "width": 720,
        "height": 1280,
        "fps": 24,
        "crf": 23,
        "ffmpeg_preset": "fast",
        "target_bitrate_kbps": 2500,
        "max_file_mb": 50.0,
        "safe_area": "none",
        "note": "适合微信群/私聊快速转发，体积小、导出快",
    },
]

PLATFORM_PRESETS_BY_ID: dict[str, dict[str, Any]] = {p["id"]: p for p in PLATFORM_EXPORT_PRESETS}


def _even(val: int, lo: int = 240, hi: int = 3840) -> int:
    clamped = max(lo, min(hi, int(val)))
    return clamped if clamped % 2 == 0 else clamped - 1


def resolve_render_spec(
    *,
    render_tier: str = "demo",
    modality: str = "image",
    deck_format: str = "xhs_3x4",
    aspect_ratio: str = "9:16",
    platform_preset: str | None = None,
    custom_width: int | None = None,
    custom_height: int | None = None,
    custom_fps: int | None = None,
    quality_tier: str = "standard",
    max_file_mb: float | None = None,
    image_format: str | None = None,
) -> dict[str, Any]:
    """Resolve exact bounded rendering parameters for either unified `demo` tier or `final` tier."""
    tier = "final" if str(render_tier or "demo").lower() == "final" else "demo"
    mod = "video" if str(modality or "image").lower() == "video" else "image"

    preset = PLATFORM_PRESETS_BY_ID.get(str(platform_preset or "").strip()) if platform_preset else None
    if platform_preset and not preset:
        raise HTTPException(422, f"未知的平台导出预设: {platform_preset}")

    q_cfg = QUALITY_TIER_SETTINGS.get(str(quality_tier or "standard"), QUALITY_TIER_SETTINGS["standard"])

    if mod == "image":
        eff_deck = str((preset or {}).get("deck_format") or deck_format or "xhs_3x4")
        if eff_deck not in ("xhs_3x4", "square_1x1", "wechat_cover_pair"):
            eff_deck = "xhs_3x4"
        if tier == "demo":
            w, h = DEMO_PROFILE_SPEC["image"]["default_sizes"].get(eff_deck, (480, 640))
            eff_fmt = str(DEMO_PROFILE_SPEC["image"]["image_format"] or "webp")
            eff_qual = int(DEMO_PROFILE_SPEC["image"]["jpeg_quality"])
            eff_max_mb = float(DEMO_PROFILE_SPEC["image"]["max_file_mb"])
            label = f"统一 Demo 预览 ({w}×{h} {eff_fmt.upper()})"
        else:
            default_final = {
                "xhs_3x4": (1080, 1440),
                "square_1x1": (1080, 1080),
                "wechat_cover_pair": (900, 383),
            }[eff_deck]
            w = int(custom_width or (preset or {}).get("width") or default_final[0])
            h = int(custom_height or (preset or {}).get("height") or default_final[1])
            w = max(320, min(3840, w))
            h = max(180, min(3840, h))
            eff_fmt = str(image_format or (preset or {}).get("image_format") or "png").lower()
            if eff_fmt not in ("png", "jpeg", "webp"):
                eff_fmt = "png"
            eff_qual = int(q_cfg["jpeg_quality"])
            if preset and quality_tier == "standard":
                eff_qual = int(preset.get("jpeg_quality") or eff_qual)
            eff_max_mb = float(max_file_mb) if max_file_mb else float((preset or {}).get("max_file_mb") or 10.0)
            eff_max_mb = max(0.2, min(50.0, eff_max_mb))
            label = f"{(preset or {}).get('name') or '自定义高清正片'} ({w}×{h})"
        return {
            "render_tier": tier,
            "modality": "image",
            "platform_preset": (preset or {}).get("id") or "",
            "preset_label": label,
            "deck_format": eff_deck,
            "width": w,
            "height": h,
            "image_format": eff_fmt,
            "jpeg_quality": eff_qual,
            "max_file_mb": eff_max_mb,
            "safe_area": str((preset or {}).get("safe_area") or "none"),
            "quality_tier": str(quality_tier or "standard"),
        }

    # Video modality
    eff_ratio = str((preset or {}).get("aspect_ratio") or aspect_ratio or "9:16")
    if eff_ratio not in ("9:16", "16:9"):
        eff_ratio = "9:16"

    if tier == "demo":
        w, h = DEMO_PROFILE_SPEC["video"]["default_sizes"].get(eff_ratio, (360, 640))
        w, h = _even(w), _even(h)
        fps = int(DEMO_PROFILE_SPEC["video"]["fps"])
        crf = int(DEMO_PROFILE_SPEC["video"]["crf"])
        ff_preset = str(DEMO_PROFILE_SPEC["video"]["ffmpeg_preset"])
        bitrate = int(DEMO_PROFILE_SPEC["video"]["target_bitrate_kbps"])
        eff_max_mb = float(DEMO_PROFILE_SPEC["video"]["max_file_mb"])
        safe_area = "none"
        label = f"统一 Demo 预览 ({w}×{h} @ {fps}fps)"
    else:
        default_v = (1920, 1080) if eff_ratio == "16:9" else (1080, 1920)
        w = _even(int(custom_width or (preset or {}).get("width") or default_v[0]))
        h = _even(int(custom_height or (preset or {}).get("height") or default_v[1]))
        fps = max(12, min(60, int(custom_fps or (preset or {}).get("fps") or 30)))
        base_crf = int((preset or {}).get("crf") or q_cfg["crf"])
        crf = base_crf if quality_tier == "standard" else int(q_cfg["crf"])
        ff_preset = str((preset or {}).get("ffmpeg_preset") or q_cfg["ffmpeg_preset"]) if quality_tier == "standard" else str(q_cfg["ffmpeg_preset"])
        base_br = int((preset or {}).get("target_bitrate_kbps") or 6000)
        bitrate = max(400, min(25000, int(base_br * float(q_cfg["bitrate_factor"]))))
        eff_max_mb = float(max_file_mb) if max_file_mb else float((preset or {}).get("max_file_mb") or 200.0)
        eff_max_mb = max(1.0, min(1000.0, eff_max_mb))
        safe_area = str((preset or {}).get("safe_area") or "none")
        label = f"{(preset or {}).get('name') or '自定义高清视频'} ({w}×{h} @ {fps}fps)"

    return {
        "render_tier": tier,
        "modality": "video",
        "platform_preset": (preset or {}).get("id") or "",
        "preset_label": label,
        "aspect_ratio": eff_ratio,
        "width": w,
        "height": h,
        "fps": fps,
        "crf": crf,
        "ffmpeg_preset": ff_preset,
        "target_bitrate_kbps": bitrate,
        "max_file_mb": eff_max_mb,
        "safe_area": safe_area,
        "quality_tier": str(quality_tier or "standard"),
    }


def infer_plan_primary_modality(plan: dict[str, Any]) -> str:
    ops = [str(s.get("op") or "") for s in (plan.get("steps") or [])]
    if any(op in ("media.assemble_video", "media.video_polish", "media.presenter_package", "image.render_storyboard_frames", "render.timeline_video", "render.pixel_video") for op in ops):
        return "video"
    return "image"


def retarget_master_plan(
    master_plan: dict[str, Any],
    render_spec: dict[str, Any],
    *,
    new_job_id: str,
) -> dict[str, Any]:
    """Zero-AI retargeting: rewrite ONLY resolution/fps/format/bitrate/safe_area on a saved Master Plan.

    Preserves 100% of text, cards, storyboard script, color palette, and layout verbatim.
    """
    plan = copy.deepcopy(master_plan)
    plan["job_id"] = new_job_id
    plan["render_spec"] = copy.deepcopy(render_spec)

    for step in plan.get("steps") or []:
        op = str(step.get("op") or "")
        params = step.setdefault("params", {})

        if op == "image.render_social_cards":
            if render_spec.get("deck_format"):
                params["deck_format"] = render_spec["deck_format"]
            params["width"] = int(render_spec["width"])
            params["height"] = int(render_spec["height"])
            params["image_format"] = str(render_spec.get("image_format") or "png")
            params["jpeg_quality"] = int(render_spec.get("jpeg_quality") or 92)
            params["max_file_mb"] = float(render_spec.get("max_file_mb") or 10.0)
            params["render_tier"] = str(render_spec.get("render_tier") or "final")

        elif op == "render.html_snapshot":
            params["width"] = int(render_spec["width"])
            params["height"] = int(render_spec["height"])
            params["render_tier"] = str(render_spec.get("render_tier") or "final")

        elif op == "image.render_storyboard_frames":
            params["width"] = int(render_spec["width"])
            params["height"] = int(render_spec["height"])
            params["safe_area"] = str(render_spec.get("safe_area") or "none")
            params["render_tier"] = str(render_spec.get("render_tier") or "final")

        elif op == "render.html_frames":
            params["width"] = int(render_spec["width"])
            params["height"] = int(render_spec["height"])

        elif op == "render.timeline_video":
            params["width"] = int(render_spec["width"])
            params["height"] = int(render_spec["height"])
            params["fps"] = int(render_spec.get("fps") or 30)
            params["render_tier"] = str(render_spec.get("render_tier") or "final")
            params.pop("max_duration_sec", None)
            enc = dict(params.get("encode") or {})
            enc["crf"] = int(render_spec.get("crf") or 20)
            enc["preset"] = str(render_spec.get("ffmpeg_preset") or "faster")
            enc["target_bitrate_kbps"] = int(render_spec.get("target_bitrate_kbps") or 6000)
            enc.pop("max_file_mb", None)
            if params["render_tier"] == "final":
                enc["audio_bitrate_kbps"] = 192
                enc["audio_channels"] = 2
            params["encode"] = enc

        elif op == "render.pixel_video":
            params["width"] = int(render_spec["width"])
            params["height"] = int(render_spec["height"])
            params["fps"] = int(render_spec.get("fps") or 30)
            params["render_tier"] = str(render_spec.get("render_tier") or "final")

        elif op == "media.assemble_video":
            params["width"] = int(render_spec["width"])
            params["height"] = int(render_spec["height"])
            params["fps"] = int(render_spec.get("fps") or 30)
            params["crf"] = int(render_spec.get("crf") or 20)
            params["ffmpeg_preset"] = str(render_spec.get("ffmpeg_preset") or "medium")
            params["target_bitrate_kbps"] = int(render_spec.get("target_bitrate_kbps") or 6000)
            params["max_file_mb"] = float(render_spec.get("max_file_mb") or 200.0)
            params["render_tier"] = str(render_spec.get("render_tier") or "final")

        elif op == "media.video_polish":
            params["width"] = int(render_spec["width"])
            params["height"] = int(render_spec["height"])
            params["fps"] = int(render_spec.get("fps") or 30)
            params["crf"] = int(render_spec.get("crf") or 20)
            params["ffmpeg_preset"] = str(render_spec.get("ffmpeg_preset") or "medium")
            params["target_bitrate_kbps"] = int(render_spec.get("target_bitrate_kbps") or 6000)
            params["max_file_mb"] = float(render_spec.get("max_file_mb") or 200.0)
            params["safe_area"] = str(render_spec.get("safe_area") or "none")
            params["render_tier"] = str(render_spec.get("render_tier") or "final")

        elif op == "media.presenter_package":
            params["aspect_ratio"] = "16:9" if int(render_spec["width"]) > int(render_spec["height"]) else "9:16"
            params["fps"] = int(render_spec.get("fps") or 24)
            params["render_tier"] = str(render_spec.get("render_tier") or "final")

    return plan
