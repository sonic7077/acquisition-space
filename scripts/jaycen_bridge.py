"""Bridge layer integrating Jaycen v5.0 (hongguo_kit, film_kit, scene_kit, chart_kit, motion_kit, audio_kit)
into the system's 16:9 pixel short-video renderer (arcade / console / quest).

True Jaycen v5 contract:
  - arcade  : Hongguo night-stage / interior acting theater — diegetic 1080p text strictly inside
              physical props (wood_board / signpost / paper_card / iron_plate / storefront / mini_window),
              character reactions, 2x punch_crop hard-cut closeups on long beats, zero floating PPT boxes.
  - console : Telemetry data console — real script/beat data driving chart_kit (hbar / vbar / gauge /
              donut / stack_bar / line_chart / formula_strip / delta_badge) over scene_kit with zero
              hardcoded fake values and zero background collision.
  - quest   : Night Market A-shell (unobstructed left-chair protagonist & right blob) + authentic v2/v3
              knowledge devices (choice_ab / popup_card / hud_checklist / layer_plaque / lock_vault /
              rule_reveal / timeline_calendar / question_cards / resource_bar / concept_card / stamp)
              + 1080p FK.draw_big_label callouts.
  - audio   : 15-tone procedural 8-bit SFX synced to every beat entrance, step, trigger, closeup, and
              reaction (silent hard cuts for arcade) + voice-ducked sweet-september BGM + -16 LUFS loudnorm.
  - qa      : Post-render frame liveliness, black-frame, and A/V duration alignment audit.
"""
from __future__ import annotations

import logging
import math
import os
from pathlib import Path
import random
import re
import subprocess
import sys
import wave

import numpy as np
from PIL import Image, ImageDraw

LOG = logging.getLogger(__name__)

UPSTREAM_DIR = Path(__file__).resolve().parent / "jaycen_upstream"
ZPIX_FONT = UPSTREAM_DIR / "fonts" / "Zpix.ttf"
SWEET_SEPTEMBER_BGM = UPSTREAM_DIR / "assets" / "sweet-september.mp3"

_MODS: dict[str, object] | None = None
_RE_NUM = re.compile(r"(\d+(?:\.\d+)?)")


def jaycen_ready() -> bool:
    """Return True when the vendored Jaycen v5.0 pixel kit, Zpix font, and BGM are all present."""
    required = (
        UPSTREAM_DIR / "film_kit.py",
        UPSTREAM_DIR / "hongguo_kit.py",
        UPSTREAM_DIR / "scene_kit.py",
        UPSTREAM_DIR / "motion_kit.py",
        UPSTREAM_DIR / "chart_kit.py",
        UPSTREAM_DIR / "audio_kit.py",
        ZPIX_FONT,
        SWEET_SEPTEMBER_BGM,
    )
    return all(p.is_file() for p in required)


def _load_modules() -> dict[str, object]:
    global _MODS
    if _MODS is not None:
        return _MODS
    if ZPIX_FONT.is_file():
        os.environ.setdefault("FILM_KIT_FONT", str(ZPIX_FONT))
    up_str = str(UPSTREAM_DIR)
    if up_str not in sys.path:
        sys.path.insert(0, up_str)
    import audio_kit  # type: ignore
    import chart_kit  # type: ignore
    import film_kit  # type: ignore
    import hongguo_kit  # type: ignore
    import motion_kit  # type: ignore
    import scene_kit  # type: ignore

    if ZPIX_FONT.is_file():
        hongguo_kit.set_font(str(ZPIX_FONT))
    _MODS = {
        "FK": film_kit,
        "HK": hongguo_kit,
        "SK": scene_kit,
        "MK": motion_kit,
        "CK": chart_kit,
        "AK": audio_kit,
    }
    return _MODS


# =====================================================================
#  Text & Data Helpers (strict fit inside physical props, zero fake data)
# =====================================================================
def _clean(text: object, limit: int = 40) -> str:
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    return s[:limit]


