"""Semantic brand color token engine (WCAG 2.1 contrast-safe) & Reference Image Visual Analyzer.

Supports all three style-guidance levels in the Local Workshop:
1. Priority 1: Deterministic primary color + light/dark tone_mode -> full 6+ role safe palette
   (bg, surface, panel, accent, secondary, ink, muted, line) with guaranteed WCAG contrast >= 4.5:1.
2. Priority 2: Reference image analysis (Pillow deterministic color/tone/aspect/whitespace extraction
   + optional VLM enhancement when configured) -> Style Overlay for any existing mature Skill.
3. Priority 3: Visual DNA profile feeding the dedicated `workshop-style-clone-local` Skill
   to compile adaptive HTML/CSS + Pillow cards matching a reference layout with user's new text.
"""
from __future__ import annotations

import base64
import colorsys
import io
import json
import logging
import re
from pathlib import Path
from typing import Any

import httpx
from fastapi import HTTPException
from PIL import Image, ImageStat

from ..db import now, uid

LOG = logging.getLogger("acquisition.local_workshop.style_tokens")

HEX_RE = re.compile(r"^#?([0-9a-fA-F]{6}|[0-9a-fA-F]{3})$")

BRAND_COLOR_PRESETS: list[dict[str, Any]] = [
    {"id": "vermilion", "name": "暖白朱红", "primary_color": "#C8442C", "tone_mode": "light"},
    {"id": "indigo", "name": "商务靛蓝", "primary_color": "#22509E", "tone_mode": "light"},
    {"id": "forest", "name": "健康森绿", "primary_color": "#226448", "tone_mode": "light"},
    {"id": "gold_dark", "name": "高奢黑金", "primary_color": "#EAB308", "tone_mode": "dark"},
    {"id": "amber", "name": "温暖琥珀", "primary_color": "#D97706", "tone_mode": "light"},
    {"id": "berry", "name": "知性酒红", "primary_color": "#9F1239", "tone_mode": "light"},
    {"id": "cyan_dark", "name": "科技青黑", "primary_color": "#22D3EE", "tone_mode": "dark"},
    {"id": "charcoal", "name": "极简炭墨", "primary_color": "#334155", "tone_mode": "light"},
]

LAYOUT_ARCHETYPES: dict[str, str] = {
    "editorial_framed": "杂志边框卡片（留白精致、左竖线标题、要点分块）",
    "bold_poster": "高对比海报风（顶部色块Banner、大号粗标题、强视觉冲击）",
    "minimal_card": "极简留白干货卡（大留白、克制细线、阅读呼吸感强）",
    "split_header": "上下撞色分栏卡（顶栏主色沉浸、下方清爽列表区）",
}


def normalize_hex_color(raw: Any) -> str | None:
    s = str(raw or "").strip()
    m = HEX_RE.match(s)
    if not m:
        return None
    h = m.group(1).upper()
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return f"#{h}"


def _hex_to_rgb01(hx: str) -> tuple[float, float, float]:
    h = hx.lstrip("#")
    return int(h[0:2], 16) / 255.0, int(h[2:4], 16) / 255.0, int(h[4:6], 16) / 255.0


def _rgb01_to_hex(r: float, g: float, b: float) -> str:
    ri = max(0, min(255, int(round(r * 255))))
    gi = max(0, min(255, int(round(g * 255))))
    bi = max(0, min(255, int(round(b * 255))))
    return f"#{ri:02X}{gi:02X}{bi:02X}"


def _hsl_to_hex(h: float, l_val: float, s: float) -> str:
    r, g, b = colorsys.hls_to_rgb(h % 1.0, max(0.0, min(1.0, l_val)), max(0.0, min(1.0, s)))
    return _rgb01_to_hex(r, g, b)


def _relative_luminance(hx: str) -> float:
    def _lin(c: float) -> float:
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = _hex_to_rgb01(hx)
    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def contrast_ratio(hex1: str, hex2: str) -> float:
    l1 = _relative_luminance(hex1)
    l2 = _relative_luminance(hex2)
    hi, lo = (l1, l2) if l1 >= l2 else (l2, l1)
    return round((hi + 0.05) / (lo + 0.05), 2)