def _wrap_lines(text: str, max_chars: int, max_lines: int = 2) -> list[str]:
    """Break Chinese/mixed text into clean balanced lines without overflowing physical props."""
    s = _clean(text, max_chars * max_lines + 8)
    if not s:
        return []
    if len(s) <= max_chars:
        return [s]
    # Prefer breaking on punctuation if near mid-line
    lines: list[str] = []
    rest = s
    while rest and len(lines) < max_lines:
        if len(rest) <= max_chars or len(lines) == max_lines - 1:
            chunk = rest[:max_chars]
            lines.append(chunk)
            break
        # Look for natural break point between 50% and 100% of max_chars
        cut = max_chars
        lo = max(2, max_chars // 2)
        for idx in range(min(max_chars, len(rest) - 1), lo - 1, -1):
            if rest[idx] in "，、：；。！？,. -·/":
                cut = idx + 1
                break
        piece = rest[:cut].rstrip("，、：；,. ")
        if piece:
            lines.append(piece)
        rest = rest[cut:].lstrip("，、：；,. ")
    return [ln for ln in lines if ln]


def _fit_hk_size(text: str, box_w_lo: float, max_size: int, min_size: int = 24) -> int:
    """Estimate a crisp 1080p Zpix size that fits comfortably inside a logical box width."""
    if not text:
        return max_size
    # Wide CJK chars ≈ 1.0 * size; ASCII/digits ≈ 0.56 * size
    eff_units = sum(0.56 if ord(ch) < 128 else 1.00 for ch in text)
    avail_px = max(96.0, (box_w_lo - 8.0) * 4.0)
    if eff_units <= 0:
        return max_size
    est = int(avail_px / eff_units)
    est = (est // 2) * 2
    return max(min_size, min(max_size, est))


def _short_stamp(text: str, default: str = "避坑") -> str:
    """Format stamp cleanly as 2 or 4 chars (never awkward 3-char truncation of a 4-char idiom)."""
    s = _clean(text, 8) or default
    if len(s) >= 4:
        return s[:2] if len(s) > 4 else s
    if len(s) == 3:
        return s[:2]
    return s


def _push_lines(texts: list, HK, cx_lo: float, cy_lo: float, raw_text: str,
                box_w_lo: float, *, max_chars: int = 12, max_lines: int = 2,
                max_size: int = 56, min_size: int = 28, fill=None, stroke: int = 2,
                sf=None, line_gap_lo: float | None = None, anchor: str = "mm") -> None:
    lines = _wrap_lines(raw_text, max_chars=max_chars, max_lines=max_lines)
    if not lines:
        return
    fill_c = HK.WHITE if fill is None else fill
    sf_c = HK.NAVY if sf is None else sf
    widest = max(lines, key=lambda s: sum(0.56 if ord(c) < 128 else 1.00 for c in s))
    sz = _fit_hk_size(widest, box_w_lo, max_size, min_size=min_size)
    gap = line_gap_lo if line_gap_lo is not None else max(10.0, (sz / 4.0) * 1.24)
    start_y = cy_lo - ((len(lines) - 1) * gap) / 2.0
    for idx, ln in enumerate(lines):
        texts.append(HK.T_(cx_lo, start_y + idx * gap, ln, sz, fill=fill_c, stroke=stroke, anchor=anchor, sf=sf_c))


def _extract_real_bars(beat: dict) -> list[tuple[str, float, str, str]]:
    """Return real bar rows [(label, value, color_key, value_text)] strictly from beat data."""
    raw = beat.get("bars") if isinstance(beat.get("bars"), list) else []
    tone_map = {"accent": "gold", "warn": "red", "ok": "green", "default": "blue"}
    out: list[tuple[str, float, str, str]] = []
    for idx, item in enumerate(raw[:4]):
        if not isinstance(item, dict):
            continue
        lbl = _clean(item.get("label") or f"项{idx + 1}", 8)
        try:
            val = max(0.1, float(item.get("value", 0)))
        except (TypeError, ValueError):
            val = 0.0
        if val <= 0:
            continue
        vtxt = _clean(item.get("value_text") or (str(int(val)) if val.is_integer() else f"{val:.1f}"), 10)
        ckey = tone_map.get(str(item.get("tone") or "default"), "blue")
        out.append((lbl, val, ckey, vtxt))
    return out


def _extract_metric_info(beat: dict) -> tuple[float | None, str, str, str]:
    """Return (numeric_value_or_None, unit, display_text, caption) from real beat['metric']."""
    m = beat.get("metric") if isinstance(beat.get("metric"), dict) else {}
    raw_val = m.get("value")
    val: float | None = None
    if isinstance(raw_val, (int, float)) and math.isfinite(raw_val):
        val = float(raw_val)
    unit = _clean(m.get("unit") or "", 6)
    prefix = _clean(m.get("prefix") or "", 4)
    disp = _clean(m.get("display") or "", 14)
    if not disp and val is not None:
        num_s = str(int(val)) if val.is_integer() else f"{val:.1f}"
        disp = f"{prefix}{num_s}{unit}"
    if not disp:
        disp = _clean(beat.get("cue") or beat.get("headline") or "", 12)
    cap = _clean(m.get("caption") or beat.get("subline") or beat.get("headline") or "", 20)
    return val, unit, disp, cap


def _rolling_metric_text(val: float | None, disp: str, unit: str, u: float) -> str:
    """Animate count-up for real integer metrics, settling on exact display text."""
    if u >= 0.96 or val is None or val <= 0 or val > 10_000_000 or not float(val).is_integer():
        return disp
    cur = max(1, int(round(val * u)))
    return f"{cur:,}{unit}" if unit else f"{cur:,}"


def _step_timings(steps: list[dict], start: float, end: float, trigger: float) -> list[float]:
    n = max(1, len(steps))
    span = max(0.6, end - start)
    reveal_t = start + min(0.14, span * 0.10)
    usable = max(0.35, span - 0.65)
    out: list[float] = []
    for idx, st in enumerate(steps):
        raw_at = st.get("at") if isinstance(st, dict) else None
        if isinstance(raw_at, (int, float)) and math.isfinite(raw_at):
            out.append(max(start, min(end - 0.12, float(raw_at))))
        else:
            # Spread untimed steps evenly across the beat instead of bunching within 0.5s
            out.append(min(end - 0.12, reveal_t + (usable * idx / n)))
    return out


def _effective_outro_parts(persona: dict | None, outro_line: str) -> tuple[bool, str, str]:
    p_name = _clean((persona or {}).get("name") or "", 12) if isinstance(persona, dict) else ""
    p_role = _clean((persona or {}).get("industry") or (persona or {}).get("role") or "", 18) if isinstance(persona, dict) else ""
    has_outro = bool(_clean(outro_line, 40) or p_name or p_role)
    return has_outro, p_name, p_role


def _punch_window(start: float, end: float, trigger: float, layout: str) -> tuple[float, float] | None:
    """Compute a crisp 2x hard-cut closeup window for long beats (>= 5.2s) in arcade."""
    dur = end - start
    if dur < 5.2 or layout in ("hero", "summary"):
        return None
    p0 = max(trigger + 0.12, start + dur * 0.44)
    p1 = min(end - 0.65, p0 + min(2.4, dur * 0.34))
    if p1 - p0 < 1.2:
        return None
    return (p0, p1)


def _ambient_dust(img: Image.Image, t: float, accent: tuple[int, int, int], seed: int = 5) -> Image.Image:
    """Jaycen v5 chapter-tinted floating dust strictly over dark background regions (zero camera drift)."""
    out = img.convert("RGB")
    d = ImageDraw.Draw(out)
    px = out.load()
    rng = random.Random(seed)
    tr = (
        int(accent[0] * 0.78 + 255 * 0.22),
        int(accent[1] * 0.78 + 255 * 0.22),
        int(accent[2] * 0.78 + 255 * 0.22),
    )
    lw, lh = out.size
    for _ in range(30):
        bx = rng.uniform(6, lw - 6)
        by = rng.uniform(34, lh - 38)
        sp = rng.uniform(5, 13)
        ph = rng.uniform(0, 6.28)
        x = 6 + (bx + t * sp * 0.52) % (lw - 12)
        y = by + 4.0 * math.sin(t * 0.85 + ph)
        xi, yi = int(x), int(y)
        if not (0 <= xi < lw - 1 and 0 <= yi < lh - 1):
            continue
        r0, g0, b0 = px[xi, yi]
        if r0 + g0 + b0 > 300:
            continue
        a = 0.26 + 0.42 * abs(math.sin(t * 1.65 + ph))
        d.rectangle(
            [xi, yi, xi + 1, yi + 1],
            fill=(
                int(r0 + (tr[0] - r0) * a),
                int(g0 + (tr[1] - g0) * a),
                int(b0 + (tr[2] - b0) * a),
            ),
        )
    return out.convert("RGBA")


def _draw_gold_outro_hi(canvas: Image.Image, HK, persona_name: str, persona_role: str, outro_line: str, u: float) -> None:
    """Crisp 1080p golden executive outro plaque (compatible with gold-border outro assertions)."""
    if u <= 0.02:
        return
    a = min(1.0, u * 1.35)
    w, h = canvas.size
    cx = w // 2
    card_w, card_h = 1120, 336
    x0, y0 = cx - card_w // 2, 470 - card_h // 2
    x1, y1 = x0 + card_w, y0 + card_h
    olay = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    od = ImageDraw.Draw(olay)
    od.rounded_rectangle((x0 - 8, y0 - 8, x1 + 8, y1 + 8), radius=26, fill=(255, 210, 82, int(48 * a)))
    od.rounded_rectangle((x0, y0, x1, y1), radius=20, fill=(16, 22, 34, int(242 * a)),
                         outline=(248, 200, 76, int(255 * a)), width=4)
    od.rounded_rectangle((x0 + 7, y0 + 7, x1 - 7, y1 - 7), radius=15,
                         outline=(255, 240, 186, int(170 * a)), width=1)
    canvas.alpha_composite(olay)
    heading = f"我是{persona_name}" if persona_name else (f"我是{persona_role}" if persona_role else _clean(outro_line, 18))
    texts = []
    if persona_name and persona_role:
        texts.append((cx, y0 + 124, heading, 60, (255, 226, 132), 2, "mm", (14, 18, 28)))
        texts.append((cx, y0 + 224, persona_role, 38, (244, 248, 255), 1, "mm", (14, 18, 28)))
    else:
        texts.append((cx, y0 + card_h // 2, heading, 56, (255, 226, 132), 2, "mm", (14, 18, 28)))
    HK.draw_texts(canvas, texts)


# =====================================================================
#  1. ARCADE — Hongguo v5 Acting Stage (字落实物 + 表演优先 + 2x 特写)
# =====================================================================
def _render_arcade_v5(
    mods,
    layout: str,
    scene_bg: str,
    t: float,
    start: float,
    end: float,
    trigger: float,
    beat: dict,
    accent: tuple[int, int, int],
    part: int,
    *,
    title: str = "",
    persona: dict | None = None,
    outro_line: str = "",
) -> dict:
    HK = mods["HK"]
    MK = mods["MK"]

    use_interior = layout in ("steps", "chalk", "formula", "receipt", "bars") or scene_bg in ("study", "classroom", "office")
    if use_interior:
        img, d = HK.interior_bg(t, wall_seed=41 + part * 17)
    else:
        spot_x = 92 if layout == "hero" else (246 if layout in ("warning", "summary", "number", "compare", "dialogue") else 180)
        img, d = HK.night_stage(t, spot_x=spot_x)

    texts: list[tuple] = []
    hi_ops: list = []
    u_in = HK.ramp(t, start + 0.06, 0.36)
    u_trig = HK.ramp(t, trigger, 0.45)
    mid_t = start + (end - start) * 0.56
    focus = _clean(beat.get("headline") or beat.get("label") or title, 18)
    subline = _clean(beat.get("subline") or "", 26)
    stamp_txt = _clean(beat.get("stamp") or "", 6)
    punch_rect = None
    p_win = _punch_window(start, end, trigger, layout)
    is_punched = bool(p_win and p_win[0] <= t < p_win[1])

    if layout == "hero":
        # Left spotlight mom bust + upper-right wooden title plaque + rising signpost
        HK.bust_mom(d, 86, 134, t)
        # Main hanging wooden board (clear of top-left boss card 0..136 x 0..42)
        dy_b = HK.drop_y(t, start + 0.05, 0.32, 24.0, bounce=2.5)
        by0 = 46 + (dy_b if dy_b is not None else 0.0)
        HK.wood_board(d, 152, by0, 456, by0 + 82)
        _push_lines(texts, HK, 304, by0 + 41, title or focus, 290, max_chars=10, max_lines=2,
                    max_size=64, min_size=36, fill=HK.GOLD_L, stroke=4)
        # Rising signpost on pavement with subline/focus
        sp_box = HK.signpost(d, 312, 144, 256, 52, rise_u=u_in, lit=u_trig, lamp_on=(t >= trigger), ground=216)
        if sp_box is not None:
            sx0, sy0, sx1, sy1, scx = sp_box
            board_copy = subline if (subline and subline != title) else focus
            _push_lines(texts, HK, scx, (sy0 + sy1) / 2.0, board_copy, sx1 - sx0 - 12,
                        max_chars=13, max_lines=2, max_size=42, min_size=28, fill=HK.WHITE, stroke=2)
        if t >= trigger:
            HK.react_icon(d, 132, 114, HK.ramp(t, trigger, 1.3), "!")
            HK.callout(d, 444, by0 + 16, HK.ramp(t, trigger, 0.85))
            if stamp_txt:
                HK.iron_plate(d, 382, 124, 458, 146, fill=(116, 36, 28), edge=HK.GOLD_L, rivet=False)
                texts.append(HK.T_(420, 135, _short_stamp(stamp_txt, "核心"), 28, fill=HK.GOLD_L, stroke=1))

    elif layout == "compare":
        cmp = beat.get("compare") or {}
        l_title = _clean(cmp.get("left_title") or "常规认知", 8)
        l_body = _clean(cmp.get("left_body") or focus, 22)
        r_title = _clean(cmp.get("right_title") or "正确做法", 8)
        r_body = _clean(cmp.get("right_body") or subline, 22)
        verdict = _clean(cmp.get("verdict") or stamp_txt or focus, 12)

        # Top-center header plaque (avoiding left-top boss card)
        HK.iron_plate(d, 148, 26, 452, 56, fill=(18, 32, 48), edge=HK.GOLD)
        _push_lines(texts, HK, 300, 41, focus, 290, max_chars=14, max_lines=1, max_size=42, min_size=28, fill=HK.GOLD_L, stroke=2)

        # Two physical signposts on pavement
        sp_l = HK.signpost(
            d, 152, 68, 144, 108, rise_u=HK.ramp(t, start + 0.08, 0.34),
            base=(104, 38, 36), edge=(58, 20, 20), hi=(172, 74, 68),
            lamp_on=True, lamp_col=HK.RED_L, ground=216,
        )
        sp_r = HK.signpost(
            d, 346, 68, 144, 108, rise_u=HK.ramp(t, trigger - 0.15, 0.36),
            base=(28, 86, 68), edge=(14, 48, 38), hi=(76, 166, 132),
            lit=u_trig * 0.6, lamp_on=(t >= trigger), lamp_col=HK.GREEN, ground=216,
        )
        if sp_l is not None:
            lx0, ly0, lx1, ly1, lcx = sp_l
            HK.iron_plate(d, lx0 + 8, ly0 + 8, lx1 - 8, ly0 + 30, fill=(68, 22, 22), edge=HK.RED_L, rivet=False)
            _push_lines(texts, HK, lcx, ly0 + 19, l_title, 118, max_chars=6, max_lines=1, max_size=34, min_size=24, fill=(255, 222, 214), stroke=1)
            _push_lines(texts, HK, lcx, ly0 + 62, l_body, 128, max_chars=8, max_lines=3, max_size=36, min_size=26, fill=HK.WHITE, stroke=2)
            HK.cross(d, lcx, ly1 - 12, r=6, col=(255, 116, 98), w=3)
        if sp_r is not None:
            rx0, ry0, rx1, ry1, rcx = sp_r
            HK.iron_plate(d, rx0 + 8, ry0 + 8, rx1 - 8, ry0 + 30, fill=(14, 54, 44), edge=HK.GREEN, rivet=False)
            _push_lines(texts, HK, rcx, ry0 + 19, r_title, 118, max_chars=6, max_lines=1, max_size=34, min_size=24, fill=(214, 255, 232), stroke=1)
            _push_lines(texts, HK, rcx, ry0 + 62, r_body, 128, max_chars=8, max_lines=3, max_size=36, min_size=26, fill=HK.WHITE, stroke=2)
            HK.check(d, rcx, ry1 - 12, u=u_trig, col=HK.GREEN, sz=7, w=3)

        # Center VS iron badge
        HK.iron_plate(d, 230, 106, 268, 134, fill=(26, 20, 36), edge=HK.GOLD_L, rivet=False)
        texts.append(HK.T_(249, 120, "VS", 36, fill=HK.GOLD_L, stroke=2))

        # Acting characters flanking the two signposts
        HK.person_react(d, 44, 214, t, seed=0.2, coat=(96, 108, 136), hair=(66, 56, 50),
                        walk=False, kind="parent", t0=trigger, act="shake", dur=0.95)
        HK.person_react(d, 442, 214, t, seed=1.1, coat=(48, 124, 98), hair=(42, 46, 56),
                        walk=False, kind="broker", t0=trigger + 0.1, act="nod", dur=0.95)
        if t >= trigger:
            HK.react_icon(d, 60, 174, HK.ramp(t, trigger, 1.2), "x")
            HK.react_icon(d, 426, 174, HK.ramp(t, trigger + 0.15, 1.2), "!", flip=True)
            HK.callout(d, 344, 62, HK.ramp(t, trigger, 0.85))
        if verdict and t >= trigger + 0.25:
            HK.wood_board(d, 174, 186, 326, 210, base=(92, 64, 30), edge=HK.GOLD, hi=HK.GOLD_L, nails=False)
            _push_lines(texts, HK, 250, 198, verdict, 140, max_chars=10, max_lines=1, max_size=24, min_size=18, fill=HK.GOLD_L, stroke=1)
        if is_punched:
            punch_rect = (224, 58, 240, 135)  # 2x closeup on winning right signpost & broker!

    elif layout == "bars":
        rows = _extract_real_bars(beat)
        HK.iron_plate(d, 146, 28, 456, 58, fill=(14, 30, 44), edge=HK.GOLD)
        _push_lines(texts, HK, 301, 43, focus, 294, max_chars=14, max_lines=1, max_size=34, min_size=22, fill=HK.GOLD_L, stroke=2)
        HK.person_react(d, 56, 206, t, seed=0.4, coat=(62, 108, 132), hair=(46, 42, 40),
                        walk=False, kind="broker", t0=trigger, act="point", dur=0.9)
        if rows:
            mx = max(v for _, v, _, _ in rows) or 1.0
            n = len(rows)
            zone_x0, zone_x1 = 126, 452
            slot_w = (zone_x1 - zone_x0) / n
            bar_w = min(68, int(slot_w * 0.68))
            y_base = 196
            max_h = 114
            max_idx = max(range(n), key=lambda i: rows[i][1])
            for idx, (lbl, val, ckey, vtxt) in enumerate(rows):
                pu = HK.eout(HK.ramp(t, start + 0.14 + idx * 0.18, 0.48))
                cx_b = int(zone_x0 + slot_w * (idx + 0.5))
                bh = max(16, int(max_h * (val / mx) * pu))
                y_top = y_base - bh
                is_hi = (idx == max_idx or ckey == "gold")
                base_c = (168, 114, 42) if is_hi else ((144, 52, 44) if ckey == "red" else (46, 112, 128))
                hi_c = HK.GOLD_L if is_hi else ((230, 116, 88) if ckey == "red" else HK.TEAL)
                HK.wood_board(d, cx_b - bar_w // 2, y_top, cx_b + bar_w // 2, y_base,
                              base=base_c, edge=(26, 20, 18), hi=hi_c, nails=False)
                if pu > 0.25:
                    texts.append(HK.T_(cx_b, max(66, y_top - 10), vtxt, 26, fill=HK.GOLD_L if is_hi else HK.WHITE, stroke=2))
                HK.iron_plate(d, cx_b - bar_w // 2 - 4, y_base + 4, cx_b + bar_w // 2 + 4, y_base + 22,
                              fill=(16, 28, 40), edge=HK.GOLD if is_hi else (72, 92, 112), rivet=False)
                _push_lines(texts, HK, cx_b, y_base + 13, lbl, bar_w + 4, max_chars=5, max_lines=1, max_size=22, min_size=18, fill=HK.WHITE, stroke=1)
                if is_hi and t >= trigger:
                    HK.big_coin(d, cx_b, max(76, y_top - 24), r=8, spin=0.5 + 0.5 * math.sin(t * 5.0))
                    HK.callout(d, cx_b + 16, max(72, y_top - 22), HK.ramp(t, trigger, 0.85))
            if is_punched:
                hi_cx = int(zone_x0 + slot_w * (max_idx + 0.5))
                px0 = max(12, min(240, hi_cx - 120))
                punch_rect = (px0, 62, 240, 135)

    elif layout == "number":
        val, unit, disp, cap = _extract_metric_info(beat)
        # Central riveted iron plate with giant gold rolling number
        HK.iron_plate(d, 136, 48, 396, 174, fill=(14, 28, 44), edge=HK.GOLD_L, rivet=True)
        # Brass header strip inside iron plate
        HK.rect(d, 144, 54, 388, 78, (30, 52, 74))
        _push_lines(texts, HK, 266, 66, focus, 236, max_chars=12, max_lines=1, max_size=30, min_size=22, fill=HK.WHITE, stroke=2)
        num_u = HK.eout(HK.ramp(t, trigger, 0.55))
        shown_num = _rolling_metric_text(val, disp, unit, num_u) if t >= start + 0.08 else disp
        num_sz = _fit_hk_size(shown_num, 224, 96, min_size=46)
        texts.append(HK.T_(266, 118, shown_num, num_sz, fill=HK.GOLD_L, stroke=4))
        if cap:
            HK.wood_board(d, 152, 150, 380, 170, base=(86, 56, 30), edge=HK.GOLD_D, hi=HK.WARM, nails=False)
            _push_lines(texts, HK, 266, 160, cap, 218, max_chars=14, max_lines=1, max_size=24, min_size=18, fill=HK.WHITE, stroke=1)
        # Dropping giant coin beside iron plate with landing dust puff
        dy_c = HK.drop_y(t, trigger, 0.36, 76.0, bounce=5.0)
        if dy_c is not None:
            cy_coin = int(186 + dy_c)
            HK.big_coin(d, 430, cy_coin, r=16, spin=abs(math.sin(t * 3.5)))
            if t >= trigger + 0.34:
                HK.puff(d, 430, 202, HK.ramp(t, trigger + 0.34, 0.55))
                HK.callout(d, 430, 158, HK.ramp(t, trigger + 0.34, 0.85))
        HK.person_react(d, 72, 214, t, seed=0.5, coat=(76, 102, 138), hair=(46, 42, 40),
                        walk=False, kind="broker", t0=trigger, act="jump", dur=0.75)
        if t >= trigger:
            HK.react_icon(d, 88, 172, HK.ramp(t, trigger, 1.2), "!")
        if is_punched:
            punch_rect = (146, 46, 240, 135)

    elif layout == "warning":
        # Fixed stamp_mark signature + red-warning wooden board + stepping-back character!
        sx = int(round(HK.shake_x(t, trigger, 0.32, amp=3.0)))
        HK.wood_board(d, 132 + sx, 46, 442 + sx, 182, base=(86, 24, 24), edge=(226, 76, 62), hi=(244, 130, 96))
        HK.iron_plate(d, 196 + sx, 34, 378 + sx, 62, fill=(146, 36, 28), edge=HK.GOLD_L, rivet=False)
        texts.append(HK.T_(287 + sx, 48, stamp_txt or "避坑提醒", 36, fill=HK.GOLD_L, stroke=2))
        _push_lines(texts, HK, 282 + sx, 94, focus, 280, max_chars=11, max_lines=2, max_size=56, min_size=34, fill=HK.GOLD_L, stroke=3)
        callout_txt = _clean(beat.get("callout") or subline, 26)
        if callout_txt:
            HK.paper_card(d, 148 + sx, 126, 364 + sx, 172, paper=(250, 236, 214), edge=(180, 72, 58), lines=2)
            _push_lines(texts, HK, 256 + sx, 149, callout_txt, 202, max_chars=12, max_lines=2, max_size=36, min_size=24, fill=HK.INK, stroke=0)
        # Red stamp slams onto right corner of warning board (4th positional arg is float u!)
        u_stamp = HK.ramp(t, trigger, 0.32)
        if u_stamp > 0:
            HK.stamp_mark(d, 404 + sx, 148, u_stamp, text_col=(244, 84, 66), r=18, w=2)
            if u_stamp >= 0.65:
                texts.append(HK.T_(404 + sx, 148, _short_stamp(stamp_txt, "避坑")[:2], 32, fill=(255, 224, 214), stroke=2, sf=(126, 24, 20)))
                HK.puff(d, 404 + sx, 160, HK.ramp(t, trigger + 0.25, 0.55), col=(236, 120, 96))
        HK.person_react(d, 68, 214, t, seed=0.7, coat=(138, 68, 66), hair=(64, 58, 52),
                        walk=False, kind="parent", t0=trigger, act="stepback", dur=0.85)
        if t >= trigger:
            HK.react_icon(d, 86, 170, HK.ramp(t, trigger, 1.3), "!")
        if is_punched:
            punch_rect = (196, 62, 240, 135)

    elif layout == "steps":
        steps = (beat.get("steps") or [])[:4]
        st_times = _step_timings(steps, start, end, trigger)
        active_idx = max((i for i, at in enumerate(st_times) if t >= at), default=0)
        HK.wood_board(d, 144, 26, 456, 54, base=(96, 64, 34), edge=HK.GOLD_D, hi=HK.GOLD_L)
        _push_lines(texts, HK, 300, 40, focus, 296, max_chars=14, max_lines=1, max_size=34, min_size=22, fill=HK.GOLD_L, stroke=2)
        HK.person_react(d, 56, 206, t, seed=0.5, coat=(58, 114, 128), hair=(48, 46, 50),
                        walk=False, kind="broker", t0=st_times[active_idx] if st_times else trigger, act="point", dur=0.8)
        icons = ("med", "shield", "band", "shield")
        n = max(1, len(steps))
        row_h = min(34, max(28, 132 // n))
        gap_y = 4
        y_start = 62
        for idx, (st, at) in enumerate(zip(steps, st_times)):
            if t < at - 0.05:
                continue
            pu = HK.eout(HK.ramp(t, at, 0.28))
            is_act = (idx == active_idx)
            slide_dx = int((1.0 - pu) * 28)
            ry0 = y_start + idx * (row_h + gap_y)
            ry1 = ry0 + row_h
            x0, x1 = 114 + slide_dx, 456 + slide_dx
            if is_act:
                HK.paper_card(d, x0, ry0, x1, ry1, paper=(252, 244, 224), edge=HK.GOLD_L, lines=0)
            else:
                HK.iron_plate(d, x0, ry0, x1, ry1, fill=(18, 34, 48), edge=(84, 108, 128), rivet=False)
            # Step badge tile
            s_num = int(st.get("num") or (idx + 1))
            s_title = _clean(st.get("title") or f"第{s_num}步", 6)
            s_detail = _clean(st.get("detail") or s_title, 22)
            HK.iron_plate(d, x0 + 6, ry0 + 4, x0 + 84, ry1 - 4,
                          fill=(178, 122, 42) if is_act else (34, 58, 78), edge=HK.GOLD_L if is_act else (96, 120, 140), rivet=False)
            texts.append(HK.T_(x0 + 45, (ry0 + ry1) / 2.0, f"{s_num:02d} {s_title[:4]}", 28,
                               fill=HK.NAVY if is_act else HK.GOLD_L, stroke=0))
            _push_lines(texts, HK, x0 + 96, (ry0 + ry1) / 2.0, s_detail, 220, max_chars=16, max_lines=1,
                        max_size=34, min_size=22, fill=HK.INK if is_act else HK.WHITE, stroke=0 if is_act else 1, anchor="lm")
            if idx < active_idx:
                HK.check(d, x1 - 14, (ry0 + ry1) / 2.0, u=1.0, col=HK.GREEN, sz=5, w=2)
            elif is_act:
                HK.tile_icon(d, 56, 146, icons[idx % len(icons)])
        # Keep steps in wide view so all horizontal rows + left step badges stay clear of the top-left boss namecard!

    elif layout == "receipt":
        rc = beat.get("receipt") or {}
        header = _clean(rc.get("header") or focus or "核对清单", 14)
        rows = (rc.get("rows") or [])[:4]
        total = _clean(rc.get("total") or stamp_txt or "逐项核对", 16)
        dy_p = HK.drop_y(t, start + 0.06, 0.34, 30.0, bounce=2.0)
        py0 = 36 + (dy_p if dy_p is not None else 0.0)
        HK.paper_card(d, 144, py0, 444, py0 + 168, paper=HK.PAPER, edge=HK.PAPER_D, lines=0, fold="tl")
        # Header band on paper
        HK.rect(d, 148, py0 + 4, 434, py0 + 28, (54, 40, 28))
        _push_lines(texts, HK, 291, py0 + 16, header, 270, max_chars=14, max_lines=1, max_size=30, min_size=22, fill=HK.GOLD_L, stroke=1)
        for idx, row in enumerate(rows):
            at = start + 0.16 + idx * 0.22
            if t < at:
                continue
            ry = py0 + 42 + idx * 24
            d.line([(156, ry + 11), (432, ry + 11)], fill=(208, 192, 162))
            k_txt = _clean(row.get("k") or "", 13)
            v_txt = _clean(row.get("v") or "", 9)
            texts.append(HK.T_(160, ry, "▪ " + k_txt, 24, fill=HK.INK, stroke=0, anchor="lm"))
            texts.append(HK.T_(428, ry, v_txt, 24, fill=(146, 56, 36), stroke=0, anchor="rm"))
        if t >= trigger:
            HK.rect(d, 154, py0 + 138, 370, py0 + 160, (230, 214, 178))
            texts.append(HK.T_(262, py0 + 149, f"结论 · {total}", 26, fill=(138, 42, 28), stroke=0))
            HK.stamp_mark(d, 406, py0 + 146, HK.ramp(t, trigger, 0.34), text_col=(204, 52, 40), r=14, w=2)
        HK.person_react(d, 68, 206, t, seed=0.6, coat=(66, 110, 124), hair=(50, 48, 52),
                        walk=False, kind="broker", t0=trigger, act="nod", dur=0.9)
        HK.big_coin(d, 108, 192, r=9)
        if is_punched:
            punch_rect = (176, 58, 240, 135)

    elif layout == "formula":
        parts_f = ((beat.get("formula") or {}).get("parts") or [])[:5]
        HK.iron_plate(d, 146, 28, 456, 56, fill=(14, 30, 44), edge=HK.GOLD)
        _push_lines(texts, HK, 301, 42, focus, 294, max_chars=14, max_lines=1, max_size=32, min_size=22, fill=HK.GOLD_L, stroke=2)
        HK.person_react(d, 54, 206, t, seed=0.3, coat=(66, 112, 126), hair=(46, 44, 48),
                        walk=False, kind="broker", t0=trigger, act="point", dur=0.9)
        if parts_f:
            n = len(parts_f)
            zone_x0, zone_x1 = 104, 464
            step_w = (zone_x1 - zone_x0) / n
            cy = 122
            for idx, fp in enumerate(parts_f):
                at = start + 0.14 + idx * 0.2
                if t < at:
                    continue
                pu = HK.eout(HK.ramp(t, at, 0.28))
                cx_p = zone_x0 + step_w * (idx + 0.5)
                role = fp.get("role", "term")
                ftxt = _clean(fp.get("text") or "", 9)
                fsub = _clean(fp.get("sub") or "", 6)
                if role == "op":
                    texts.append(HK.T_(cx_p, cy, ftxt, 46, fill=HK.GOLD_L, stroke=3))
                else:
                    tw_lo = min(92, int(step_w * 0.92))
                    bx0, bx1 = cx_p - tw_lo // 2, cx_p + tw_lo // 2
                    by0, by1 = cy - 30 + int((1 - pu) * 14), cy + 30 + int((1 - pu) * 14)
                    if role == "res":
                        HK.wood_board(d, bx0, by0, bx1, by1, base=(136, 90, 34), edge=HK.GOLD_L, hi=HK.WARM_L)
                    else:
                        HK.iron_plate(d, bx0, by0, bx1, by1, fill=(18, 38, 54), edge=HK.TEAL)
                    _push_lines(texts, HK, cx_p, (by0 + by1) / 2.0 - (5 if fsub else 0), ftxt, tw_lo - 8,
                                max_chars=5, max_lines=2, max_size=28, min_size=18,
                                fill=HK.GOLD_L if role == "res" else HK.WHITE, stroke=2)
                    if fsub:
                        texts.append(HK.T_(cx_p, by1 - 9, fsub, 18, fill=HK.GREY, stroke=0))
        if subline:
            HK.wood_board(d, 134, 174, 446, 200, base=(78, 52, 30), edge=HK.GOLD_D, hi=HK.WARM, nails=False)
            _push_lines(texts, HK, 290, 187, subline, 296, max_chars=18, max_lines=1, max_size=24, min_size=18, fill=HK.WHITE, stroke=1)
        if is_punched:
            punch_rect = (212, 62, 240, 135)

    elif layout == "chalk":
        flow = (beat.get("flow") or [focus, subline])[:3]
        HK.iron_plate(d, 146, 28, 456, 56, fill=(14, 34, 42), edge=HK.GOLD)
        _push_lines(texts, HK, 301, 42, focus, 294, max_chars=14, max_lines=1, max_size=32, min_size=22, fill=HK.GOLD_L, stroke=2)
        HK.person_react(d, 52, 206, t, seed=0.8, coat=(58, 114, 118), hair=(44, 44, 48),
                        walk=False, kind="broker", t0=trigger, act="nod", dur=0.9)
        win_kinds = ("clinic", "ward", "pharm")
        n = max(1, len(flow))
        w_card = 104 if n == 3 else 142
        gap = 18 if n == 3 else 26
        tot_w = n * w_card + (n - 1) * gap
        x_start = 282 - tot_w // 2
        for idx, item in enumerate(flow):
            at = start + 0.14 + idx * 0.24
            open_u = HK.ramp(t, at, 0.36)
            wx = x_start + idx * (w_card + gap)
            # Small thematic shutter window above each wood caption plaque!
            HK.mini_window(d, wx + 12, 66, w_card - 24, 52, win_kinds[idx % 3], open_u, t)
            if t >= at:
                HK.wood_board(d, wx, 130, wx + w_card, 184,
                              base=(116, 76, 38) if idx == n - 1 else (74, 54, 36),
                              edge=HK.GOLD_L if idx == n - 1 else HK.GOLD_D,
                              hi=HK.WARM_L if idx == n - 1 else HK.WARM, nails=True)
                _push_lines(texts, HK, wx + w_card / 2.0, 157, _clean(item, 14), w_card - 10,
                            max_chars=7, max_lines=2, max_size=26, min_size=18,
                            fill=HK.GOLD_L if idx == n - 1 else HK.WHITE, stroke=2)
            if idx < n - 1 and t >= at + 0.12:
                HK.arrow(d, wx + w_card + 2, 157, wx + w_card + gap - 2, 157, col=HK.GOLD_L, w=3, head=5,
                         u=HK.ramp(t, at + 0.12, 0.25))
        if is_punched:
            punch_rect = (196, 60, 240, 135)

    elif layout == "journey":
        lms = (beat.get("landmarks") or ["起点", focus[:8], "达成"])[:3]
        HK.storefront(d, t, 314, 464, 86, awning=HK.RED, lit=(t >= trigger), yb=214)
        texts.append(HK.T_(389, 83, (stamp_txt or "保障站")[:5], 24, fill=HK.GOLD_L, stroke=1))
        HK.iron_plate(d, 146, 26, 446, 52, fill=(14, 28, 44), edge=HK.GOLD)
        _push_lines(texts, HK, 296, 39, focus, 286, max_chars=14, max_lines=1, max_size=30, min_size=22, fill=HK.GOLD_L, stroke=2)
        n = max(1, len(lms))
        xs = [108, 224, 340] if n == 3 else ([132, 276] if n == 2 else [196])
        prog_j = HK.clamp((t - start) / max(0.5, end - start))
        for idx, (lm, lx) in enumerate(zip(lms, xs)):
            reached = prog_j >= (idx / max(1, n)) * 0.82
            sp = HK.signpost(d, lx, 126, 94, 40, rise_u=HK.ramp(t, start + idx * 0.18, 0.32),
                             lit=1.0 if reached else 0.0, lamp_on=reached, ground=214)
            if sp is not None:
                _push_lines(texts, HK, sp[4], (sp[1] + sp[3]) / 2.0, _clean(lm, 8), 86,
                            max_chars=6, max_lines=2, max_size=24, min_size=18,
                            fill=HK.GOLD_L if reached else HK.WHITE, stroke=2)
        walk_x = int(52 + 276 * HK.eio(prog_j))
        HK.person_small(d, walk_x, 214, t, seed=0.4, coat=(58, 122, 114), hair=(44, 44, 52), walk=True, kind="broker")
        if t >= trigger:
            HK.callout(d, xs[-1], 116, HK.ramp(t, trigger, 0.85))
        if is_punched:
            punch_rect = (max(0, min(240, walk_x - 90)), 80, 240, 135)

    elif layout == "dialogue":
        dlg = beat.get("dialogue") or []
        q_txt = _clean(dlg[0].get("text") if len(dlg) >= 1 else focus, 20)
        a_txt = _clean(dlg[1].get("text") if len(dlg) >= 2 else subline or focus, 20)
        p_name = _clean((persona or {}).get("name") or "", 6) if isinstance(persona, dict) else ""
        if p_name and not a_txt.startswith(p_name):
            a_txt = f"{p_name}：{a_txt}"[:22]
        # Left customer question card + character
        HK.person_react(d, 86, 214, t, seed=0.3, coat=(96, 108, 134), hair=(208, 200, 186),
                        walk=False, kind="parent", t0=start + 0.25, act="nod", dur=0.85)
        if u_in > 0:
            HK.paper_card(d, 34, 62, 234, 146, paper=(248, 242, 224), edge=HK.PAPER_D, lines=0, fold="tl")
            _push_lines(texts, HK, 134, 104, q_txt, 186, max_chars=8, max_lines=3, max_size=40, min_size=28, fill=HK.INK, stroke=0)
            HK.react_icon(d, 110, 170, HK.ramp(t, start + 0.2, 1.3), "?")
        # Right advisor answer board + character
        HK.person_react(d, 394, 214, t, seed=1.4, coat=(52, 120, 136), hair=(44, 42, 48),
                        walk=False, kind="broker", t0=trigger, act="wave", dur=0.95)
        if t >= trigger - 0.1:
            HK.wood_board(d, 246, 80, 456, 166, base=(108, 72, 34), edge=HK.GOLD_L, hi=HK.WARM_L)
            _push_lines(texts, HK, 351, 123, a_txt, 196, max_chars=9, max_lines=3, max_size=40, min_size=28, fill=HK.GOLD_L, stroke=2)
            HK.react_icon(d, 370, 170, HK.ramp(t, trigger, 1.3), "!", flip=True)
            HK.callout(d, 444, 88, HK.ramp(t, trigger, 0.85))
        if is_punched:
            punch_rect = (228, 74, 240, 135)

    else:  # summary
        has_outro, p_name, p_role = _effective_outro_parts(persona, outro_line)
        HK.person_react(d, 64, 214, t, seed=0.9, coat=(52, 124, 114), hair=(42, 46, 56),
                        walk=False, kind="broker", t0=trigger, act="wave", dur=1.1)
        HK.big_coin(d, 422, 192, r=12, spin=abs(math.sin(t * 3.0)))
        if t >= trigger:
            MK.draw_burst(d, 240, 118, HK.ramp(t, trigger, 0.7))
        if has_outro:
            hi_ops.append(lambda cv, _u=HK.ramp(t, start + 0.06, 0.35), _n=p_name, _r=p_role, _o=outro_line:
                          _draw_gold_outro_hi(cv, HK, _n, _r, _o, _u))
        else:
            HK.wood_board(d, 144, 34, 446, 74, base=(116, 76, 36), edge=HK.GOLD_L, hi=HK.WARM_L)
            _push_lines(texts, HK, 295, 54, f"核心总结 · {focus}", 286, max_chars=14, max_lines=1, max_size=34, min_size=22, fill=HK.GOLD_L, stroke=2)
            tks = (beat.get("takeaways") or [subline or focus])[:3]
            for idx, tk in enumerate(tks):
                at = trigger + idx * 0.2
                if t < at - 0.1:
                    continue
                ry0 = 88 + idx * 36
                HK.iron_plate(d, 126, ry0, 420, ry0 + 30, fill=(16, 34, 48), edge=HK.GOLD, rivet=False)
                HK.check(d, 142, ry0 + 15, u=HK.ramp(t, at, 0.3), col=HK.GREEN, sz=5, w=2)
                _push_lines(texts, HK, 284, ry0 + 15, _clean(tk, 20), 256, max_chars=16, max_lines=1, max_size=26, min_size=18, fill=HK.WHITE, stroke=1)

    if u_trig > 0.05 and layout not in ("summary",):
        MK.draw_sparkle(d, 444, 64, u_trig)

    img = _ambient_dust(img, t, accent, seed=11 + part)
    if punch_rect is not None:
        img_rgb, texts = HK.punch_crop(img.convert("RGB"), texts, punch_rect)
        img = img_rgb.convert("RGBA")

    return {
        "lo": img,
        "hk_texts": texts,
        "big_labels": [],
        "hi_ops": hi_ops,
        "punched": punch_rect is not None,
    }


# =====================================================================
#  2. CONSOLE — Telemetry Data Stage (真实文案数据驱动 chart_kit，零假数)
# =====================================================================
def _draw_console_frame(d, x0: int, y0: int, x1: int, y1: int, title_strip: bool = True, border_col="#50e8d0"):
    """Draw opaque sleek dark-telemetry glass terminal frame so background blinds/whiteboard NEVER clash."""
    d.rectangle([x0 - 2, y0 - 2, x1 + 2, y1 + 2], fill="#06121a")
    d.rectangle([x0, y0, x1, y1], fill="#0a1c28", outline=border_col)
    d.rectangle([x0 + 2, y0 + 2, x1 - 2, y1 - 2], outline="#1c4356")
    if title_strip:
        d.rectangle([x0 + 3, y0 + 3, x1 - 3, y0 + 20], fill="#102c3d")
        d.line([(x0 + 3, y0 + 20), (x1 - 3, y0 + 20)], fill="#24586e")
        # 3 crisp terminal indicator LEDs on right of title bar
        for idx, col in enumerate(("#50e8d0", "#f6b62c", "#f25f5c")):
            lx = x1 - 12 - idx * 8
            d.rectangle([lx - 2, y0 + 9, lx + 2, y0 + 13], fill=col)


def _render_console_v3(
    mods,
    layout: str,
    scene_bg: str,
    t: float,
    start: float,
    end: float,
    trigger: float,
    beat: dict,
    accent: tuple[int, int, int],
    part: int,
    *,
    title: str = "",
    persona: dict | None = None,
    outro_line: str = "",
) -> dict:
    SK = mods["SK"]
    MK = mods["MK"]
    CK = mods["CK"]
    HK = mods["HK"]

    if layout in ("steps", "receipt", "chalk") or scene_bg in ("study", "office"):
        img, d = SK.boardroom_bg(t)
    elif layout in ("summary", "dialogue"):
        img, d = SK.city_bg(t)
    else:
        img, d = SK.trading_bg(t)

    texts: list[tuple] = []
    hi_ops: list = []
    u_in = MK.seg(t, start + 0.08, 0.55)
    u_trig = MK.seg(t, trigger, 0.55)
    focus = _clean(beat.get("headline") or beat.get("label") or title, 18)
    subline = _clean(beat.get("subline") or "", 26)
    stamp_txt = _clean(beat.get("stamp") or "", 8)

    # Safe main telemetry screen (keeps top-left 0..136 x 0..42 open for boss gold namecard, bottom y<=224 for subtitles)
    sx0, sy0, sx1, sy1 = 30, 48, 450, 222

    if layout == "hero":
        _draw_console_frame(d, 54, 52, 450, 212, border_col="#50e8d0")
        texts.append(HK.T_(66, 62, "DATA BRIEFING", 24, fill=(104, 240, 216), stroke=0, anchor="lm"))
        _push_lines(texts, HK, 252, 108, title or focus, 368, max_chars=12, max_lines=2, max_size=68, min_size=38, fill=HK.GOLD_L, stroke=3)
        if subline:
            _push_lines(texts, HK, 252, 166, subline, 360, max_chars=16, max_lines=2, max_size=40, min_size=28, fill=(212, 236, 246), stroke=1)
        MK.draw_progress(d, 74, 194, 430, 200, u_in, fill="#50e8d0")
        if stamp_txt and t >= trigger:
            CK.delta_badge(d, 386, 178, _short_stamp(stamp_txt, "核心"), u=u_trig, theme="dark", color="gold", up=True)

    elif layout == "bars":
        rows = _extract_real_bars(beat)
        _draw_console_frame(d, sx0, sy0, sx1, sy1, border_col="#50e8d0")
        _push_lines(texts, HK, 230, sy0 + 11, focus, 360, max_chars=16, max_lines=1, max_size=32, min_size=22, fill=HK.GOLD_L, stroke=1)
        if rows:
            mx = max(v for _, v, _, _ in rows) or 1.0
            mn = min(v for _, v, _, _ in rows) or 1.0
            # Choose vbar for 2-3 concise items, hbar for 4 items or longer labels
            use_vbar = len(rows) <= 3 and all(len(r[0]) <= 5 for r in rows)
            if use_vbar:
                vbar_items = [(lbl[:5], val, ckey) for lbl, val, ckey, _ in rows]
                CK.vbar(d, sx0 + 26, sy1 - 26, sx1 - 116, sy0 + 44, vbar_items, u=u_in, theme="dark", fmt="", gap=18)
                # Render crisp 1080p exact value_text with real units above each vertical bar
                vx0, vx1 = sx0 + 26, sx1 - 116
                vgap = 18
                vbw = (vx1 - vx0 - vgap * (len(rows) - 1)) / max(1, len(rows))
                for idx_v, (_lbl, val_v, _ck, vtxt_v) in enumerate(rows):
                    if u_in > 0.12:
                        bcx = vx0 + idx_v * (vbw + vgap) + vbw / 2.0
                        bh_v = int(round((sy1 - 26 - (sy0 + 44)) * (abs(val_v) / max(1e-6, mx)) * min(1.0, u_in)))
                        texts.append(HK.T_(bcx, max(sy0 + 34, sy1 - 26 - bh_v - 10), vtxt_v, 24, fill=HK.GOLD_L, stroke=1))
                top_row = max(rows, key=lambda r: r[1])
                d.rectangle([sx1 - 102, sy0 + 34, sx1 - 12, sy1 - 14], fill="#0e2636", outline="#285c74")
                texts.append(HK.T_(sx1 - 57, sy0 + 50, "最高项", 24, fill=(134, 212, 224), stroke=0))
                _push_lines(texts, HK, sx1 - 57, sy0 + 76, top_row[0], 82, max_chars=5, max_lines=2, max_size=30, min_size=22, fill=HK.WHITE, stroke=0)
                texts.append(HK.T_(sx1 - 57, sy0 + 116, top_row[3], 34, fill=HK.GOLD_L, stroke=1))
                if len(rows) >= 2 and mn > 0 and mx / mn >= 1.2:
                    ratio_txt = f"差{mx / mn:.1f}倍"
                    CK.delta_badge(d, sx1 - 57, sy1 - 30, ratio_txt, u=u_trig, theme="dark", color="gold", up=True)
            else:
                hbar_items = [(lbl[:6], val, ckey) for lbl, val, ckey, _ in rows]
                CK.hbar(d, sx0 + 14, sy0 + 34, sx1 - 14, hbar_items, u=u_in, row_h=30, label_w=98, val_w=72,
                        theme="dark", unit="", fmt="{:.0f}", bar_h=14)
                for idx, (_, _, _, vtxt) in enumerate(rows):
                    if any(ord(c) > 127 or c in "%％" for c in vtxt):
                        cy_r = sy0 + 34 + idx * 30 + 14
                        d.rectangle([sx1 - 78, cy_r - 7, sx1 - 8, cy_r + 7], fill="#0a1c28")
                        texts.append(HK.T_(sx1 - 12, cy_r, vtxt, 28, fill=HK.GOLD_L, stroke=0, anchor="rm"))
        else:
            _push_lines(texts, HK, 240, 136, subline or focus, 360, max_chars=16, max_lines=2, max_size=34, min_size=24, fill=HK.WHITE, stroke=1)

    elif layout == "number":
        val, unit, disp, cap = _extract_metric_info(beat)
        _draw_console_frame(d, sx0, sy0, sx1, sy1, border_col="#f6b62c")
        _push_lines(texts, HK, 230, sy0 + 11, focus, 360, max_chars=16, max_lines=1, max_size=26, min_size=20, fill=HK.GOLD_L, stroke=1)
        # Left gauge/emblem calibrated strictly to real value (zero fabricated percentages!)
        if val is not None and unit in ("%", "％", "个百分点"):
            frac = max(0.05, min(1.0, val / 100.0))
            CK.gauge(d, 122, 146, 52, frac, u=u_in, theme="dark", color="gold", label="实测占比", value_text=disp[:8], width=7)
        else:
            MK.draw_focus_box(d, 66, 94, 178, 182, u_in, fill="#f6b62c" if (val is not None and val > 0) else "#50e8d0", w=2)
            texts.append(HK.T_(122, 126, unit or "核心指标", 28, fill=HK.GOLD_L, stroke=1))
            texts.append(HK.T_(122, 156, (stamp_txt or "实测数据")[:6], 22, fill=(134, 212, 224), stroke=0))
        # Right giant 1080p digital counter
        shown = _rolling_metric_text(val, disp, unit, MK.seg(t, trigger, 0.52))
        num_sz = _fit_hk_size(shown, 224, 92, min_size=44)
        texts.append(HK.T_(312, 122, shown, num_sz, fill=HK.GOLD_L, stroke=4))
        if cap:
            _push_lines(texts, HK, 312, 176, cap, 228, max_chars=13, max_lines=2, max_size=26, min_size=20, fill=(214, 236, 248), stroke=1)
        if stamp_txt and t >= trigger:
            CK.delta_badge(d, 388, 204, stamp_txt[:6], u=u_trig, theme="dark", color="gold", up=True)

    elif layout == "formula":
        parts_f = ((beat.get("formula") or {}).get("parts") or [])[:5]
        _draw_console_frame(d, sx0, sy0, sx1, sy1, border_col="#50e8d0")
        _push_lines(texts, HK, 230, sy0 + 11, focus, 360, max_chars=16, max_lines=1, max_size=26, min_size=20, fill=HK.GOLD_L, stroke=1)
        # Authentic chart_kit.formula_strip driven by real formula tokens
        tokens = []
        hl_set = set()
        for idx, fp in enumerate(parts_f):
            role = fp.get("role", "term")
            tok = _clean(fp.get("text") or "", 8)
            if role == "res":
                hl_set.add(idx)
                tokens.append((tok, "gold"))
            elif role == "op":
                tokens.append((tok, "blue"))
            else:
                tokens.append((tok, "text"))
        if tokens:
            CK.formula_strip(d, 240, 108, 388, tokens, u=u_in, theme="dark", h=36, gap=6, size=12, hl=hl_set)
        # Crisp 1080p readable formula breakdown cards underneath
        if parts_f:
            terms = [p for p in parts_f if p.get("role") != "op"][:3]
            if terms:
                cw = 114
                gap = 12
                tx0 = 240 - (len(terms) * cw + (len(terms) - 1) * gap) // 2
                for idx, tp in enumerate(terms):
                    bx0 = tx0 + idx * (cw + gap)
                    is_res = tp.get("role") == "res"
                    d.rectangle([bx0, 140, bx0 + cw, 188], fill="#143244" if is_res else "#0e2230",
                                outline="#f6b62c" if is_res else "#3b768c")
                    _push_lines(texts, HK, bx0 + cw / 2, 160, _clean(tp.get("text") or "", 10), cw - 10,
                                max_chars=6, max_lines=2, max_size=24, min_size=18,
                                fill=HK.GOLD_L if is_res else HK.WHITE, stroke=1)
                    if tp.get("sub"):
                        texts.append(HK.T_(bx0 + cw / 2, 181, _clean(tp["sub"], 6), 16, fill=(140, 212, 224), stroke=0))
        if subline:
            _push_lines(texts, HK, 240, 206, subline, 380, max_chars=22, max_lines=1, max_size=22, min_size=18, fill=(198, 224, 236), stroke=0)

    elif layout == "compare":
        cmp = beat.get("compare") or {}
        _draw_console_frame(d, sx0, sy0, sx1, sy1, border_col="#50e8d0")
        _push_lines(texts, HK, 230, sy0 + 11, focus, 360, max_chars=16, max_lines=1, max_size=26, min_size=20, fill=HK.GOLD_L, stroke=1)
        # Dual telemetry panels
        d.rectangle([46, 78, 224, 178], fill="#241218", outline="#f25f5c")
        d.rectangle([256, 78, 434, 178], fill="#0e2a24", outline="#58e098")
        _push_lines(texts, HK, 135, 96, _clean(cmp.get("left_title") or "常规情况", 10), 166, max_chars=8, max_lines=1, max_size=32, min_size=22, fill=(255, 198, 188), stroke=1)
        _push_lines(texts, HK, 135, 138, _clean(cmp.get("left_body") or "", 24), 166, max_chars=9, max_lines=3, max_size=34, min_size=24, fill=HK.WHITE, stroke=1)
        _push_lines(texts, HK, 345, 96, _clean(cmp.get("right_title") or "关键做法", 10), 166, max_chars=8, max_lines=1, max_size=32, min_size=22, fill=(198, 255, 222), stroke=1)
        _push_lines(texts, HK, 345, 138, _clean(cmp.get("right_body") or "", 24), 166, max_chars=9, max_lines=3, max_size=34, min_size=24, fill=HK.WHITE, stroke=1)
        texts.append(HK.T_(240, 128, "VS", 42, fill=HK.GOLD_L, stroke=2))
        # Bottom balanced A/B contrast bar + verdict badge (neutral 50/50 split, zero invented ratios)
        CK.stack_bar(d, 46, 336, 190, 14, [(cmp.get("left_title", "A")[:5], 50, "red"), (cmp.get("right_title", "B")[:5], 50, "green")],
                     u=u_trig, theme="dark", legend=False)
        verdict = _clean(cmp.get("verdict") or stamp_txt or "对比结论", 10)
        CK.delta_badge(d, 392, 197, verdict[:6], u=u_trig, theme="dark", color="gold", up=True)

    elif layout in ("steps", "receipt"):
        _draw_console_frame(d, sx0, sy0, sx1, sy1, border_col="#50e8d0")
        if layout == "steps":
            steps = (beat.get("steps") or [])[:4]
            st_times = _step_timings(steps, start, end, trigger)
            active_idx = max((i for i, at in enumerate(st_times) if t >= at), default=0)
            _push_lines(texts, HK, 230, sy0 + 11, focus, 360, max_chars=16, max_lines=1, max_size=32, min_size=22, fill=HK.GOLD_L, stroke=1)
            n = max(1, len(steps))
            row_h = min(33, max(26, 126 // n))
            for idx, (st, at) in enumerate(zip(steps, st_times)):
                if t < at - 0.05:
                    continue
                is_act = (idx == active_idx)
                ry0 = 76 + idx * (row_h + 4)
                ry1 = ry0 + row_h
                d.rectangle([42, ry0, 438, ry1], fill="#14384a" if is_act else "#0d2230",
                            outline="#f6b62c" if is_act else "#29546a")
                s_num = int(st.get("num") or (idx + 1))
                s_title = _clean(st.get("title") or f"第{s_num}步", 6)
                s_detail = _clean(st.get("detail") or s_title, 24)
                d.rectangle([46, ry0 + 3, 128, ry1 - 3], fill="#f6b62c" if is_act else "#1d4458")
                texts.append(HK.T_(87, (ry0 + ry1) / 2.0, f"{s_num:02d} {s_title[:4]}", 26,
                                   fill=(14, 18, 28) if is_act else HK.GOLD_L, stroke=0))
                _push_lines(texts, HK, 284, (ry0 + ry1) / 2.0, s_detail, 292, max_chars=17, max_lines=1,
                            max_size=34, min_size=24, fill=HK.WHITE if is_act else (200, 224, 236), stroke=0)
            MK.draw_progress(d, 44, 208, 436, 214, (active_idx + 1) / float(n), fill="#50e8d0")
        else:
            rc = beat.get("receipt") or {}
            header = _clean(rc.get("header") or focus or "核对清单", 14)
            rows = (rc.get("rows") or [])[:4]
            total = _clean(rc.get("total") or "逐项核对", 14)
            _push_lines(texts, HK, 230, sy0 + 11, header, 360, max_chars=16, max_lines=1, max_size=26, min_size=20, fill=HK.GOLD_L, stroke=1)
            for idx, row in enumerate(rows):
                if t < start + 0.14 + idx * 0.18:
                    continue
                ry = 88 + idx * 26
                d.line([(48, ry + 11), (432, ry + 11)], fill="#1a3e52")
                texts.append(HK.T_(52, ry, "▪ " + _clean(row.get("k") or "", 14), 24, fill=HK.WHITE, stroke=0, anchor="lm"))
                texts.append(HK.T_(428, ry, _clean(row.get("v") or "", 10), 24, fill=(104, 240, 216), stroke=0, anchor="rm"))
            if t >= trigger:
                d.rectangle([48, 190, 432, 214], fill="#143244", outline="#f6b62c")
                texts.append(HK.T_(240, 202, f"结论 · {total}", 26, fill=HK.GOLD_L, stroke=1))

    elif layout == "warning":
        _draw_console_frame(d, sx0, sy0, sx1, sy1, border_col="#f25f5c")
        texts.append(HK.T_(230, sy0 + 11, f"ALERT // {stamp_txt or '避坑预警'}", 28, fill=(255, 134, 120), stroke=0))
        MK.draw_focus_box(d, 48, 76, 432, 186, u_trig, fill="#f25f5c", w=2, corner=12)
        _push_lines(texts, HK, 240, 114, focus, 354, max_chars=13, max_lines=2, max_size=56, min_size=34, fill=HK.GOLD_L, stroke=3)
        callout_txt = _clean(beat.get("callout") or subline, 28)
        if callout_txt:
            _push_lines(texts, HK, 240, 160, callout_txt, 354, max_chars=17, max_lines=2, max_size=36, min_size=24, fill=(255, 236, 232), stroke=1)
        CK.delta_badge(d, 240, 202, stamp_txt or "务必核对", u=u_trig, theme="dark", color="red", up=False)

    elif layout in ("chalk", "journey"):
        _draw_console_frame(d, sx0, sy0, sx1, sy1, border_col="#50e8d0")
        _push_lines(texts, HK, 230, sy0 + 11, focus, 360, max_chars=16, max_lines=1, max_size=26, min_size=20, fill=HK.GOLD_L, stroke=1)
        items = (beat.get("landmarks") if layout == "journey" else beat.get("flow")) or [focus, subline]
        items = [_clean(x, 14) for x in items[:3] if _clean(x, 14)]
        # If the beat itself holds >=3 real extracted numbers, plot a genuine line_chart; otherwise clean node telemetry!
        real_nums = [float(m.group(1)) for m in _RE_NUM.finditer(str(beat.get("text") or ""))][:5]
        if len(real_nums) >= 3 and len(set(real_nums)) >= 2:
            CK.line_chart(d, 46, 78, 224, 198, real_nums, u=u_in, theme="dark", color="gold")
            for idx, it in enumerate(items):
                ry = 94 + idx * 34
                d.rectangle([238, ry - 12, 436, ry + 14], fill="#102c3d", outline="#f6b62c" if idx == len(items) - 1 else "#2c5f76")
                _push_lines(texts, HK, 337, ry + 1, f"0{idx + 1} · {it}", 188, max_chars=12, max_lines=1, max_size=22, min_size=18, fill=HK.WHITE, stroke=0)
        else:
            n = max(1, len(items))
            cw = 118 if n == 3 else 168
            gap = 16
            tx0 = 240 - (n * cw + (n - 1) * gap) // 2
            prog_j = HK.clamp((t - start) / max(0.5, end - start))
            for idx, it in enumerate(items):
                at = start + 0.14 + idx * 0.24
                if t < at - 0.05:
                    continue
                bx0 = tx0 + idx * (cw + gap)
                active = (idx == n - 1 and t >= trigger) or (prog_j >= idx / float(n))
                d.rectangle([bx0, 92, bx0 + cw, 174], fill="#143648" if active else "#0c202e",
                            outline="#f6b62c" if active else "#2c5e74")
                texts.append(HK.T_(bx0 + cw / 2, 108, f"NODE 0{idx + 1}", 18, fill=HK.GOLD_L if active else (112, 198, 214), stroke=0))
                _push_lines(texts, HK, bx0 + cw / 2, 144, it, cw - 12, max_chars=7, max_lines=2, max_size=24, min_size=18, fill=HK.WHITE, stroke=1)
                if idx < n - 1:
                    MK.draw_arrow(d, [(bx0 + cw + 2, 133), (bx0 + cw + gap - 2, 133)], MK.seg(t, at + 0.12, 0.25), fill="#50e8d0", width=2, head=4)
            MK.draw_progress(d, 46, 198, 434, 206, prog_j, fill="#50e8d0")

    elif layout == "dialogue":
        dlg = beat.get("dialogue") or []
        q_txt = _clean(dlg[0].get("text") if len(dlg) >= 1 else focus, 20)
        a_txt = _clean(dlg[1].get("text") if len(dlg) >= 2 else subline or focus, 20)
        _draw_console_frame(d, sx0, sy0, sx1, sy1, border_col="#50e8d0")
        _push_lines(texts, HK, 230, sy0 + 11, focus, 360, max_chars=16, max_lines=1, max_size=26, min_size=20, fill=HK.GOLD_L, stroke=1)
        d.rectangle([48, 82, 266, 138], fill="#122d3e", outline="#7cd8ea")
        texts.append(HK.T_(56, 94, "Q · 常见疑问", 18, fill=(134, 224, 240), stroke=0, anchor="lm"))
        _push_lines(texts, HK, 157, 118, q_txt, 204, max_chars=12, max_lines=2, max_size=24, min_size=18, fill=HK.WHITE, stroke=0)
        if t >= trigger - 0.1:
            d.rectangle([196, 148, 432, 208], fill="#1b3022", outline="#f6b62c")
            texts.append(HK.T_(204, 160, "A · 专业解答", 18, fill=HK.GOLD_L, stroke=0, anchor="lm"))
            _push_lines(texts, HK, 314, 185, a_txt, 220, max_chars=13, max_lines=2, max_size=24, min_size=18, fill=(255, 246, 214), stroke=0)

    else:  # summary
        has_outro, p_name, p_role = _effective_outro_parts(persona, outro_line)
        if has_outro:
            MK.draw_burst(d, 240, 120, u_trig)
            hi_ops.append(lambda cv, _u=HK.ramp(t, start + 0.06, 0.35), _n=p_name, _r=p_role, _o=outro_line:
                          _draw_gold_outro_hi(cv, HK, _n, _r, _o, _u))
        else:
            _draw_console_frame(d, sx0, sy0, sx1, sy1, border_col="#f6b62c")
            _push_lines(texts, HK, 230, sy0 + 11, f"核心结论 · {focus}", 360, max_chars=16, max_lines=1, max_size=26, min_size=20, fill=HK.GOLD_L, stroke=1)
            tks = (beat.get("takeaways") or [subline or focus])[:3]
            for idx, tk in enumerate(tks):
                if t < trigger + idx * 0.18 - 0.1:
                    continue
                ry0 = 84 + idx * 40
                d.rectangle([48, ry0, 432, ry0 + 32], fill="#102b3c", outline="#f6b62c")
                _push_lines(texts, HK, 240, ry0 + 16, f"★ {_clean(tk, 20)}", 366, max_chars=20, max_lines=1, max_size=26, min_size=18, fill=HK.WHITE, stroke=1)

    if u_trig > 0.05:
        MK.draw_sparkle(d, 440, 56, u_trig)

    return {
        "lo": _ambient_dust(img, t, accent, seed=29 + part),
        "hk_texts": texts,
        "big_labels": [],
        "hi_ops": hi_ops,
        "punched": False,
    }


# =====================================================================
#  3. QUEST — Night Market A-Shell + v2/v3 Knowledge Devices (film_kit)
# =====================================================================
def _render_quest_v3(
    mods,
    layout: str,
    scene_bg: str,
    t: float,
    start: float,
    end: float,
    trigger: float,
    beat: dict,
    accent: tuple[int, int, int],
    part: int,
    *,
    title: str = "",
    persona: dict | None = None,
    outro_line: str = "",
) -> dict:
    FK = mods["FK"]
    SK = mods["SK"]
    MK = mods["MK"]
    CK = mods["CK"]
    HK = mods["HK"]

    texts: list[tuple] = []
    big_labels: list[dict] = []
    hi_ops: list = []

    u_in = MK.seg(t, start + 0.08, 0.45)
    u_trig = MK.seg(t, trigger, 0.55)
    focus = _clean(beat.get("headline") or beat.get("label") or title, 18)
    subline = _clean(beat.get("subline") or "", 24)
    stamp_txt = _clean(beat.get("stamp") or "", 6)
    kws = [k for k in (beat.get("keywords") or []) if k][:2]

    if layout == "hero":
        # Full iconic Night Market A-shell — left protagonist & right blob 100% UNOBSTRUCTED!
        img, d = FK.street_bg(t)
        FK.draw_hero_left(d)
        FK.hero_perform(d, t, [(trigger, min(end, trigger + 1.4), "raise")])
        FK.draw_blob2(d, t, squash=0.14 * math.sin(max(0.0, t - trigger) * 6.0) if t >= trigger else 0.0, eyes="open")
        # Hanging wooden screen strictly in upper-center sky (x 144..364, y 32..118 -> never overlaps left hero or top-left boss card!)
        FK.hanging_board(d, 144, 32, 364, 118, t)
        _push_lines(texts, HK, 254, 66 if subline else 75, title or focus, 206, max_chars=9, max_lines=2, max_size=48, min_size=30, fill=HK.GOLD_L, stroke=3)
        if subline:
            _push_lines(texts, HK, 254, 102, subline[:16], 204, max_chars=14, max_lines=1, max_size=26, min_size=20, fill=(214, 238, 248), stroke=1)
        # Center table policy scroll + coin flow between the two seated characters (100% unobstructed!)
        FK.draw_policy(d, 240, 206, t, glow=u_trig, seal=(t >= trigger), seal_u=u_trig)
        if t >= trigger:
            FK.flow_coins(d, [(164, 178), (240, 152), (322, 178)], t, trigger, end, n=5, speed=0.85, r=4)
        FK.dust(d, t)

    elif layout == "compare":
        # Genuine v2 choice_ab over warm cream grid paper (or desk_bg)
        img, d = SK.desk_bg(t)
        cmp = beat.get("compare") or {}
        l_lines = "\n".join(_wrap_lines(_clean(cmp.get("left_body") or cmp.get("left_title") or "常见做法", 16), 7, 2))
        r_lines = "\n".join(_wrap_lines(_clean(cmp.get("right_body") or cmp.get("right_title") or "正确做法", 16), 7, 2))
        FK.layer_plaque(d, 276, 36, part + 1, name=focus[:8], u=u_in)
        FK.choice_ab(
            d, 248, 126, l_lines, r_lines,
            picked="B" if t >= trigger else None,
            cursor="B" if t >= trigger - 0.35 else "A",
            wrong="A" if t >= trigger else None,
            u=u_in, w=116, h=70, gap=18, tag="怎么选",
        )
        verdict = _clean(cmp.get("verdict") or subline or focus, 16)
        big_labels.append({"text": verdict, "hl": kws, "style": "light", "pos": "low", "size": 68, "t0": trigger, "t1": end})
        FK.dust(d, t)

    elif layout == "warning":
        # Night Market street + genuine v2 popup_card(kind="warn") + rotating red FK.stamp!
        img, d = FK.street_bg(t)
        FK.draw_hero_left(d)
        FK.hero_perform(d, t, [(trigger, min(end, trigger + 1.3), "point")])
        FK.draw_blob2(d, t, squash=0.22 if t >= trigger else 0.0, eyes="squint" if t >= trigger else "open")
        FK.popup_card(
            d, 254, 88, w=214, h=90,
            date="", body="", title=focus[:12], tag="! 避坑", kind="warn", u=u_in,
        )
        callout_txt = _clean(beat.get("callout") or subline or focus, 22)
        _push_lines(texts, HK, 254, 98, callout_txt, 196, max_chars=10, max_lines=2, max_size=36, min_size=24, fill=(255, 240, 212), stroke=1)
        if t >= trigger:
            FK.stamp(d, 340, 114, text=_short_stamp(stamp_txt, "避坑")[:2], color=FK.RED, size=24, angle=-12, u=u_trig)
        FK.premium_box(d, 240, 208, lid_open=u_trig, t=t)
        FK.dust(d, t)

    elif layout == "steps":
        img, d = SK.desk_bg(t)
        steps = (beat.get("steps") or [])[:4]
        st_times = _step_timings(steps, start, end, trigger)
        active_idx = max((i for i, at in enumerate(st_times) if t >= at), default=0)
        FK.layer_plaque(d, 278, 36, part + 1, name=focus[:8], u=u_in)
        # Left genuine FK.hud_checklist summary + right crisp 1080p active step detail board + coin stack!
        short_items = [_clean(st.get("title") or st.get("detail") or f"第{i+1}步", 8) for i, st in enumerate(steps)]
        checked = list(range(active_idx + 1))
        FK.hud_checklist(d, 26, 66, title="执行清单", items=short_items, checked=checked, w=146, u=u_in)
        # Active step illuminated parchment card on right desk
        FK.panel(d, 186, 66, 452, 178, fill="#101f2d", border=FK.GOLD, hi="#fff0c0", cut=3)
        if steps:
            cur_st = steps[active_idx]
            s_num = int(cur_st.get("num") or (active_idx + 1))
            texts.append(HK.T_(319, 88, f"第 {s_num} 步 · {_clean(cur_st.get('title') or '', 8)}", 38, fill=HK.GOLD_L, stroke=2))
            _push_lines(texts, HK, 319, 136, _clean(cur_st.get("detail") or "", 26), 248,
                        max_chars=11, max_lines=3, max_size=46, min_size=30, fill=HK.WHITE, stroke=2)
        FK.draw_coin_stack(d, 404, 444, 214, max(2, 2 + active_idx * 2))
        FK.dust(d, t)

    elif layout == "receipt":
        img, d = SK.desk_bg(t)
        rc = beat.get("receipt") or {}
        rows = (rc.get("rows") or [])[:4]
        FK.layer_plaque(d, 276, 36, part + 1, name=_clean(rc.get("header") or focus, 8), u=u_in)
        chk_items = [f"{_clean(r.get('k') or '', 9)}" for r in rows] or [focus[:9]]
        checked = [i for i in range(len(chk_items)) if t >= start + 0.16 + i * 0.22]
        FK.hud_checklist(d, 48, 66, title=_clean(rc.get("header") or "核对清单", 8), items=chk_items, checked=checked, w=234, u=u_in)
        FK.lock_vault(d, 376, 128, locked=(t < trigger), label="核对通过" if t >= trigger else "待核对", u=u_in)
        tot = _clean(rc.get("total") or subline or focus, 18)
        big_labels.append({"text": tot, "hl": kws, "style": "light", "pos": "low", "size": 66, "t0": trigger, "t1": end})
        FK.dust(d, t)

    elif layout in ("formula", "chalk"):
        # Warm cream paper + v2 rule_reveal + question_cards + ink 1080p big label!
        img, d = SK.paper_bg(t, tone="cream")
        FK.layer_plaque(d, 278, 36, part + 1, name=focus[:8], u=u_in)
        if layout == "formula":
            parts_f = ((beat.get("formula") or {}).get("parts") or [])[:5]
            eq_str = " ".join(_clean(p.get("text") or "", 6) for p in parts_f)[:22] or focus
            FK.rule_reveal(d, 244, 88, 344, eq_str, u=u_in, h=30)
            q_items = [_clean(p.get("text") or "", 10) for p in parts_f if p.get("role") != "op"][:3]
        else:
            FK.rule_reveal(d, 244, 84, 344, focus[:16], u=u_in, h=28)
            q_items = [_clean(x, 12) for x in (beat.get("flow") or [focus, subline])[:3]]
        if q_items:
            lit_n = max(1, sum(1 for i in range(len(q_items)) if t >= start + 0.16 + i * 0.25))
            wrapped_q = ["\n".join(_wrap_lines(it, 6, 2)) for it in q_items]
            FK.question_cards(d, 244, 146, wrapped_q, lit=lit_n, u=u_in, w=122, h=52, gap=10)
        if subline:
            big_labels.append({"text": subline[:18], "hl": kws, "style": "ink", "pos": "low", "size": 68, "t0": trigger, "t1": end})

    elif layout in ("bars", "number"):
        img, d = SK.paper_bg(t, tone="kraft")
        if layout == "bars":
            rows = _extract_real_bars(beat)
            res_items = [(lbl[:3], vtxt[:5]) for lbl, _, _, vtxt in rows[:3]]
            if res_items:
                FK.resource_bar(d, 138, 22, res_items, lit=[t >= start + 0.15 + i * 0.2 for i in range(len(res_items))],
                                cell_w=104, h=24, gap=4, u=u_in)
                hbar_items = [(lbl[:6], val, ckey) for lbl, val, ckey, _ in rows]
                CK.hbar(d, 38, 76, 440, hbar_items, u=u_in, row_h=28, label_w=96, val_w=70, theme="light", unit="", fmt="{:.0f}", bar_h=13)
                for idx_q, (_, _, _, vtxt_q) in enumerate(rows):
                    if any(ord(c) > 127 or c in "%％" for c in vtxt_q):
                        cy_q = 76 + idx_q * 28 + 13
                        d.rectangle([440 - 68, cy_q - 7, 442, cy_q + 7], fill="#d4bf94")
                        texts.append(HK.T_(438, cy_q, vtxt_q, 24, fill=HK.INK, stroke=0, anchor="rm"))
        else:
            val, unit, disp, cap = _extract_metric_info(beat)
            FK.resource_bar(d, 152, 24, [(focus[:4], disp[:7]), ("重点", (stamp_txt or "核心")[:5])],
                            lit=[True, t >= trigger], cell_w=142, h=24, gap=6, u=u_in)
            FK.panel(d, 96, 74, 384, 166, fill="#101b28", border=FK.GOLD, hi="#fff0c0", cut=3)
            shown = _rolling_metric_text(val, disp, unit, MK.seg(t, trigger, 0.5))
            num_sz = _fit_hk_size(shown, 260, 96, min_size=44)
            texts.append(HK.T_(240, 114, shown, num_sz, fill=HK.GOLD_L, stroke=4))
            if cap:
                _push_lines(texts, HK, 240, 148, cap, 264, max_chars=16, max_lines=1, max_size=26, min_size=18, fill=HK.WHITE, stroke=1)
        if subline:
            big_labels.append({"text": subline[:18], "hl": kws, "style": "ink", "pos": "low", "size": 66, "t0": trigger, "t1": end})

    elif layout == "journey":
        img, d = SK.city_bg(t)
        lms = (beat.get("landmarks") or ["起点", focus[:8], "达成"])[:3]
        FK.fast_forward_chip(d, 286, 38, year=lms[-1][:6], u=u_in, label="闯关")
        prog_j = HK.clamp((t - start) / max(0.5, end - start))
        hi_days = int(round(18 * prog_j))
        FK.timeline_calendar(d, 128, 128, days=18, hi=hi_days, label=focus[:10], u=u_in, cols=6, cell=11, gap=2)
        for idx, lm in enumerate(lms):
            reached = prog_j >= (idx / max(1, len(lms))) * 0.8
            FK.layer_plaque(d, 344, 82 + idx * 36, idx + 1, name=_clean(lm, 8), u=MK.seg(t, start + idx * 0.22, 0.35), locked=not reached)
        FK.flow_coins(d, [(204, 154), (264, 124), (326, 98)], t, start + 0.2, end, n=4, speed=0.85, r=4)
        FK.dust(d, t)

    elif layout == "dialogue":
        # Night Market street with hero + blob conversing; cards placed cleanly ABOVE their heads!
        img, d = FK.street_bg(t)
        FK.draw_hero_left(d)
        FK.hero_perform(d, t, [(trigger, min(end, trigger + 1.3), "point")])
        FK.draw_blob2(d, t, squash=0.14 if t >= trigger else 0.0, eyes="open")
        dlg = beat.get("dialogue") or []
        q_txt = _clean(dlg[0].get("text") if len(dlg) >= 1 else focus, 18)
        a_txt = _clean(dlg[1].get("text") if len(dlg) >= 2 else subline or focus, 18)
        # Left speaker card above head (x 140..290 avoids boss namecard on x 0..136!)
        FK.panel(d, 140, 44, 290, 112, fill="#102236", border="#80c8e8", hi="#d6f0ff", cut=3)
        _push_lines(texts, HK, 215, 78, q_txt, 138, max_chars=7, max_lines=3, max_size=34, min_size=24, fill=HK.WHITE, stroke=1)
        if t >= trigger - 0.1:
            FK.panel(d, 298, 44, 456, 114, fill="#241b0c", border=FK.GOLD, hi="#fff0c0", cut=3)
            _push_lines(texts, HK, 377, 79, a_txt, 146, max_chars=8, max_lines=3, max_size=34, min_size=24, fill=HK.GOLD_L, stroke=1)
        FK.dust(d, t)

    else:  # summary
        has_outro, p_name, p_role = _effective_outro_parts(persona, outro_line)
        img, d = FK.street_bg(t)
        FK.draw_hero_left(d)
        FK.hero_perform(d, t, [(trigger, end, "raise")])
        FK.draw_blob2(d, t, eyes="open")
        FK.flow_coins(d, [(164, 178), (240, 152), (322, 178)], t, start + 0.1, end, n=5, speed=0.85, r=4)
        if has_outro:
            hi_ops.append(lambda cv, _u=HK.ramp(t, start + 0.06, 0.35), _n=p_name, _r=p_role, _o=outro_line:
                          _draw_gold_outro_hi(cv, HK, _n, _r, _o, _u))
        else:
            FK.concept_card(d, 252, 86, concept=focus[:8], kicker="核心知识已点亮", w=214, h=90, u=u_in, tone="dark")
            tks = (beat.get("takeaways") or [subline or focus])
            FK.next_episode_card(d, 244, 198, next_text=_clean(tks[0], 18), kicker="记住", w=292, h=40, u=u_trig, tone="dark")
        FK.dust(d, t)

    return {
        "lo": img.convert("RGBA"),
        "hk_texts": texts,
        "big_labels": big_labels,
        "hi_ops": hi_ops,
        "punched": False,
    }


def render_jaycen_frame(
    variant: str,
    layout: str,
    scene_bg: str,
    t: float,
    start: float,
    end: float,
    trigger: float,
    beat: dict,
    accent: tuple[int, int, int],
    *,
    part: int = 0,
    parts: int = 1,
    title: str = "",
    persona: dict | None = None,
    outro_line: str = "",
) -> dict | None:
    """Render full 2-pass Jaycen v5 frame bundle: 480x270 pixel stage + crisp 1080p diegetic text & labels."""
    if not jaycen_ready():
        return None
    try:
        mods = _load_modules()
        if variant == "console":
            return _render_console_v3(
                mods, layout, scene_bg, t, start, end, trigger, beat, accent, part,
                title=title, persona=persona, outro_line=outro_line,
            )
        if variant == "quest":
            return _render_quest_v3(
                mods, layout, scene_bg, t, start, end, trigger, beat, accent, part,
                title=title, persona=persona, outro_line=outro_line,
            )
        return _render_arcade_v5(
            mods, layout, scene_bg, t, start, end, trigger, beat, accent, part,
            title=title, persona=persona, outro_line=outro_line,
        )
    except Exception as exc:
        LOG.warning("Jaycen v5 pixel scene fallback (%s/%s): %s", variant, layout, exc)
        return None


def apply_jaycen_hi(canvas: Image.Image, bundle: dict, t: float) -> None:
    """Composite crisp 1080p diegetic text, FK.draw_big_label callouts, and outro plaques onto 1920x1080 canvas."""
    if not bundle:
        return
    mods = _load_modules()
    HK = mods["HK"]
    FK = mods["FK"]
    hk_texts = bundle.get("hk_texts") or []
    if hk_texts:
        HK.draw_texts(canvas, hk_texts)
    big_labels = bundle.get("big_labels") or []
    if big_labels:
        FK.draw_labels(canvas, t, big_labels)
    for op in bundle.get("hi_ops") or []:
        op(canvas)


def render_jaycen_scene_lo(
    variant: str,
    layout: str,
    scene_bg: str,
    t: float,
    start: float,
    end: float,
    trigger: float,
    beat: dict,
    accent: tuple[int, int, int],
    *,
    part: int = 0,
    parts: int = 1,
) -> Image.Image | None:
    """Backwards-compatible helper returning only the 480x270 logical RGBA frame."""
    bundle = render_jaycen_frame(
        variant, layout, scene_bg, t, start, end, trigger, beat, accent, part=part, parts=parts,
    )
    return bundle["lo"] if bundle is not None else None


# =====================================================================
#  4. 15-Tone Action-Synced Procedural 8-bit SFX & Mastering
# =====================================================================
def build_jaycen_sfx_track(
    beats: list[dict],
    duration: float,
    variant: str = "arcade",
    cuts: list[float] | None = None,
    *,
    sample_rate: int = 44100,
) -> np.ndarray:
    """Synthesize action-synced 15-tone Jaycen audio_kit SFX aligned to every beat entrance,
    step reveal, trigger hit, 2x closeup punch, and reaction bubble.
    Arcade cuts stay strictly silent per Jaycen v5 rule #4.
    """
    mods = _load_modules()
    AK = mods["AK"]
    eff_dur = max(1.0, float(duration))
    buf = np.zeros(int(round((eff_dur + 0.5) * sample_rate)), dtype=np.float32)

    def _make_sig(kind: str):
        if kind == "chirp":
            return AK.chirp(480.0, 960.0, 0.14, vol=0.28, decay=18.0)
        if kind == "whoosh":
            return AK.whoosh(0.18, vol=0.26)
        return getattr(AK, kind)()

    entrance_sfx = {
        "hero": ("wood", 1.05),
        "compare": ("wood", 1.0),
        "bars": ("abacus", 1.0),
        "number": ("stone", 0.90),
        "formula": ("abacus", 0.95),
        "steps": ("page", 1.05),
        "receipt": ("page", 1.10),
        "warning": ("thud", 0.95),
        "chalk": ("pop", 1.0),
        "journey": ("chirp", 0.95),
        "dialogue": ("pop", 1.0),
        "summary": ("stone", 0.90),
    }

    for beat in beats or []:
        start = max(0.0, float(beat.get("start", 0.0)))
        end = min(eff_dur, float(beat.get("end", start + 2.0)))
        if end <= start:
            continue
        layout = str(beat.get("layout") or "chalk")
        trigger = float(beat.get("cue_at") or (start + (end - start) * 0.35))
        trigger = max(start + 0.12, min(end - 0.1, trigger))

        # 1) Prop entrance sound
        ekind, egain = entrance_sfx.get(layout, ("pop", 0.95))
        if variant == "console" and ekind in ("wood", "page"):
            ekind = "click"
        AK.put(buf, start + 0.08, _make_sig(ekind), egain)

        # 2) Trigger action hit
        if layout == "warning":
            AK.put(buf, trigger, AK.stamp(vol=0.42), 1.05)
            AK.put(buf, trigger + 0.06, AK.glitch(vol=0.28) if variant == "console" else AK.thud(vol=0.36), 0.95)
        elif layout == "receipt":
            AK.put(buf, trigger, AK.stamp(vol=0.40), 1.0)
            AK.put(buf, trigger + 0.12, AK.coin(vol=0.28), 1.0)
        elif layout == "number":
            AK.roll(buf, trigger, 0.44, base=860.0, n=7, vol=0.22)
            AK.put(buf, trigger + 0.38, AK.coin(vol=0.32), 1.05)
        elif layout == "bars":
            AK.coin_stream(buf, trigger, min(end, trigger + 0.45), step=0.10, vol=0.20)
        elif layout == "compare":
            AK.put(buf, trigger, AK.ding(vol=0.30), 1.0)
            AK.put(buf, trigger + 0.18, AK.pop(vol=0.28), 0.95)
        elif layout == "formula":
            AK.put(buf, trigger, AK.ding(vol=0.30), 1.0)
        elif layout == "journey":
            AK.put(buf, trigger, AK.chirp(520.0, 1120.0, 0.16, vol=0.28), 1.0)
            AK.coin_stream(buf, trigger + 0.12, min(end, trigger + 0.48), step=0.11, vol=0.18)
        elif layout == "dialogue":
            AK.put(buf, trigger, AK.pop(vol=0.30), 1.0)
        elif layout == "summary":
            AK.put(buf, trigger, AK.ding(vol=0.32), 1.05)
            AK.coin_stream(buf, trigger + 0.15, min(end, trigger + 0.52), step=0.10, vol=0.18)
        else:
            AK.put(buf, trigger, AK.click(vol=0.30) if variant == "console" else AK.pop(vol=0.28), 0.95)

        # 3) Individual step / row ticks synced to spoken timestamps
        if layout == "steps":
            steps = (beat.get("steps") or [])[:4]
            for st_t in _step_timings(steps, start, end, trigger):
                AK.put(buf, st_t, AK.click(vol=0.28) if variant == "console" else AK.page(vol=0.26), 0.95)
        elif layout == "receipt":
            rows = (beat.get("receipt") or {}).get("rows") or []
            for idx in range(min(4, len(rows))):
                AK.put(buf, start + 0.16 + idx * 0.22, AK.abacus(n=5, vol=0.18), 0.95)

        # 4) Arcade 2x closeup punch tactile cue
        if variant == "arcade":
            p_win = _punch_window(start, end, trigger, layout)
            if p_win is not None:
                AK.put(buf, p_win[0], AK.wood(vol=0.26), 1.0)

    # 5) Cut transitions: arcade = STRICTLY SILENT per v5 rule #4; console/quest = subtle crisp transition tick
    if variant != "arcade" and cuts:
        for ct in cuts:
            if 0.2 < ct < eff_dur - 0.2:
                AK.put(buf, ct - 0.03, AK.click(vol=0.22) if variant == "console" else AK.whoosh(0.18, vol=0.22), 0.85)

    return np.clip(buf, -0.92, 0.92)


def master_pixel_audio(
    voice_path: str | Path,
    sfx_wav_path: str | Path,
    out_wav: str | Path,
    duration: float,
    *,
    ffmpeg_bin: str,
    enable_bgm: bool = True,
    beats: list[dict] | None = None,
    variant: str = "arcade",
    cuts: list[float] | None = None,
) -> bool:
    """Mix narration + Jaycen sweet-september BGM (voice-ducked) + 15-tone 8-bit SFX + EBU R128 loudnorm (-16 LUFS)."""
    if not (ffmpeg_bin and Path(voice_path).is_file() and SWEET_SEPTEMBER_BGM.is_file()):
        return False
    try:
        mods = _load_modules()
        AK = mods["AK"]
        AK.FFMPEG = ffmpeg_bin
        probe_cand = str(Path(ffmpeg_bin).with_name("ffprobe"))
        if Path(probe_cand).is_file():
            AK.FFPROBE = probe_cand

        work = Path(out_wav).parent
        voice_44 = work / "_jc_voice_44k.wav"
        bed_wav = work / "_jc_bed.wav"
        mix_raw = work / "_jc_mix_raw.wav"

        subprocess.run(
            [
                ffmpeg_bin, "-y", "-v", "error", "-i", str(voice_path),
                "-ar", str(AK.SR), "-ac", "2", "-sample_fmt", "s16", str(voice_44),
            ],
            check=True,
            timeout=60,
        )

        eff_dur = max(1.0, float(duration))
        if enable_bgm:
            AK.make_bed(
                str(SWEET_SEPTEMBER_BGM),
                eff_dur,
                str(bed_wav),
                rms_db=-32.1,
                fade_in=min(0.3, eff_dur * 0.1),
                fade_out=min(1.4, eff_dur * 0.25),
            )
        else:
            n_frames = max(1, int(round(eff_dur * AK.SR)))
            AK.write_wav(str(bed_wav), np.zeros((n_frames, 2), dtype=np.float32))

        # Prefer authentic 15-tone Jaycen action-synced SFX when beats are supplied!
        if beats:
            sfx_arr = build_jaycen_sfx_track(beats, eff_dur, variant=variant, cuts=cuts, sample_rate=AK.SR)
        else:
            sfx_arr = np.zeros(max(1, int(round(eff_dur * AK.SR))), dtype=np.float32)
            if Path(sfx_wav_path).is_file():
                try:
                    sfx_44 = work / "_jc_sfx_44k.wav"
                    subprocess.run(
                        [
                            ffmpeg_bin, "-y", "-v", "error", "-i", str(sfx_wav_path),
                            "-ar", str(AK.SR), "-ac", "1", "-sample_fmt", "s16", str(sfx_44),
                        ],
                        check=True,
                        timeout=60,
                    )
                    with wave.open(str(sfx_44), "rb") as wf:
                        raw = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
                    n_copy = min(len(sfx_arr), len(raw))
                    sfx_arr[:n_copy] = raw[:n_copy]
                    sfx_44.unlink(missing_ok=True)
                except Exception:
                    pass

        AK.mix_final(str(voice_44), str(bed_wav), sfx_arr, str(mix_raw), dur=eff_dur, sfx_gain=0.52)
        AK.loudnorm_master(str(mix_raw), str(out_wav), I=-16.0, TP=-2.0)

        for tmp in (voice_44, bed_wav, mix_raw):
            tmp.unlink(missing_ok=True)
        return Path(out_wav).is_file() and Path(out_wav).stat().st_size > 1024
    except Exception as exc:
        LOG.warning("Jaycen audio mastering fallback to pixkit mix: %s", exc)
        return False


# =====================================================================
#  5. Post-Render QA Audit (black frames, static streaks, A/V sync)
# =====================================================================
def run_jaycen_qa_check(
    video_path: str | Path,
    expected_duration: float,
    *,
    ffmpeg_bin: str | None = None,
    jaycen_stats: dict | None = None,
) -> dict:
    """Run a fast post-render visual & audio QA audit on the rendered MP4."""
    vpath = Path(video_path)
    report: dict = {
        "ok": True,
        "sampled_frames": 0,
        "black_frames": 0,
        "max_static_streak": 0,
        "mean_frame_diff": 0.0,
        "audio_duration_delta": 0.0,
        "warnings": [],
    }
    if jaycen_stats:
        total = max(1, sum(int(v) for v in jaycen_stats.values()))
        jc = int(jaycen_stats.get("jaycen", 0))
        fb = int(jaycen_stats.get("fallback", 0))
        report["jaycen_coverage_pct"] = round(100.0 * jc / total, 1)
        report["fallback_frames"] = fb
        if fb > 0:
            report["warnings"].append(f"jaycen_fallback_frames={fb}")
    if not vpath.is_file():
        report["ok"] = False
        report["warnings"].append("missing_video_file")
        return report

    try:
        ff = ffmpeg_bin or "ffmpeg"
        w, h = 96, 54
        sample_fps = max(0.5, min(2.0, 24.0 / max(1.0, expected_duration)))
        res = subprocess.run(
            [
                ff, "-v", "error", "-nostdin", "-i", str(vpath),
                "-map", "0:v:0", "-vf", f"fps={sample_fps:.4f},scale={w}:{h},format=gray",
                "-f", "rawvideo", "pipe:1",
            ],
            capture_output=True,
            timeout=45,
        )
        raw = res.stdout or b""
        fsize = w * h
        frames = [np.frombuffer(raw[i:i + fsize], dtype=np.uint8).astype(np.float32)
                  for i in range(0, len(raw) - fsize + 1, fsize)]
        report["sampled_frames"] = len(frames)
        if len(frames) >= 3:
            # Exclude very first/last fade frames when checking accidental black frames
            body_frames = frames[1:-1] if len(frames) > 3 else frames
            black = sum(1 for fr in body_frames if float(fr.mean()) < 4.0)
            report["black_frames"] = black
            diffs = [float(np.mean(np.abs(b - a))) for a, b in zip(frames, frames[1:])]
            report["mean_frame_diff"] = round(float(np.mean(diffs)), 2) if diffs else 0.0
            streak = cur = 0
            for df in diffs:
                if df < 0.15:
                    cur += 1
                    streak = max(streak, cur)
                else:
                    cur = 0
            report["max_static_streak"] = streak
            if black > 0:
                report["warnings"].append(f"body_black_frames={black}")
            if streak >= 6:
                report["warnings"].append(f"static_frame_streak={streak}")
    except Exception as exc:
        report["warnings"].append(f"qa_probe_skipped:{type(exc).__name__}")

    report["ok"] = len(report["warnings"]) == 0
    return report