def _ensure_min_contrast(fg_h: float, fg_l: float, fg_s: float, bg_hex: str, *, darken: bool, target: float = 4.6) -> str:
    cand = _hsl_to_hex(fg_h, fg_l, fg_s)
    if contrast_ratio(cand, bg_hex) >= target:
        return cand
    l_cur = fg_l
    step = -0.04 if darken else 0.04
    for _ in range(22):
        l_cur = max(0.06, min(0.96, l_cur + step))
        cand = _hsl_to_hex(fg_h, l_cur, fg_s)
        if contrast_ratio(cand, bg_hex) >= target:
            return cand
    return "#111827" if darken else "#F8FAFC"


def derive_semantic_palette(primary_color: str, tone_mode: str = "auto") -> dict[str, Any]:
    """Derive a complete WCAG-safe semantic color token palette from any brand primary Hex."""
    hx = normalize_hex_color(primary_color)
    if not hx:
        raise HTTPException(422, f"无效的主色调色值: {primary_color}（请使用 #RRGGBB 格式，例如 #22509E）")

    r, g, b = _hex_to_rgb01(hx)
    h, l_val, s = colorsys.rgb_to_hls(r, g, b)
    eff_mode = tone_mode if tone_mode in ("light", "dark") else ("dark" if l_val >= 0.62 and s >= 0.5 else "light")

    # Secondary harmonious accent (+32 deg analogous shift)
    sec_h = (h + 0.09) % 1.0

    if eff_mode == "dark":
        bg = _hsl_to_hex(h, 0.09, min(0.32, s * 0.42))
        surface = _hsl_to_hex(h, 0.14, min(0.30, s * 0.38))
        panel = _hsl_to_hex(h, 0.17, min(0.32, s * 0.40))
        ink = _hsl_to_hex(h, 0.95, min(0.14, s * 0.18))
        muted = _hsl_to_hex(h, 0.72, min(0.18, s * 0.25))
        line = _hsl_to_hex(h, 0.28, min(0.28, s * 0.35))
        accent = _ensure_min_contrast(h, max(0.58, min(0.74, l_val)), max(0.55, s), surface, darken=False, target=4.8)
        secondary = _ensure_min_contrast(sec_h, 0.64, max(0.52, s), panel, darken=False, target=4.6)
    else:
        bg = _hsl_to_hex(h, 0.955, min(0.28, s * 0.35))
        surface = _hsl_to_hex(h, 0.992, min(0.16, s * 0.20))
        panel = _hsl_to_hex(h, 0.968, min(0.24, s * 0.30))
        ink = _hsl_to_hex(h, 0.12, min(0.30, s * 0.35))
        muted = _hsl_to_hex(h, 0.40, min(0.18, s * 0.22))
        line = _hsl_to_hex(h, 0.85, min(0.24, s * 0.30))
        accent = _ensure_min_contrast(h, min(0.46, max(0.28, l_val)), max(0.42, s), surface, darken=True, target=4.6)
        secondary = _ensure_min_contrast(sec_h, 0.42, max(0.42, s), panel, darken=True, target=4.5)

    return {
        "id": f"custom_{hx.lstrip('#').lower()}_{eff_mode}",
        "name": f"定制主色 {hx}（{'深底' if eff_mode == 'dark' else '浅底'}）",
        "primary": hx,
        "tone_mode": eff_mode,
        "bg": bg,
        "surface": surface,
        "panel": panel,
        "accent": accent,
        "secondary": secondary,
        "ink": ink,
        "muted": muted,
        "line": line,
        "ink_contrast": contrast_ratio(ink, surface),
        "accent_contrast": contrast_ratio(accent, surface),
    }


def style_refs_root(data_dir: Path) -> Path:
    root = Path(data_dir).resolve() / "workshop-style-refs"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _infer_aspect_and_deck(width: int, height: int) -> tuple[str, str]:
    ratio = width / max(1, height)
    if ratio >= 1.85:
        return "16:9", "wechat_cover_pair"
    if ratio >= 1.25:
        return "16:9", "wechat_cover_pair"
    if 0.88 <= ratio <= 1.15:
        return "1:1", "square_1x1"
    if ratio <= 0.64:
        return "9:16", "xhs_3x4"
    return "3:4", "xhs_3x4"


def _extract_pillow_visual_dna(image_bytes: bytes) -> dict[str, Any]:
    """Zero-dependency deterministic visual analysis via Pillow (palette, tone, aspect, layout cues)."""
    try:
        im = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    except Exception as exc:
        raise HTTPException(422, f"无法解析参考图片，请上传有效的 PNG/JPG/WEBP 图片: {exc}") from exc

    orig_w, orig_h = im.size
    aspect_ratio, deck_format = _infer_aspect_and_deck(orig_w, orig_h)

    # Downscale for fast color & edge statistics
    thumb = im.copy()
    thumb.thumbnail((160, 160))
    tw, th = thumb.size

    # Sample border strip luminance to infer light vs dark canvas background
    border_pixels: list[tuple[int, int, int]] = []
    px = thumb.load()
    margin = max(2, min(tw, th) // 12)
    for x in range(tw):
        for y in range(margin):
            border_pixels.append(px[x, y])
            border_pixels.append(px[x, th - 1 - y])
    for y in range(margin, th - margin):
        for x in range(margin):
            border_pixels.append(px[x, y])
            border_pixels.append(px[tw - 1 - x, y])

    def _luma(rgb: tuple[int, int, int]) -> float:
        return (0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]) / 255.0

    avg_border_luma = sum(_luma(p) for p in border_pixels) / max(1, len(border_pixels))
    tone_mode = "dark" if avg_border_luma < 0.44 else "light"

    # Quantize to 20 dominant colors and pick the strongest chromatic primary color
    q = thumb.quantize(colors=20, method=Image.Quantize.MEDIANCUT).convert("RGB")
    color_counts = sorted(q.getcolors(maxcolors=256) or [], key=lambda x: x[0], reverse=True)
    total_px = max(1, tw * th)

    best_primary = None
    best_score = -1.0
    secondary_candidates: list[str] = []
    for cnt, (r, g, b) in color_counts:
        _, lv, sv = colorsys.rgb_to_hls(r / 255.0, g / 255.0, b / 255.0)
        frac = cnt / total_px
        hx = f"#{r:02X}{g:02X}{b:02X}"
        # Prefer chromatic colors that aren't almost pure white or black
        if sv >= 0.18 and 0.10 <= lv <= 0.88:
            score = (sv ** 1.35) * (frac ** 0.55)
            if score > best_score:
                best_score = score
                best_primary = hx
            if len(secondary_candidates) < 4:
                secondary_candidates.append(hx)

    if not best_primary:
        # Neutral / monochrome reference -> pick a refined neutral charcoal or slate
        best_primary = "#334155" if tone_mode == "light" else "#E2E8F0"

    # Contrast/variance heuristics to infer layout archetype & whitespace feel
    gray = thumb.convert("L")
    stat = ImageStat.Stat(gray)
    stddev = float(stat.stddev[0]) if stat.stddev else 35.0
    # Top strip vs lower strip brightness delta detects split-header banners
    top_luma = float(ImageStat.Stat(gray.crop((0, 0, tw, max(1, th // 4)))).mean[0]) / 255.0
    body_luma = float(ImageStat.Stat(gray.crop((0, max(1, th // 4), tw, th))).mean[0]) / 255.0
    header_delta = abs(top_luma - body_luma)

    if header_delta >= 0.24:
        archetype = "split_header"
        decorations = ["顶部撞色标题栏", "分区卡片列表", "高对比主强调色"]
        font_scale = 1.06
        whitespace = "balanced"
    elif tone_mode == "dark" or stddev >= 68.0:
        archetype = "bold_poster"
        decorations = ["高对比海报标题", "强强调色标签", "醒目核心金句"]
        font_scale = 1.12
        whitespace = "compact"
    elif stddev <= 36.0:
        archetype = "minimal_card"
        decorations = ["大留白纸感背景", "克制细分割线", "轻量角标"]
        font_scale = 0.98
        whitespace = "generous"
    else:
        archetype = "editorial_framed"
        decorations = ["杂志外框卡片", "左竖线标题强调", "结构化要点块"]
        font_scale = 1.02
        whitespace = "balanced"

    palette = derive_semantic_palette(best_primary, tone_mode)
    style_summary = (
        f"识别参考图画幅 {orig_w}×{orig_h}（{aspect_ratio}），"
        f"{'深色' if tone_mode == 'dark' else '浅色'}基底，主色调 {best_primary}，"
        f"推荐版式骨架「{LAYOUT_ARCHETYPES.get(archetype, archetype)}」。"
    )
    prompt_rules = [
        f"参考样图视觉调性：采用「{'深色沉浸' if tone_mode == 'dark' else '浅色清爽'}」基底与主色 {best_primary} 派生安全色板",
        f"版面结构靠近「{LAYOUT_ARCHETYPES.get(archetype, archetype)}」，留白节奏保持 {whitespace}",
    ]

    return {
        "width": orig_w,
        "height": orig_h,
        "aspect_ratio": aspect_ratio,
        "deck_format": deck_format,
        "tone_mode": tone_mode,
        "primary_color": best_primary,
        "detected_swatches": secondary_candidates or [best_primary],
        "palette": palette,
        "layout_archetype": archetype,
        "layout_label": LAYOUT_ARCHETYPES.get(archetype, archetype),
        "decorations": decorations,
        "whitespace": whitespace,
        "font_scale": font_scale,
        "border_radius": 28 if archetype in ("editorial_framed", "split_header") else (16 if archetype == "minimal_card" else 20),
        "style_summary": style_summary,
        "prompt_rules": prompt_rules,
        "vlm_used": False,
    }


def _try_vlm_enhance(app, model_cfg: dict[str, Any] | None, image_bytes: bytes, base_dna: dict[str, Any]) -> dict[str, Any]:
    """Optionally enrich visual DNA with platform multimodal LLM when configured; falls back silently."""
    if not model_cfg or app is None:
        return base_dna
    try:
        # Shrink to <= 768px JPEG for fast VLM transport
        im = Image.open(io.BytesIO(image_bytes)).convert("RGB")
        im.thumbnail((768, 768))
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=82)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")

        api_key = app.state.secrets.decrypt(model_cfg["api_key_encrypted"])
        base = str(model_cfg["base_url"]).rstrip("/")
        endpoint = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
        prompt = (
            "请分析这张参考设计图的视觉风格，仅返回严格 JSON，包含键："
            "layout_archetype（从 editorial_framed, bold_poster, minimal_card, split_header 四选一）、"
            "decorations（2到4个中文短词数组）、"
            "prompt_rules（2到3条中文排版与文案风格指导规则数组）、"
            "style_summary（一句话中文总结）。"
        )
        model_name = str(model_cfg["model"])
        body: dict[str, Any] = {
            "model": model_name,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                    ],
                }
            ],
            "temperature": 0.2,
            "max_tokens": 500,
        }
        if model_name.lower().startswith("deepseek"):
            body["thinking"] = {"type": "disabled"}
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        transport = getattr(app.state, "workshop_llm_transport", None)
        from ..net_proxy import system_proxy_url
        kwargs: dict[str, Any] = {"timeout": httpx.Timeout(25.0, connect=10.0), "trust_env": False, "http2": False}
        if transport is not None:
            kwargs["transport"] = transport
        else:
            proxy_url = system_proxy_url(endpoint)
            if proxy_url:
                kwargs["proxy"] = proxy_url
        with httpx.Client(**kwargs) as client:
            resp = client.post(endpoint, headers=headers, json=body)
            resp.raise_for_status()
            data = resp.json()
        try:
            from ..credits.ai_gateway import record_chat_response
            record_chat_response(app, model=model_name, body=data,
                                 action_key="non_billable_local_workshop_vision", ref_kind="local_workshop")
        except Exception:
            pass
        raw_text = (((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
        m = re.search(r"\{[\s\S]*\}", raw_text)
        if not m:
            return base_dna
        parsed = json.loads(m.group(0))
        out = dict(base_dna)
        arch = str(parsed.get("layout_archetype") or "").strip()
        if arch in LAYOUT_ARCHETYPES:
            out["layout_archetype"] = arch
            out["layout_label"] = LAYOUT_ARCHETYPES[arch]
        if isinstance(parsed.get("decorations"), list) and parsed["decorations"]:
            out["decorations"] = [str(x).strip()[:40] for x in parsed["decorations"][:5] if str(x).strip()]
        if isinstance(parsed.get("prompt_rules"), list) and parsed["prompt_rules"]:
            out["prompt_rules"] = [str(x).strip()[:200] for x in parsed["prompt_rules"][:5] if str(x).strip()]
        if isinstance(parsed.get("style_summary"), str) and parsed["style_summary"].strip():
            out["style_summary"] = parsed["style_summary"].strip()[:240]
        out["vlm_used"] = True
        return out
    except Exception as exc:
        LOG.info("Optional VLM visual analysis skipped/fallback to Pillow: %s", exc)
        return base_dna


def analyze_and_store_style_reference(
    data_dir: Path,
    image_bytes: bytes,
    filename: str,
    *,
    app=None,
    model_cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Analyze an uploaded reference image, store a sanitized thumbnail/copy, and return Style Overlay DNA."""
    if not image_bytes:
        raise HTTPException(422, "请上传有效的参考图片")
    dna = _extract_pillow_visual_dna(image_bytes)
    dna = _try_vlm_enhance(app, model_cfg, image_bytes, dna)

    ref_id = f"sref-{uid()[:12]}"
    root = style_refs_root(data_dir)
    # Re-encode as clean PNG/JPEG to strip any exotic metadata
    im = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    im.thumbnail((1280, 1280))
    img_path = root / f"{ref_id}.jpg"
    im.save(img_path, format="JPEG", quality=88)

    overlay_delta = {
        "prompt_rules": list(dna.get("prompt_rules") or []),
        "style_overrides": {
            "primary_color": dna["primary_color"],
            "tone_mode": dna["tone_mode"],
            "deck_format": dna["deck_format"],
            "aspect_ratio": dna["aspect_ratio"] if dna["aspect_ratio"] in ("9:16", "16:9") else "9:16",
            "font_scale": dna["font_scale"],
            "layout_archetype": dna["layout_archetype"],
        },
        "knowledge_policy": {},
        "channel_defaults": {"deck_format": dna["deck_format"]},
    }

    profile = {
        "ref_id": ref_id,
        "filename": Path(filename or "reference.jpg").name[:80],
        "preview_url": f"/api/admin/local-workshop/style-reference/{ref_id}",
        **dna,
        "overlay_delta": overlay_delta,
        "created_at": now(),
    }
    (root / f"{ref_id}.json").write_text(json.dumps(profile, ensure_ascii=False, indent=2), encoding="utf-8")
    return profile


def load_style_reference_profile(data_dir: Path, ref_id: str) -> dict[str, Any] | None:
    clean = re.sub(r"[^a-zA-Z0-9_-]", "", str(ref_id or "").strip())
    if not clean:
        return None
    meta = style_refs_root(data_dir) / f"{clean}.json"
    if not meta.is_file():
        return None
    try:
        return json.loads(meta.read_text(encoding="utf-8"))
    except Exception:
        return None


def resolve_style_reference_image(data_dir: Path, ref_id: str) -> Path:
    clean = re.sub(r"[^a-zA-Z0-9_-]", "", str(ref_id or "").strip())
    if not clean or clean != str(ref_id or "").strip():
        raise HTTPException(400, "非法的风格参考图 ID")
    target = (style_refs_root(data_dir) / f"{clean}.jpg").resolve()
    try:
        target.relative_to(style_refs_root(data_dir).resolve())
    except ValueError as exc:
        raise HTTPException(403, "越权访问风格参考图") from exc
    if not target.is_file():
        raise HTTPException(404, "风格参考图不存在")
    return target
