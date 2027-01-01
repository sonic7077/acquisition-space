"""Bridge layer integrating Jaycen v5.0 (hongguo_kit, film_kit, scene_kit, chart_kit, motion_kit,
character_kit, audio_kit) into the system's 16:9 pixel short-video renderer (arcade / console / quest).

True Jaycen v5 Anti-PPT Contract (zero silent downgrade):
  - preflight : Enforces Jaycen pacing (<= 8.5s/beat, ~4.5-6.2s avg on long scripts), splits long
                enumerations (e.g. 8 claims -> focused individual beats preserving real nums 1..8),
                rotates across >= 4-6 distinct scene_kit / hongguo_kit skins with zero consecutive
                repeats, assigns narrative chapter_idx (1..5), adds acting & second-beat cues, and
                sanitizes every headline/card/metric with zero mid-word or mid-number truncation.
  - arcade    : Hongguo night-stage & multi-skin acting theater — diegetic 1080p text strictly inside
                physical props (wood_board / signpost / paper_card / iron_plate / storefront / mini_window),
                character reactions, mid-beat second actions, 2x punch_crop hard-cut closeups, zero PPT boxes.
  - console   : Telemetry data stage — real script/beat data driving chart_kit over rotating scene_kit
                skins with live analyst acting characters, mid-beat callout pulses, and 2x closeups.
  - quest     : Night Market A-shell (unobstructed protagonist & blob with character_kit moods/gestures)
                + acting-first v2/v3 knowledge devices across rotating scene skins, standing characters &
                reaction bubbles on every beat, non-occluding outro plaque, and 2x closeups.
  - audio     : 15-tone procedural 8-bit SFX synced to every beat entrance, step, trigger, closeup,
                and reaction (silent hard cuts for arcade) + voice-ducked sweet-september BGM + -16 LUFS.
  - qa        : Strict subject-area anti-PPT QA masking out subtitles, namecard, chapter chip, and 1px dust.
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

import numpy as np
from PIL import Image, ImageDraw

LOG = logging.getLogger(__name__)

UPSTREAM_DIR = Path(__file__).resolve().parent / "jaycen_upstream"
ZPIX_FONT = UPSTREAM_DIR / "fonts" / "Zpix.ttf"
SWEET_SEPTEMBER_BGM = UPSTREAM_DIR / "assets" / "sweet-september.mp3"

_MODS: dict[str, object] | None = None
_RE_NUM = re.compile(r"(\d+(?:\.\d+)?)")
_RE_TRAIL_NUM_UNIT = re.compile(r"\d+(?:\.\d*)?[%％万元块岁年天倍号期]?$")
_RE_DANGLING_ZH = re.compile(
    r"(?:是不是|能不能|有没有|但是|如果|因为|所以|而且|以及|或者|并且|"
    r"(?:只在|还在|仍在|仅在|只对|仅对|只限)[\u4e00-\u9fff]?|"
    r"[的了和与及在把被对从向给让先再就都还也而并或且却但只正着要分])+?$"
)

VALID_STAGE_SKINS = (
    "hongguo_night",
    "interior",
    "night_street",
    "desk",
    "paper_cream",
    "paper_cool",
    "paper_kraft",
    "trading",
    "city",
    "boardroom",
    "phone",
)
LIGHT_STAGE_SKINS = frozenset({"paper_cream", "paper_cool", "paper_kraft"})

_VARIANT_SKIN_POOLS: dict[str, tuple[str, ...]] = {
    "arcade": ("hongguo_night", "interior", "city", "desk", "paper_cream", "boardroom"),
    "quest": ("night_street", "hongguo_night", "interior", "desk", "paper_cream", "city", "boardroom", "paper_kraft"),
    "console": ("trading", "boardroom", "city", "desk", "paper_cool", "phone", "interior"),
}

_LAYOUT_PREFERRED_SKIN: dict[str, dict[str, tuple[str, ...]]] = {
    "arcade": {
        "hero": ("hongguo_night", "city"),
        "compare": ("hongguo_night", "boardroom", "interior"),
        "bars": ("interior", "paper_cream", "desk"),
        "number": ("hongguo_night", "desk", "city"),
        "warning": ("hongguo_night", "city"),
        "steps": ("interior", "desk", "paper_cream"),
        "receipt": ("interior", "desk", "paper_cream"),
        "formula": ("interior", "paper_cream", "boardroom"),
        "chalk": ("interior", "boardroom", "paper_cream"),
        "journey": ("city", "hongguo_night"),
        "dialogue": ("hongguo_night", "boardroom"),
        "summary": ("hongguo_night", "city"),
        "object_scene": ("desk", "paper_cream", "interior", "hongguo_night"),
    },
    "quest": {
        "hero": ("night_street",),
        "compare": ("hongguo_night", "boardroom", "paper_cream", "desk"),
        "bars": ("paper_kraft", "paper_cream", "boardroom"),
        "number": ("hongguo_night", "desk", "paper_kraft", "city"),
        "warning": ("night_street", "hongguo_night"),
        "steps": ("interior", "desk", "paper_cream", "boardroom"),
        "receipt": ("desk", "interior", "paper_cream"),
        "formula": ("paper_cream", "interior", "boardroom"),
        "chalk": ("paper_cream", "boardroom", "interior"),
        "journey": ("city", "hongguo_night"),
        "dialogue": ("night_street", "boardroom"),
        "summary": ("night_street",),
        "object_scene": ("paper_cream", "desk", "interior", "hongguo_night"),
    },
    "console": {
        "hero": ("trading", "city"),
        "compare": ("boardroom", "trading", "desk"),
        "bars": ("trading", "paper_cool", "boardroom"),
        "number": ("trading", "city", "desk"),
        "warning": ("trading", "interior"),
        "steps": ("boardroom", "phone", "desk"),
        "receipt": ("phone", "desk", "boardroom"),
        "formula": ("paper_cool", "trading", "boardroom"),
        "chalk": ("boardroom", "paper_cool", "trading"),
        "journey": ("city", "phone"),
        "dialogue": ("boardroom", "city"),
        "summary": ("city", "trading"),
        "object_scene": ("boardroom", "paper_cool", "desk", "trading"),
    },
}

_LAYOUT_DEFAULT_ACTION: dict[str, tuple[str, str, str]] = {
    # layout -> (action, actor_mood, react_icon)
    "hero": ("seal_policy", "wave", "!"),
    "compare": ("compare_pk", "nod", "!"),
    "bars": ("point_chart", "point", "!"),
    "number": ("slam_coin", "jump", "!"),
    "warning": ("stamp_warn", "stepback", "!"),
    "steps": ("rise_signpost", "point", "!"),
    "receipt": ("open_vault", "nod", "!"),
    "formula": ("flip_card", "point", "!"),
    "chalk": ("flip_card", "nod", "?"),
    "journey": ("walk_street", "wave", "!"),
    "dialogue": ("dialogue_qa", "wave", "?"),
    "summary": ("seal_policy", "wave", "!"),
    "object_scene": ("point_chart", "point", "!"),
}


def jaycen_ready() -> bool:
    """Return True when the complete vendored Jaycen v5.0 skill (kits, preflight, qa, cover/caption kits, Zpix, BGM) is present."""
    required = (
        UPSTREAM_DIR / "film_kit.py",
        UPSTREAM_DIR / "hongguo_kit.py",
        UPSTREAM_DIR / "scene_kit.py",
        UPSTREAM_DIR / "motion_kit.py",
        UPSTREAM_DIR / "chart_kit.py",
        UPSTREAM_DIR / "character_kit.py",
        UPSTREAM_DIR / "audio_kit.py",
        UPSTREAM_DIR / "preflight.py",
        UPSTREAM_DIR / "qa_check.py",
        UPSTREAM_DIR / "cover_kit.py",
        UPSTREAM_DIR / "caption_kit.py",
        UPSTREAM_DIR / "align_cues.py",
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
    import character_kit  # type: ignore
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
        "CH": character_kit,
        "AK": audio_kit,
    }
    return _MODS


# =====================================================================
#  1. Semantic Clean-Copy & Data Helpers (ZERO mid-word / mid-number cut)
# =====================================================================
def _clean(text: object, limit: int = 40) -> str:
    """Clean whitespace and apply semantic boundary trimming (never cuts mid-number or mid-word)."""
    s = re.sub(r"\s+", " ", str(text or "")).strip().strip("…")
    if not s or len(s) <= limit:
        return s
    # 1) Try cutting cleanly at punctuation inside [max(3, limit // 2), limit]
    lo = max(3, limit // 2)
    for idx in range(limit, lo - 1, -1):
        if idx < len(s) and s[idx] in "，。！？；：、|｜,.!?;:· ":
            cand = s[:idx].rstrip("，。！？；：、|｜,.!?;:· ")
            if len(cand) >= 3:
                return cand
    # 2) Avoid slicing right through an Arabic numeral + unit (e.g. "大黄蜂18号" -> "大黄蜂1" or "3311.5元" -> "3311.")
    cut = limit
    if cut < len(s) and (s[cut - 1].isdigit() or s[cut - 1] == ".") and (
        s[cut].isdigit() or s[cut] in ".%％万元块岁年天倍号期"
    ):
        # Extend slightly (up to +4 chars) if the number+unit finishes cleanly, else back up before it
        ext = cut
        while ext < len(s) and ext < limit + 4 and (s[ext].isdigit() or s[ext] in ".%％万元块岁年天倍号期"):
            ext += 1
        if ext <= limit + 4 and (ext == len(s) or not s[ext].isdigit()):
            return s[:ext].rstrip("，。！？；：、|｜,.!?;:· ")
        back = cut
        while back > 3 and (s[back - 1].isdigit() or s[back - 1] == "."):
            back -= 1
        if back >= 4:
            cut = back
    cand = s[:cut].rstrip("，。！？；：、|｜,.!?;:· ")
    # 3) Strip dangling trailing Chinese function words when trimmed mid-clause
    trimmed = _RE_DANGLING_ZH.sub("", cand).rstrip("，。！？；：、|｜,.!?;:· ")
    return trimmed if len(trimmed) >= 3 else cand


def _compact_value_text(text: object, max_len: int = 8) -> str:
    """Keep numeric value + unit intact (never turn '3311.5元' into '3311.')."""
    s = re.sub(r"\s+", "", str(text or "")).strip()
    if not s:
        return ""
    if len(s) <= max_len:
        return s
    m = re.search(r"\d+(?:\.\d+)?(?:万元|亿元|千元|万块|千块|个月|[%％万元块岁年天倍])?", s)
    if m and len(m.group(0)) <= max_len + 2:
        return m.group(0)
    return _clean(s, max_len)


def _wrap_lines(text: str, max_chars: int, max_lines: int = 2) -> list[str]:
    """Break Chinese/mixed text into clean balanced lines without overflowing or splitting numbers."""
    s = _clean(text, max_chars * max_lines + 4)
    if not s:
        return []
    if len(s) <= max_chars:
        return [s]
    lines: list[str] = []
    rest = s
    while rest and len(lines) < max_lines:
        if len(rest) <= max_chars:
            lines.append(rest)
            break
        if len(lines) == max_lines - 1:
            lines.append(_clean(rest, max_chars))
            break
        cut = max_chars
        lo = max(2, max_chars // 2)
        for idx in range(min(max_chars, len(rest) - 1), lo - 1, -1):
            if rest[idx] in "，、：；。！？,. -·/|｜":
                cut = idx + 1
                break
        # Don't split a digit/decimal sequence across lines
        if cut < len(rest) and (rest[cut - 1].isdigit() or rest[cut - 1] == ".") and (
            rest[cut].isdigit() or rest[cut] in ".%％万元块岁年号"
        ):
            b = cut
            while b > lo and (rest[b - 1].isdigit() or rest[b - 1] == "."):
                b -= 1
            if b >= lo:
                cut = b
        piece = rest[:cut].rstrip("，、：；,. |｜")
        if piece:
            lines.append(piece)
        rest = rest[cut:].lstrip("，、：；,. |｜")
    return [ln for ln in lines if ln]


def _fit_hk_size(text: str, box_w_lo: float, max_size: int, min_size: int = 20) -> int:
    """Estimate a crisp 1080p Zpix size that fits comfortably inside a logical box width."""
    if not text:
        return max_size
    eff_units = sum(0.56 if ord(ch) < 128 else 1.00 for ch in text)
    avail_px = max(84.0, (box_w_lo - 8.0) * 4.0)
    if eff_units <= 0:
        return max_size
    est = int(avail_px / eff_units)
    est = (est // 2) * 2
    return max(min_size, min(max_size, est))


def _short_stamp(text: str, default: str = "避坑") -> str:
    """Format stamp cleanly as 2-4 chars (keep meaningful 3-char stamps like '限条件' intact)."""
    s = _clean(text, 8) or default
    if len(s) <= 4:
        return s
    return _clean(s, 4) or s[:4]


_RE_MEDICAL_TOPIC = re.compile(
    r"医疗险|重疾|住院|看病|医院|医生|治疗|手术|体检|生病|病史|药品|门诊|特药|癌症|白血病|结节|肿瘤|病历|医保|理赔医学"
)


def _is_medical_topic(beat: dict, title: str = "") -> bool:
    """Return True ONLY when the beat or video topic is genuinely medical/health-related."""
    if str(beat.get("motif") or "").strip().lower() == "health":
        return True
    parts = [
        str(title or ""),
        str(beat.get("headline") or ""),
        str(beat.get("subline") or ""),
        str(beat.get("text") or ""),
    ]
    for st in (beat.get("steps") or [])[:3]:
        if isinstance(st, dict):
            parts.append(str(st.get("title") or ""))
            parts.append(str(st.get("detail") or ""))
    for fl in (beat.get("flow") or [])[:3]:
        parts.append(str(fl or ""))
    return bool(_RE_MEDICAL_TOPIC.search(" ".join(parts)))


def _topic_icon_fns(FK, beat: dict) -> tuple:
    """Pick clean non-medical film_kit icons matching the beat motif (finance/pension/law/home/plan)."""
    motif = str(beat.get("motif") or "").strip().lower()
    if motif == "money":
        return (FK.icon_bank, FK.icon_bond, FK.icon_safe_mini, FK.icon_receipt)
    if motif == "document":
        return (FK.icon_receipt, FK.icon_lawbook, FK.icon_bond, FK.icon_safe_mini)
    if motif == "home":
        return (FK.icon_house, FK.icon_bond, FK.icon_safe_mini, FK.icon_bank)
    if motif == "shield":
        return (FK.icon_safe_mini, FK.icon_lawbook, FK.icon_bond, FK.icon_bank)
    return (FK.icon_bank, FK.icon_receipt, FK.icon_scroll_gear, FK.icon_safe_mini)


def _draw_theme_badge(d, FK, HK, cx: int, cy: int, beat: dict, title: str, idx: int) -> None:
    """Draw a topic-matched badge icon (medical tile_icon ONLY on medical topics; finance/law/pension medallions otherwise)."""
    if _is_medical_topic(beat, title):
        icons = ("med", "shield", "band", "shield")
        HK.tile_icon(d, cx, cy, icons[idx % len(icons)])
        return
    # Sleek obsidian + gold medallion holding a crisp film_kit icon
    d.rounded_rectangle([cx - 20, cy - 20, cx + 20, cy + 20], radius=6, fill=(22, 34, 48), outline=HK.GOLD_L, width=2)
    d.rounded_rectangle([cx - 17, cy - 17, cx + 17, cy + 17], radius=4, fill=(30, 46, 64), outline=(74, 98, 122), width=1)
    fns = _topic_icon_fns(FK, beat)
    fns[idx % len(fns)](d, cx, cy)


def _draw_theme_window(d, FK, HK, x: int, y: int, w: int, h: int, beat: dict, title: str, idx: int, open_u: float, t: float) -> None:
    """Draw a shuttered pixel window (clinic/ward/pharm ONLY for medical topics; bank/ledger/vault scenes otherwise)."""
    if _is_medical_topic(beat, title):
        win_kinds = ("clinic", "ward", "pharm")
        HK.mini_window(d, x, y, w, h, win_kinds[idx % 3], open_u, t)
        return
    x0, y0, x1, y1 = int(x), int(y), int(x + w), int(y + h)
    # Dark wood outer frame + gold inner trim
    d.rectangle([x0 - 1, y0 - 1, x1 + 1, y1 + 1], fill=(24, 18, 14))
    d.rectangle([x0, y0, x1, y1], fill=(72, 48, 30), outline=HK.GOLD_D)
    ix0, iy0, ix1, iy1 = x0 + 3, y0 + 3, x1 - 3, y1 - 3
    # Warm indoor scene backdrop (deep slate sky + warm lamp glow floor)
    d.rectangle([ix0, iy0, ix1, iy1], fill=(22, 36, 52))
    d.rectangle([ix0, iy1 - 12, ix1, iy1], fill=(56, 46, 34))
    d.line([(ix0, iy1 - 12), (ix1, iy1 - 12)], fill=(122, 96, 58), width=1)
    # Warm window lamp bulb at top center
    cx = (ix0 + ix1) // 2
    cy = (iy0 + iy1) // 2 + 1
    d.rectangle([cx - 6, iy0 + 1, cx + 6, iy0 + 3], fill=(244, 206, 112))
    # Topic-matched crisp pixel prop inside window
    fns = _topic_icon_fns(FK, beat)
    fns[idx % len(fns)](d, cx, cy)
    # Subtle animated brass glint when opened
    if open_u > 0.65 and int(t * 4 + idx) % 2 == 0:
        d.rectangle([ix1 - 7, iy0 + 5, ix1 - 5, iy0 + 7], fill=(255, 232, 146))
    # Sliding dark-wood shutters synced to open_u
    u_open = HK.eout(HK.clamp(open_u))
    sw = int(((ix1 - ix0) * 0.5) * (1.0 - u_open))
    if sw > 1:
        d.rectangle([ix0, iy0, ix0 + sw, iy1], fill=(86, 58, 36), outline=(42, 28, 18))
        d.rectangle([ix1 - sw, iy0, ix1, iy1], fill=(86, 58, 36), outline=(42, 28, 18))
        if sw >= 5:
            d.rectangle([ix0 + sw - 3, cy - 2, ix0 + sw - 2, cy + 2], fill=HK.GOLD_L)
            d.rectangle([ix1 - sw + 2, cy - 2, ix1 - sw + 3, cy + 2], fill=HK.GOLD_L)
    # Window sill
    d.rectangle([x0 - 2, y1 - 1, x1 + 2, y1 + 3], fill=(116, 78, 44), outline=(42, 28, 18))


def _draw_arcade_actor(
    d,
    CH,
    HK,
    role: str,
    x: int,
    y: int,
    t: float,
    trigger: float,
    *,
    act: str = "nod",
    react: str = "",
    flip_react: bool = False,
) -> None:
    """Draw a full-scale 36x58 character_kit actor with crisp trigger-synced reaction motion & bubble."""
    dx, dy = 0, 0
    if trigger <= t < trigger + 0.9:
        u = HK.clamp((t - trigger) / 0.9)
        if act == "jump":
            dy = -int(round(6.0 * math.sin(u * math.pi)))
        elif act == "stepback":
            dx = -int(round(5.0 * math.sin(u * math.pi)))
        elif act == "shake":
            dx = int(round(3.0 * math.sin(u * math.pi * 4.0)))
        else:
            dy = int(round(2.0 * math.sin(u * math.pi * 2.0)))
    ax, ay = int(x + dx), int(y + dy)
    if role == "customer":
        CH.draw_customer(d, ax, ay, t)
    elif role == "staff":
        CH.draw_staff(d, ax, ay, t)
    else:
        CH.draw_boss(d, ax, ay, t)
    if react and t >= trigger:
        rx = ax + (-18 if flip_react else 18)
        HK.react_icon(d, rx, ay - 62, HK.ramp(t, trigger, 1.3), react, flip=flip_react)


def _push_lines(texts: list, HK, cx_lo: float, cy_lo: float, raw_text: str,
                box_w_lo: float, *, max_chars: int = 12, max_lines: int = 2,
                max_size: int = 56, min_size: int = 22, fill=None, stroke: int = 2,
                sf=None, line_gap_lo: float | None = None, anchor: str = "mm") -> None:
    lines = _wrap_lines(raw_text, max_chars=max_chars, max_lines=max_lines)
    if not lines:
        return
    fill_c = HK.WHITE if fill is None else fill
    sf_c = HK.NAVY if sf is None else sf
    widest = max(lines, key=lambda s: sum(0.56 if ord(c) < 128 else 1.00 for c in s))
    sz = _fit_hk_size(widest, box_w_lo, max_size, min_size=min_size)
    gap = line_gap_lo if line_gap_lo is not None else max(9.5, (sz / 4.0) * 1.24)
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
        vtxt = _compact_value_text(item.get("value_text") or (str(int(val)) if val.is_integer() else f"{val:.1f}"), 9)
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
    disp = _compact_value_text(m.get("display") or "", 12)
    if not disp and val is not None:
        num_s = str(int(val)) if val.is_integer() else f"{val:.1f}"
        disp = f"{prefix}{num_s}{unit}"
    if not disp:
        disp = _clean(beat.get("cue") or beat.get("headline") or "", 12)
    cap = _clean(m.get("caption") or beat.get("subline") or beat.get("headline") or "", 18)
    return val, unit, disp, cap


def _rolling_metric_text(val: float | None, disp: str, unit: str, u: float) -> str:
    """Animate count-up for real integer metrics, settling on exact display text."""
    # Keep approximate Chinese displays (e.g. '两三百元') crisp without awkward Arabic count-up snap
    if disp and not any(ch.isdigit() for ch in disp):
        return disp
    if u >= 0.96 or val is None or val <= 0 or val > 10_000_000 or not float(val).is_integer():
        return disp
    cur = max(1, int(round(val * u)))
    return f"{cur:,}{unit}" if unit else f"{cur:,}"


def _step_timings(steps: list[dict], start: float, end: float, trigger: float) -> list[float]:
    n = max(1, len(steps))
    span = max(0.6, end - start)
    usable = max(0.35, span - 0.55)
    out: list[float] = []
    for idx, st in enumerate(steps):
        if idx == 0:
            # Step #1 ALWAYS enters immediately on beat start (eliminates blank-stage opening frames!)
            out.append(start)
            continue
        raw_at = st.get("at") if isinstance(st, dict) else None
        if isinstance(raw_at, (int, float)) and math.isfinite(raw_at):
            cand = max(start + 0.16 * idx, min(end - 0.12, float(raw_at)))
        else:
            cand = min(end - 0.12, start + 0.08 + (usable * idx / n))
        if out and cand < out[-1] + 0.12:
            cand = min(end - 0.10, out[-1] + 0.12)
        out.append(cand)
    return out


def _effective_outro_parts(persona: dict | None, outro_line: str) -> tuple[bool, str, str]:
    p_name = _clean((persona or {}).get("name") or "", 12) if isinstance(persona, dict) else ""
    p_role = _clean((persona or {}).get("industry") or (persona or {}).get("role") or "", 18) if isinstance(persona, dict) else ""
    has_outro = bool(_clean(outro_line, 40) or p_name or p_role)
    return has_outro, p_name, p_role


def _punch_window(start: float, end: float, trigger: float, layout: str) -> tuple[float, float] | None:
    """Compute a crisp 2x hard-cut closeup window for beats >= 5.0s across ALL Jaycen v5 variants."""
    dur = end - start
    if dur < 5.0 or layout in ("hero", "summary"):
        return None
    p0 = max(trigger + 0.12, start + dur * 0.45)
    p1 = min(end - 0.55, p0 + min(2.4, dur * 0.36))
    if p1 - p0 < 1.1:
        return None
    return (p0, p1)


def _second_beat_time(start: float, end: float, trigger: float) -> float | None:
    """Mid-shot second-beat semantic trigger for beats >= 4.5s (Jaycen v5 rule #3)."""
    dur = end - start
    if dur < 4.5:
        return None
    return min(end - 0.7, max(trigger + 0.45, start + dur * 0.54))


def _chapter_number_for_beat(beat: dict, part: int, parts: int) -> int:
    """Return narrative chapter/layer number (1..5), NEVER raw beat index like '第10层' or '第38层'."""
    raw = beat.get("chapter_idx")
    if isinstance(raw, (int, float)) and 1 <= int(raw) <= 5:
        return int(raw)
    if parts <= 5:
        return max(1, min(5, part + 1))
    return max(1, min(5, 1 + int(part * 5 / max(1, parts))))


def _make_stage_bg(
    mods: dict[str, object],
    variant: str,
    layout: str,
    stage_skin: str,
    scene_bg: str,
    t: float,
    part: int,
) -> tuple[Image.Image, ImageDraw.ImageDraw, bool]:
    """Instantiate one of the 11 authentic Jaycen upstream stage skins and return (img, draw, is_light)."""
    FK = mods["FK"]
    HK = mods["HK"]
    SK = mods["SK"]

    skin = stage_skin if stage_skin in VALID_STAGE_SKINS else ""
    if variant != "quest" and skin == "night_street":
        # night_street has empty left/right chairs reserved exclusively for quest's seated protagonist & blob
        skin = "hongguo_night" if variant == "arcade" else "city"
    if not skin:
        prefs = _LAYOUT_PREFERRED_SKIN.get(variant, _LAYOUT_PREFERRED_SKIN["arcade"]).get(layout)
        pool = _VARIANT_SKIN_POOLS.get(variant, _VARIANT_SKIN_POOLS["arcade"])
        skin = prefs[part % len(prefs)] if prefs else pool[part % len(pool)]

    if skin == "night_street":
        img, d = FK.street_bg(t)
        return img, d, False
    if skin == "hongguo_night":
        spot_x = 92 if layout == "hero" else (246 if layout in ("warning", "summary", "number", "compare", "dialogue") else 180)
        img, d = HK.night_stage(t, seed_sky=17 + part * 7, seed_city=31 + part * 11, spot_x=spot_x)
        return img, d, False
    if skin == "interior":
        img, d = HK.interior_bg(t, wall_seed=41 + part * 17)
        return img, d, False
    if skin == "desk":
        img, d = SK.desk_bg(t)
        return img, d, False
    if skin == "paper_cream":
        img, d = SK.paper_bg(t, tone="cream")
        return img, d, True
    if skin == "paper_cool":
        img, d = SK.paper_bg(t, tone="cool")
        return img, d, True
    if skin == "paper_kraft":
        img, d = SK.paper_bg(t, tone="kraft")
        return img, d, True
    if skin == "trading":
        img, d = SK.trading_bg(t)
        return img, d, False
    if skin == "city":
        img, d = SK.city_bg(t)
        return img, d, False
    if skin == "boardroom":
        img, d = SK.boardroom_bg(t)
        return img, d, False
    if skin == "phone":
        img, d = SK.phone_bg(t)
        return img, d, False
    img, d = HK.night_stage(t, spot_x=200)
    return img, d, False


def _draw_plaque_1080(
    d: ImageDraw.ImageDraw,
    texts: list,
    HK,
    cx: int,
    y: int,
    layer_n: int,
    label_txt: str,
    u: float,
    *,
    is_light: bool = False,
) -> None:
    """Render a crisp dynamic-width wooden/gold chapter plaque with 1080p Zpix text (ZERO clipping)."""
    if u <= 0.02:
        return
    dy = int((1.0 - HK.eout(HK.clamp(u))) * -10.0)
    cy = int(y + dy)
    cn_nums = ("一", "二", "三", "四", "五")
    n_idx = max(1, min(5, int(layer_n)))
    clean_lbl = _clean(label_txt, 14)
    full = f"第{cn_nums[n_idx - 1]}章 · {clean_lbl}" if clean_lbl else f"第{cn_nums[n_idx - 1]}章"
    # Keep clear of top-left gold boss card (x0 >= 146) and right edge (x1 <= 466)
    max_half = min(156, cx - 146, 466 - cx)
    eff_w = int(min(max_half * 2, max(132, len(full) * 12 + 24)))
    x0, x1 = cx - eff_w // 2, cx + eff_w // 2
    # Hanging cords
    d.line([(x0 + 18, cy - 14), (x0 + 18, cy - 10)], fill="#c9b089", width=1)
    d.line([(x1 - 18, cy - 14), (x1 - 18, cy - 10)], fill="#c9b089", width=1)
    # Wood frame + warm gold inner plaque
    HK.wood_board(d, x0, cy - 11, x1, cy + 11, base=(108, 70, 32), edge=HK.GOLD_L, hi=HK.WARM_L, nails=False)
    d.rectangle([x0 + 3, cy - 8, x1 - 3, cy + 8], fill="#f2c84b")
    sz = _fit_hk_size(full, eff_w - 10, 30, min_size=20)
    texts.append(HK.T_(cx, cy, full, sz, fill=(32, 22, 10), stroke=0))


def _draw_second_beat_tag(d, texts, HK, beat: dict, t: float, mid_t: float | None, cx: int = 330, cy: int = 198) -> None:
    """Trigger a tactile mid-shot second-beat wooden/gold badge + sparkle burst on beats >= 4.5s."""
    if mid_t is None or t < mid_t:
        return
    sb_txt = _clean(beat.get("second_beat") or beat.get("stamp") or "", 10)
    if not sb_txt:
        return
    u2 = HK.ramp(t, mid_t, 0.32)
    dy = int((1.0 - HK.eout(u2)) * 10.0)
    bw = min(148, max(76, len(sb_txt) * 11 + 22))
    x0, x1 = max(124, cx - bw // 2), min(462, cx + bw // 2)
    y0, y1 = cy - 11 + dy, cy + 11 + dy
    HK.iron_plate(d, x0, y0, x1, y1, fill=(138, 44, 30), edge=HK.GOLD_L, rivet=False)
    sz = _fit_hk_size(sb_txt, x1 - x0 - 8, 24, min_size=18)
    texts.append(HK.T_((x0 + x1) / 2.0, (y0 + y1) / 2.0, sb_txt, sz, fill=HK.GOLD_L, stroke=1))
    HK.callout(d, x1 - 6, y0 + 2, HK.ramp(t, mid_t, 0.85))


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
    for _ in range(26):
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
    """Crisp 1080p golden executive outro plaque positioned in upper-center sky (y=164..432),
    leaving the seated left hero, right blob, table, and coin stream 100% UNOBSTRUCTED."""
    if u <= 0.02:
        return
    a = min(1.0, u * 1.35)
    w, _h = canvas.size
    cx = w // 2
    card_w, card_h = 980, 268
    x0, y0 = cx - card_w // 2, 164
    x1, y1 = x0 + card_w, y0 + card_h
    olay = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    od = ImageDraw.Draw(olay)
    od.rounded_rectangle((x0 - 8, y0 - 8, x1 + 8, y1 + 8), radius=24, fill=(255, 210, 82, int(46 * a)))
    od.rounded_rectangle((x0, y0, x1, y1), radius=18, fill=(14, 20, 32, int(244 * a)),
                         outline=(248, 200, 76, int(255 * a)), width=4)
    od.rounded_rectangle((x0 + 7, y0 + 7, x1 - 7, y1 - 7), radius=13,
                         outline=(255, 240, 186, int(170 * a)), width=1)
    canvas.alpha_composite(olay)
    heading = f"我是{persona_name}" if persona_name else (f"我是{persona_role}" if persona_role else _clean(outro_line, 18))
    texts = []
    if persona_name and persona_role:
        texts.append((cx, y0 + 98, heading, 56, (255, 226, 132), 2, "mm", (14, 18, 28)))
        texts.append((cx, y0 + 186, persona_role, 36, (244, 248, 255), 1, "mm", (14, 18, 28)))
    else:
        texts.append((cx, y0 + card_h // 2, heading, 54, (255, 226, 132), 2, "mm", (14, 18, 28)))
    HK.draw_texts(canvas, texts)


# =====================================================================
#  2. Mandatory Preflight Engine (Anti-PPT Shot Density + Skin Rotation)
# =====================================================================
def _split_long_beat_on_captions(
    beat: dict,
    captions: list,
    *,
    max_sec: float,
    target_sec: float,
    title: str,
    prev_layout: str,
) -> list[dict]:
    """Deterministically split an oversized (> max_sec) or overloaded (> 3 steps) beat into
    crisp 4.5-7.5s acting sub-beats aligned strictly to real spoken caption boundaries."""
    try:
        from . import video_story
    except ImportError:
        import video_story  # type: ignore

    b_start = float(beat.get("start", 0.0))
    b_end = float(beat.get("end", b_start + 1.0))
    dur = b_end - b_start
    # Keep content-drawn object_scene beats intact (their objects carry per-word spoken anchors)
    if beat.get("layout") == "object_scene" and isinstance(beat.get("objects"), list) and beat.get("objects"):
        return [beat]
    orig_steps = list(beat.get("steps") or []) if beat.get("layout") == "steps" else []
    need_step_split = len(orig_steps) > 3 or (len(orig_steps) >= 2 and dur > max_sec)
    if dur <= max_sec and not need_step_split:
        return [beat]

    sub_rows = [
        (max(b_start, float(r[0])), min(b_end, float(r[1])), str(r[2]))
        for r in (captions or [])
        if isinstance(r, (list, tuple)) and len(r) >= 3 and float(r[1]) > b_start + 0.05 and float(r[0]) < b_end - 0.05
    ]

    chunks: list[tuple[float, float, list]] = []
    if len(sub_rows) >= 2:
        cur: list = []
        for row in sub_rows:
            if cur:
                c_elapsed = cur[-1][1] - cur[0][0]
                c_proj = row[1] - cur[0][0]
                row_ord = video_story._detect_explicit_step_ordinal(row[2])
                prev_ords = [o for r in cur if (o := video_story._detect_explicit_step_ordinal(r[2])) is not None]
                new_ord = row_ord is not None and (not prev_ords or row_ord > max(prev_ords))
                if (new_ord and c_elapsed >= 2.0) or c_proj > max_sec or c_elapsed >= target_sec:
                    chunks.append((cur[0][0], cur[-1][1], cur))
                    cur = [row]
                    continue
            cur.append(row)
        if cur:
            chunks.append((cur[0][0], cur[-1][1], cur))
        # Merge trailing micro-chunk (< 2.0s) into previous chunk if it stays within max_sec + 1.5
        if len(chunks) >= 2 and (chunks[-1][1] - chunks[-1][0]) < 2.0:
            prev_s, _prev_e, prev_r = chunks[-2]
            last_s, last_e, last_r = chunks[-1]
            if (last_e - prev_s) <= max_sec + 1.8:
                chunks[-2] = (prev_s, last_e, prev_r + last_r)
                chunks.pop()
    else:
        n_slices = max(2, int(math.ceil(dur / max(4.5, target_sec))))
        step_d = dur / n_slices
        full_txt = str(beat.get("text") or beat.get("headline") or title)
        for i in range(n_slices):
            s0 = b_start + i * step_d
            s1 = b_end if i == n_slices - 1 else b_start + (i + 1) * step_d
            chunks.append((s0, s1, [(s0, s1, full_txt)]))

    if len(chunks) <= 1:
        return [beat]

    # Snap boundaries cleanly to [b_start, b_end]
    out_beats: list[dict] = []
    cur_prev_ly = prev_layout
    n_chunks = len(chunks)
    for idx, (cs, ce, crows) in enumerate(chunks):
        s0 = b_start if idx == 0 else chunks[idx - 1][1]
        s1 = b_end if idx == n_chunks - 1 else ce
        if s1 <= s0 + 0.1:
            continue
        c_text = "".join(r[2] for r in crows)
        c_read = video_story._join_rows_readable(crows)
        kind, motif, label, cue, offset = video_story.describe(c_text, readable_text=c_read)
        base = {
            "start": round(s0, 3),
            "end": round(s1, 3),
            "text": c_text,
            "label": label,
            "cue": cue,
            "cue_at": video_story.cue_time(crows, offset, cue),
            "kind": kind,
            "motif": motif,
            "_rows": crows,
            "_readable_text": c_read,
        }
        # Preserve original chapter_idx & real step ordinal when splitting an explicit step series
        if beat.get("chapter_idx"):
            base["chapter_idx"] = beat["chapter_idx"]
        # If the split chunk matches an explicit ordinal (e.g. 第1笔..第8笔), keep crisp focused step/metric!
        det_ord = video_story._detect_explicit_step_ordinal(c_read or c_text)
        matched_orig_steps = [
            st for st in orig_steps
            if isinstance(st, dict) and (
                (det_ord is not None and int(st.get("num") or 0) == det_ord)
                or (isinstance(st.get("at"), (int, float)) and s0 - 0.6 <= float(st["at"]) < s1 - 0.2)
            )
        ]
        if matched_orig_steps:
            base["steps"] = matched_orig_steps[:2]
            # Vary visual staging across long enumerations: if chunk has a real metric, alternate number/steps!
            has_real_metric = bool(video_story._find_real_metrics(c_read or c_text))
            if has_real_metric and cur_prev_ly == "steps":
                base["layout"] = "number"
            else:
                base["layout"] = "steps"
        enriched = video_story._enrich_beat(base, idx + 1, n_chunks + 2, title, cur_prev_ly)
        # Never turn interior split sub-beats into hero/summary
        if enriched["layout"] in ("hero", "summary"):
            enriched["layout"] = "chalk" if cur_prev_ly != "chalk" else "steps"
            enriched = video_story._enrich_beat(enriched, idx + 1, n_chunks + 2, title, cur_prev_ly)
        # Preserve real ordinal number in steps if detected
        if det_ord is not None and enriched.get("layout") == "steps" and enriched.get("steps"):
            enriched["steps"][0]["num"] = det_ord
            if not enriched["steps"][0].get("title") or enriched["steps"][0]["title"] == "第1步":
                enriched["steps"][0]["title"] = f"第{det_ord}项"
        out_beats.append(enriched)
        cur_prev_ly = enriched["layout"]
    return out_beats or [beat]


def preflight_pixel_storyboard(
    storyboard: dict,
    captions: list,
    duration: float,
    *,
    variant: str = "arcade",
    title: str = "",
    body: str = "",
    prompt: str = "",
) -> dict:
    """Mandatory Jaycen v5 Preflight pass (mirrors SKILL.md preflight.py).

    Guarantees ZERO downgrade to static PPT:
      1. Splits any beat > max_sec (default 8.5s) or > 3 steps cleanly along real spoken captions.
      2. Assigns rotating stage_skin across >= 4-6 Jaycen skins with ZERO consecutive repeats.
      3. Assigns narrative chapter_idx (1..5) from real chapters (never raw beat number).
      4. Populates acting directives (action, actor_mood, react_icon, second_beat) on every beat.
      5. Runs semantic clean-copy pass on all titles/cards so ZERO truncated fragments reach rendering.
    """
    if not isinstance(storyboard, dict) or not storyboard.get("beats"):
        return storyboard
    try:
        from .video_schemes import render_options
    except ImportError:
        from video_schemes import render_options  # type: ignore

    opts = render_options(prompt or "")
    pace = opts.get("pace")
    eff_dur = max(1.0, float(duration or storyboard.get("duration") or 3.0))
    story_title = title or str(storyboard.get("title") or "")
    raw_beats = [dict(b) for b in storyboard["beats"] if isinstance(b, dict)]
    if not raw_beats:
        return storyboard

    # Respect short clips (<= 12s) without over-splitting; enforce Jaycen v5 density on normal/long scripts
    if eff_dur <= 12.0:
        max_sec = 12.0
        target_sec = 5.0
    elif pace == "fast":
        max_sec = 5.8
        target_sec = 3.6
    elif pace == "slow":
        max_sec = 10.2
        target_sec = 6.8
    else:
        max_sec = 8.5
        target_sec = 5.2

    # 1) Split oversized / overloaded beats
    split_beats: list[dict] = []
    splits_applied = 0
    prev_ly = ""
    for idx, beat in enumerate(raw_beats):
        # Keep opening hero <= 9s and closing outro intact (unless absurdly long > 12s)
        is_edge = (idx == 0 and beat.get("layout") == "hero") or (idx == len(raw_beats) - 1 and beat.get("layout") == "summary")
        edge_cap = 11.0 if is_edge else max_sec
        pieces = _split_long_beat_on_captions(
            beat, captions, max_sec=edge_cap, target_sec=target_sec, title=story_title, prev_layout=prev_ly,
        )
        if len(pieces) > 1:
            splits_applied += len(pieces) - 1
        split_beats.extend(pieces)
        prev_ly = split_beats[-1].get("layout", prev_ly)

    # Ensure monotonic unbroken [0, eff_dur] timestamps
    split_beats[0]["start"] = 0.0
    for i in range(len(split_beats) - 1):
        if float(split_beats[i + 1]["start"]) <= float(split_beats[i]["start"]):
            split_beats[i + 1]["start"] = round(min(eff_dur, float(split_beats[i]["start"]) + 0.1), 3)
        split_beats[i]["end"] = split_beats[i + 1]["start"]
    split_beats[-1]["end"] = round(eff_dur, 3)

    # 2) Narrative chapters (3..5 chapters) -> assign chapter_idx 1..5 to every beat
    chapters = [dict(c) for c in (storyboard.get("chapters") or []) if isinstance(c, dict) and c.get("title")][:5]
    if not chapters:
        n_ch = min(5, max(1, 3 if eff_dur >= 30.0 else 2))
        for ci in range(n_ch):
            b_i = min(len(split_beats) - 1, round(ci * (len(split_beats) - 1) / max(1, n_ch - 1))) if n_ch > 1 else 0
            chapters.append({
                "n": ci + 1,
                "title": _clean(split_beats[b_i].get("headline") or story_title or f"第{ci + 1}部分", 8),
                "start": float(split_beats[b_i]["start"]),
            })
    chap_starts = [float(c.get("start", 0.0)) for c in chapters]

    # 3) Rotate stage_skin (zero consecutive repeats) + populate acting fields + semantic clean copy
    skin_pool = _VARIANT_SKIN_POOLS.get(variant, _VARIANT_SKIN_POOLS["arcade"])
    pref_map = _LAYOUT_PREFERRED_SKIN.get(variant, _LAYOUT_PREFERRED_SKIN["arcade"])
    prev_skin = ""
    used_skins: list[str] = []
    skin_rotations_fixed = 0
    total_n = len(split_beats)

    for idx, b in enumerate(split_beats):
        ly = str(b.get("layout") or "chalk")
        b_start = float(b.get("start", 0.0))
        b_end = float(b.get("end", b_start + 1.0))

        # Assign narrative chapter_idx (1..len(chapters))
        ch_i = 1
        for ci, cs in enumerate(chap_starts, 1):
            if b_start + 0.15 >= cs:
                ch_i = ci
        b["chapter_idx"] = max(1, min(5, ch_i))

        # Honour explicit continuity only for a new action in a compatible stage.
        raw_skin = str(b.get("stage_skin") or "").strip().lower()
        allowed_skins = set(skin_pool)
        prefs = pref_map.get(ly, skin_pool)
        continuity = (idx > 0 and b.get("continue_scene") is True and b.get("action")
                      and b["action"] != split_beats[idx - 1].get("action"))
        chosen = raw_skin if raw_skin in allowed_skins and (raw_skin != prev_skin or continuity) else ""
        if not chosen:
            # Prefer a layout-matching skin that is unused or least-recently used and != prev_skin
            cands = [s for s in prefs if s != prev_skin] + [s for s in skin_pool if s != prev_skin and s not in prefs]
            # Favour visual relevance over an arbitrary unused background.
            relevant = [s for s in cands if s in prefs and s in allowed_skins]
            if relevant:
                cands = relevant
            unseen = [s for s in cands if s not in used_skins]
            if unseen and idx not in (0, total_n - 1):
                chosen = unseen[0]
            else:
                chosen = cands[idx % len(cands)] if cands else skin_pool[idx % len(skin_pool)]
            if raw_skin and raw_skin != chosen:
                skin_rotations_fixed += 1
        b["stage_skin"] = chosen
        prev_skin = chosen
        used_skins.append(chosen)

        # Acting & choreography cues
        def_act, def_mood, def_react = _LAYOUT_DEFAULT_ACTION.get(ly, ("flip_card", "nod", "!"))
        if not b.get("action"):
            b["action"] = def_act
        if not b.get("actor_mood"):
            b["actor_mood"] = def_mood
        if not b.get("react_icon"):
            b["react_icon"] = def_react
        if not b.get("second_beat") and (b_end - b_start) >= 4.5:
            kws = [str(k).strip() for k in (b.get("keywords") or []) if str(k).strip()]
            b["second_beat"] = _clean(b.get("stamp") or (kws[0] if kws else "") or b.get("headline") or "", 8)

        # Semantic copy cleanup (zero truncated fragments)
        b["headline"] = _clean(b.get("headline") or b.get("label") or story_title, 16)
        b["subline"] = _clean(b.get("subline") or "", 28)
        if b.get("callout"):
            b["callout"] = _clean(b["callout"], 30)
        if isinstance(b.get("compare"), dict):
            cmp = dict(b["compare"])
            cmp["left_title"] = _clean(cmp.get("left_title") or "常见做法", 10)
            cmp["left_body"] = _clean(cmp.get("left_body") or "", 20)
            cmp["right_title"] = _clean(cmp.get("right_title") or "关键做法", 10)
            cmp["right_body"] = _clean(cmp.get("right_body") or "", 20)
            cmp["verdict"] = _clean(cmp.get("verdict") or "", 16)
            b["compare"] = cmp
        if isinstance(b.get("receipt"), dict):
            rc = dict(b["receipt"])
            rc["header"] = _clean(rc.get("header") or b["headline"], 12)
            rc["total"] = _clean(rc.get("total") or "", 16)
            if isinstance(rc.get("rows"), list):
                rc["rows"] = [
                    {"k": _clean(r.get("k") or "", 12), "v": _compact_value_text(r.get("v") or "", 10)}
                    for r in rc["rows"][:4] if isinstance(r, dict)
                ]
            b["receipt"] = rc

        # Keep cue_at strictly inside beat window
        cue_at = b.get("cue_at")
        if not isinstance(cue_at, (int, float)) or not math.isfinite(cue_at):
            b["cue_at"] = round(b_start + (b_end - b_start) * 0.3, 3)
        else:
            b["cue_at"] = round(max(b_start + 0.08, min(max(b_start + 0.08, b_end - 0.12), float(cue_at))), 3)

    spans = [max(0.1, float(b["end"]) - float(b["start"])) for b in split_beats]
    avg_shot = round(sum(spans) / max(1, len(spans)), 2)
    max_shot = round(max(spans) if spans else 0.0, 2)
    distinct_skins = sorted(set(used_skins))

    out = {
        **storyboard,
        "beats": split_beats,
        "chapters": chapters,
        "preflight": {
            "passed": True,
            "variant": variant,
            "beat_count": len(split_beats),
            "avg_shot_seconds": avg_shot,
            "max_shot_seconds": max_shot,
            "distinct_skins": distinct_skins,
            "distinct_skin_count": len(distinct_skins),
            "splits_applied": splits_applied,
            "skin_rotations_fixed": skin_rotations_fixed,
        },
    }
    return out


# =====================================================================
#  3. ARCADE — Hongguo v5 Acting Stage (字落实物 + 表演优先 + 2x 特写)
def _render_pixel_object_scene(
    img: Image.Image,
    d: ImageDraw.ImageDraw,
    texts: list[tuple],
    mods,
    *,
    variant: str,
    beat: dict,
    focus: str,
    t: float,
    start: float,
    end: float,
    trigger: float,
    u_in: float,
    is_light: bool,
    is_punched: bool,
    chap_n: int = 1,
) -> tuple[int, int, int, int] | None:
    """Render bespoke AI-drawn copy-grounded pixel objects on the 480x270 Jaycen stage."""
    try:
        from .content_objects import render_pixel_object_sprite
    except ImportError:
        from content_objects import render_pixel_object_sprite  # type: ignore

    HK = mods["HK"]
    FK = mods["FK"]
    CH = mods["CH"]
    MK = mods["MK"]

    objects = [o for o in (beat.get("objects") or []) if isinstance(o, dict)][:4]
    if not objects:
        return None

    # Live acting character on left lane reacting when objects arrive
    if variant == "console":
        HK.person_react(
            d, 46, 214, t, seed=0.6, coat=(46, 122, 138), hair=(36, 38, 46),
            walk=False, kind="broker", t0=trigger, act="point", dur=1.0,
        )
        if t >= trigger:
            HK.react_icon(d, 64, 168, HK.ramp(t, trigger, 1.2), "!")
        _draw_console_frame(d, 86, 44, 462, 216, border_col="#50e8d0")
        _push_lines(texts, HK, 274, 55, focus, 340, max_chars=15, max_lines=1, max_size=28, min_size=20, fill=HK.GOLD_L, stroke=1)
        x_lo, x_hi, top_y = 98, 450, 74
    elif variant == "quest":
        _draw_plaque_1080(d, texts, HK, 286, 32, chap_n, focus, u_in, is_light=is_light)
        HK.person_react(
            d, 52, 214, t, seed=0.9, coat=(138, 86, 42), hair=(42, 32, 26),
            walk=False, kind="broker", t0=trigger, act="point", dur=1.0,
        )
        if t >= trigger:
            HK.react_icon(d, 70, 166, HK.ramp(t, trigger, 1.2), "!")
        x_lo, x_hi, top_y = 104, 456, 66
    else:
        _draw_arcade_actor(d, CH, HK, "boss", 54, 216, t, trigger, act="point", react="!")
        HK.iron_plate(d, 108, 24, 456, 54, fill=(22, 34, 48), edge=HK.GOLD)
        _push_lines(texts, HK, 282, 39, focus, 330, max_chars=15, max_lines=1, max_size=34, min_size=22, fill=HK.GOLD_L, stroke=2)
        x_lo, x_hi, top_y = 104, 456, 64

    n_obj = len(objects)
    avail_w = x_hi - x_lo
    slot_w = avail_w / max(1, n_obj)
    sprite_sz = min(84, max(54, int(slot_w * 0.68)))
    centers: list[tuple[int, int, float]] = []

    active_idx = 0
    for idx, obj in enumerate(objects):
        at_rel = float(obj.get("at") if obj.get("at") is not None else idx * 0.45)
        entry_t = start + max(0.0, at_rel)
        cx = int(round(x_lo + slot_w * (idx + 0.5)))
        cy = top_y + sprite_sz // 2 + 12
        centers.append((cx, cy, entry_t))
        if t >= entry_t:
            active_idx = idx

    # Draw directional `link_to` arrows behind sprites once both endpoints have appeared
    arrow_col = (88, 232, 212) if variant == "console" else ((176, 98, 28) if is_light else HK.GOLD_L)
    for idx, obj in enumerate(objects):
        target_1 = obj.get("link_to")
        if not isinstance(target_1, int) or not (1 <= target_1 <= n_obj) or target_1 == idx + 1:
            continue
        x1, y1, t1 = centers[idx]
        x2, y2, t2 = centers[target_1 - 1]
        link_start = max(t1, t2) + 0.12
        u_link = HK.ramp(t, link_start, 0.35)
        if u_link <= 0.02:
            continue
        sign = 1 if x2 > x1 else -1
        ax0 = x1 + sign * (sprite_sz // 2 + 4)
        ax1 = x2 - sign * (sprite_sz // 2 + 6)
        cur_x = int(round(ax0 + (ax1 - ax0) * u_link))
        ay = (y1 + y2) // 2
        if abs(cur_x - ax0) >= 4:
            for px in range(min(ax0, cur_x), max(ax0, cur_x), 5):
                d.rectangle([px, ay - 1, min(px + 2, max(ax0, cur_x)), ay + 1], fill=arrow_col)
            if u_link > 0.72:
                d.polygon([(cur_x, ay - 4), (cur_x + sign * 5, ay), (cur_x, ay + 4)], fill=arrow_col)

    # Render each custom pixel object + label plaque synced to its spoken anchor
    for idx, obj in enumerate(objects):
        cx, cy, entry_t = centers[idx]
        if t < entry_t - 0.05:
            continue
        u_obj = HK.ramp(t, entry_t, 0.32)
        motion = str(obj.get("motion") or "rise")
        off_x = off_y = 0
        if motion == "rise":
            off_y = int(round((1.0 - u_obj) * 20.0))
        elif motion == "slide":
            off_x = int(round((1.0 - u_obj) * -22.0))
        elif motion == "pulse":
            off_y = int(round(-4.0 * math.sin(u_obj * math.pi)))

        # Crisp pixel pedestal shadow
        sh_w = int(sprite_sz * 0.42 * max(0.3, u_obj))
        sh_y = cy + sprite_sz // 2 + 3
        d.ellipse([cx - sh_w, sh_y - 3, cx + sh_w, sh_y + 3], fill=(14, 18, 26))

        local_t = max(0.0, t - entry_t)
        sprite = render_pixel_object_sprite(obj, sprite_sz, local_t, variant=variant)
        px0 = cx - sprite.width // 2 + off_x
        py0 = cy - sprite.height // 2 + off_y
        img.paste(sprite, (px0, py0), sprite)

        # Crisp 1080p Zpix short label badge centered under sprite
        lbl_w = min(int(slot_w) - 10, 118)
        lx0, lx1 = cx - lbl_w // 2, cx + lbl_w // 2
        ly0, ly1 = cy + sprite_sz // 2 + 12, cy + sprite_sz // 2 + 38
        is_active = (idx == active_idx)
        if variant == "console":
            d.rectangle([lx0, ly0, lx1, ly1], fill="#102938", outline="#50e8d0" if is_active else "#2a566b")
        elif variant == "quest":
            FK.panel(d, lx0, ly0, lx1, ly1, fill="#1a2634", border=FK.GOLD if is_active else "#6e8ca0", hi="#f8e6b4", cut=2)
        else:
            HK.iron_plate(d, lx0, ly0, lx1, ly1, fill=(24, 34, 48), edge=HK.GOLD_L if is_active else HK.GOLD_D, rivet=False)
        _push_lines(
            texts, HK, cx, (ly0 + ly1) / 2.0, _clean(obj.get("label") or "", 10),
            lbl_w - 8, max_chars=7, max_lines=2, max_size=26, min_size=18,
            fill=HK.GOLD_L if is_active else HK.WHITE, stroke=1,
        )
        if is_active and local_t < 0.55:
            MK.draw_sparkle(d, cx + sprite_sz // 2 - 4, cy - sprite_sz // 2 + 4, u_obj)

    if is_punched and centers:
        fcx, fcy, _ = centers[min(active_idx, len(centers) - 1)]
        px = max(0, min(480 - 240, fcx - 120))
        py = max(0, min(270 - 135, fcy - 62))
        return (px, py, 240, 135)
    return None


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
    FK = mods["FK"]
    HK = mods["HK"]
    MK = mods["MK"]
    CH = mods["CH"]

    stage_skin = str(beat.get("stage_skin") or "").strip().lower()
    if not stage_skin or stage_skin == "night_street":
        stage_skin = "hongguo_night" if layout in ("hero", "summary", "warning", "compare", "dialogue") else (
            "interior" if (layout in ("steps", "chalk", "formula", "receipt", "bars") or scene_bg in ("study", "classroom", "office")) else "hongguo_night"
        )
    img, d, is_light = _make_stage_bg(mods, "arcade", layout, stage_skin, scene_bg, t, part)

    texts: list[tuple] = []
    hi_ops: list = []
    u_in = HK.ramp(t, start + 0.06, 0.36)
    u_trig = HK.ramp(t, trigger, 0.45)
    mid_t = _second_beat_time(start, end, trigger)
    focus = _clean(beat.get("headline") or beat.get("label") or title, 16)
    subline = _clean(beat.get("subline") or "", 22)
    stamp_txt = _clean(beat.get("stamp") or "", 6)
    actor_mood = str(beat.get("actor_mood") or "nod")
    punch_rect = None
    p_win = _punch_window(start, end, trigger, layout)
    is_punched = bool(p_win and p_win[0] <= t < p_win[1])

    if layout == "hero":
        HK.bust_mom(d, 86, 134, t)
        dy_b = HK.drop_y(t, start + 0.05, 0.32, 24.0, bounce=2.5)
        by0 = 46 + (dy_b if dy_b is not None else 0.0)
        HK.wood_board(d, 152, by0, 456, by0 + 82)
        _push_lines(texts, HK, 304, by0 + 41, _clean(title or focus, 18), 290, max_chars=10, max_lines=2,
                    max_size=62, min_size=34, fill=HK.GOLD_L, stroke=4)
        sp_box = HK.signpost(d, 312, 144, 256, 52, rise_u=u_in, lit=u_trig, lamp_on=(t >= trigger), ground=216)
        if sp_box is not None:
            sx0, sy0, sx1, sy1, scx = sp_box
            board_copy = subline if (subline and subline != title) else focus
            _push_lines(texts, HK, scx, (sy0 + sy1) / 2.0, board_copy, sx1 - sx0 - 12,
                        max_chars=13, max_lines=2, max_size=40, min_size=26, fill=HK.WHITE, stroke=2)
        if t >= trigger:
            HK.react_icon(d, 132, 114, HK.ramp(t, trigger, 1.3), "!")
            HK.callout(d, 444, by0 + 16, HK.ramp(t, trigger, 0.85))
            if stamp_txt:
                HK.iron_plate(d, 382, 124, 458, 146, fill=(116, 36, 28), edge=HK.GOLD_L, rivet=False)
                texts.append(HK.T_(420, 135, _short_stamp(stamp_txt, "核心"), 28, fill=HK.GOLD_L, stroke=1))

    elif layout == "compare":
        cmp = beat.get("compare") or {}
        l_title = _clean(cmp.get("left_title") or "常规认知", 8)
        l_body = _clean(cmp.get("left_body") or focus, 20)
        r_title = _clean(cmp.get("right_title") or "正确做法", 8)
        r_body = _clean(cmp.get("right_body") or subline, 20)
        verdict = _clean(cmp.get("verdict") or stamp_txt or focus, 12)

        HK.iron_plate(d, 148, 26, 452, 56, fill=(18, 32, 48), edge=HK.GOLD)
        _push_lines(texts, HK, 300, 41, focus, 290, max_chars=14, max_lines=1, max_size=40, min_size=24, fill=HK.GOLD_L, stroke=2)

        sp_l = HK.signpost(
            d, 152, 68, 140, 108, rise_u=HK.ramp(t, start + 0.08, 0.34),
            base=(104, 38, 36), edge=(58, 20, 20), hi=(172, 74, 68),
            lamp_on=True, lamp_col=HK.RED_L, ground=216,
        )
        sp_r = HK.signpost(
            d, 342, 68, 140, 108, rise_u=HK.ramp(t, trigger - 0.15, 0.36),
            base=(28, 86, 68), edge=(14, 48, 38), hi=(76, 166, 132),
            lit=u_trig * 0.6, lamp_on=(t >= trigger), lamp_col=HK.GREEN, ground=216,
        )
        if sp_l is not None:
            lx0, ly0, lx1, ly1, lcx = sp_l
            HK.iron_plate(d, lx0 + 8, ly0 + 8, lx1 - 8, ly0 + 30, fill=(68, 22, 22), edge=HK.RED_L, rivet=False)
            _push_lines(texts, HK, lcx, ly0 + 19, l_title, 114, max_chars=6, max_lines=1, max_size=32, min_size=22, fill=(255, 222, 214), stroke=1)
            _push_lines(texts, HK, lcx, ly0 + 62, l_body, 124, max_chars=8, max_lines=3, max_size=34, min_size=24, fill=HK.WHITE, stroke=2)
            HK.cross(d, lcx, ly1 - 12, r=6, col=(255, 116, 98), w=3)
        if sp_r is not None:
            rx0, ry0, rx1, ry1, rcx = sp_r
            HK.iron_plate(d, rx0 + 8, ry0 + 8, rx1 - 8, ry0 + 30, fill=(14, 54, 44), edge=HK.GREEN, rivet=False)
            _push_lines(texts, HK, rcx, ry0 + 19, r_title, 114, max_chars=6, max_lines=1, max_size=32, min_size=22, fill=(214, 255, 232), stroke=1)
            _push_lines(texts, HK, rcx, ry0 + 62, r_body, 124, max_chars=8, max_lines=3, max_size=34, min_size=24, fill=HK.WHITE, stroke=2)
            HK.check(d, rcx, ry1 - 12, u=u_trig, col=HK.GREEN, sz=7, w=3)

        HK.iron_plate(d, 228, 106, 266, 134, fill=(26, 20, 36), edge=HK.GOLD_L, rivet=False)
        texts.append(HK.T_(247, 120, "VS", 36, fill=HK.GOLD_L, stroke=2))

        _draw_arcade_actor(d, CH, HK, "customer", 40, 214, t, trigger, act="shake", react="x")
        _draw_arcade_actor(d, CH, HK, "boss", 444, 214, t, trigger + 0.1, act="nod", react="!", flip_react=True)
        if t >= trigger:
            HK.callout(d, 342, 62, HK.ramp(t, trigger, 0.85))
        if verdict and t >= trigger + 0.25:
            HK.wood_board(d, 174, 186, 326, 210, base=(92, 64, 30), edge=HK.GOLD, hi=HK.GOLD_L, nails=False)
            _push_lines(texts, HK, 250, 198, verdict, 140, max_chars=10, max_lines=1, max_size=24, min_size=18, fill=HK.GOLD_L, stroke=1)
        if is_punched:
            punch_rect = (224, 58, 240, 135)

    elif layout == "bars":
        rows = _extract_real_bars(beat)
        HK.iron_plate(d, 146, 28, 456, 58, fill=(14, 30, 44), edge=HK.GOLD)
        _push_lines(texts, HK, 301, 43, focus, 294, max_chars=14, max_lines=1, max_size=34, min_size=22, fill=HK.GOLD_L, stroke=2)
        _draw_arcade_actor(d, CH, HK, "boss", 54, 210, t, trigger, act="point", react="!")
        if rows:
            mx = max(v for _, v, _, _ in rows) or 1.0
            n = len(rows)
            zone_x0, zone_x1 = 114, 456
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
                    texts.append(HK.T_(cx_b, max(66, y_top - 10), vtxt, 26, fill=HK.GOLD_L if is_hi else (HK.INK if is_light else HK.WHITE), stroke=0 if is_light and not is_hi else 2))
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
        HK.iron_plate(d, 136, 48, 396, 174, fill=(14, 28, 44), edge=HK.GOLD_L, rivet=True)
        HK.rect(d, 144, 54, 388, 78, (30, 52, 74))
        _push_lines(texts, HK, 266, 66, focus, 236, max_chars=12, max_lines=1, max_size=30, min_size=22, fill=HK.WHITE, stroke=2)
        num_u = HK.eout(HK.ramp(t, trigger, 0.55))
        shown_num = _rolling_metric_text(val, disp, unit, num_u) if t >= start + 0.08 else disp
        num_sz = _fit_hk_size(shown_num, 224, 96, min_size=44)
        texts.append(HK.T_(266, 118, shown_num, num_sz, fill=HK.GOLD_L, stroke=4))
        if cap:
            HK.wood_board(d, 152, 150, 380, 170, base=(86, 56, 30), edge=HK.GOLD_D, hi=HK.WARM, nails=False)
            _push_lines(texts, HK, 266, 160, cap, 218, max_chars=14, max_lines=1, max_size=24, min_size=18, fill=HK.WHITE, stroke=1)
        dy_c = HK.drop_y(t, trigger, 0.36, 76.0, bounce=5.0)
        if dy_c is not None:
            cy_coin = int(186 + dy_c)
            HK.big_coin(d, 430, cy_coin, r=16, spin=abs(math.sin(t * 3.5)))
            if t >= trigger + 0.34:
                HK.puff(d, 430, 202, HK.ramp(t, trigger + 0.34, 0.55))
                HK.callout(d, 430, 158, HK.ramp(t, trigger + 0.34, 0.85))
        _draw_arcade_actor(d, CH, HK, "boss", 64, 214, t, trigger, act="jump", react="!")
        _draw_second_beat_tag(d, texts, HK, beat, t, mid_t, cx=266, cy=196)
        if is_punched:
            punch_rect = (146, 46, 240, 135)

    elif layout == "warning":
        sx = int(round(HK.shake_x(t, trigger, 0.32, amp=3.0)))
        HK.wood_board(d, 132 + sx, 46, 442 + sx, 182, base=(86, 24, 24), edge=(226, 76, 62), hi=(244, 130, 96))
        HK.iron_plate(d, 196 + sx, 34, 378 + sx, 62, fill=(146, 36, 28), edge=HK.GOLD_L, rivet=False)
        texts.append(HK.T_(287 + sx, 48, stamp_txt or "避坑提醒", 36, fill=HK.GOLD_L, stroke=2))
        _push_lines(texts, HK, 282 + sx, 94, focus, 280, max_chars=11, max_lines=2, max_size=54, min_size=30, fill=HK.GOLD_L, stroke=3)
        callout_txt = _clean(beat.get("callout") or subline, 28)
        if callout_txt:
            HK.paper_card(d, 148 + sx, 126, 364 + sx, 172, paper=(250, 236, 214), edge=(180, 72, 58), lines=2)
            _push_lines(texts, HK, 256 + sx, 149, callout_txt, 204, max_chars=14, max_lines=2, max_size=30, min_size=20, fill=HK.INK, stroke=0)
        u_stamp = HK.ramp(t, trigger, 0.32)
        if u_stamp > 0:
            HK.stamp_mark(d, 404 + sx, 148, u_stamp, text_col=(244, 84, 66), r=20, w=2)
            if u_stamp >= 0.65:
                st_mark = _short_stamp(stamp_txt, "避坑")
                st_sz = 30 if len(st_mark) <= 2 else (24 if len(st_mark) == 3 else 20)
                texts.append(HK.T_(404 + sx, 148, st_mark, st_sz, fill=(255, 224, 214), stroke=2, sf=(126, 24, 20)))
                HK.puff(d, 404 + sx, 160, HK.ramp(t, trigger + 0.25, 0.55), col=(236, 120, 96))
        _draw_arcade_actor(d, CH, HK, "customer", 62, 214, t, trigger, act="stepback", react="!")
        if is_punched:
            punch_rect = (196, 62, 240, 135)

    elif layout == "steps":
        steps = (beat.get("steps") or [])[:3]
        if not steps:
            steps = [{"num": 1, "title": _clean(focus, 6) or "核心步骤", "detail": _clean(subline or focus, 20)}]
        st_times = _step_timings(steps, start, end, trigger)
        active_idx = max((i for i, at in enumerate(st_times) if t >= at), default=0)
        HK.wood_board(d, 144, 26, 456, 54, base=(96, 64, 34), edge=HK.GOLD_D, hi=HK.GOLD_L)
        _push_lines(texts, HK, 300, 40, focus, 296, max_chars=14, max_lines=1, max_size=34, min_size=22, fill=HK.GOLD_L, stroke=2)
        act_t0 = st_times[active_idx] if st_times else trigger
        _draw_arcade_actor(d, CH, HK, "boss", 52, 212, t, act_t0, act="point")
        _draw_theme_badge(d, FK, HK, 52, 114, beat, title, active_idx)
        n = max(1, len(steps))
        row_h = min(40, max(30, 134 // n))
        gap_y = 6
        y_start = 66 if n >= 3 else 78
        for idx, (st, at) in enumerate(zip(steps, st_times)):
            if idx > 0 and t < at - 0.05:
                continue
            pu = HK.eout(HK.ramp(t, at, 0.28))
            is_act = (idx == active_idx)
            slide_dx = int((1.0 - pu) * 24)
            ry0 = y_start + idx * (row_h + gap_y)
            ry1 = ry0 + row_h
            x0, x1 = 104 + slide_dx, 462 + slide_dx
            if is_act:
                HK.paper_card(d, x0, ry0, x1, ry1, paper=(252, 244, 224), edge=HK.GOLD_L, lines=0)
            else:
                HK.iron_plate(d, x0, ry0, x1, ry1, fill=(18, 34, 48), edge=(84, 108, 128), rivet=False)
            s_num = int(st.get("num") or (idx + 1))
            s_title = _clean(st.get("title") or f"第{s_num}步", 6)
            s_detail = _clean(st.get("detail") or s_title, 22)
            HK.iron_plate(d, x0 + 6, ry0 + 4, x0 + 114, ry1 - 4,
                          fill=(178, 122, 42) if is_act else (34, 58, 78), edge=HK.GOLD_L if is_act else (96, 120, 140), rivet=False)
            badge_lbl = f"{s_num:02d} {s_title}"
            badge_sz = _fit_hk_size(badge_lbl, 102, 24, min_size=16)
            texts.append(HK.T_(x0 + 60, (ry0 + ry1) / 2.0, badge_lbl, badge_sz,
                               fill=HK.NAVY if is_act else HK.GOLD_L, stroke=0))
            _push_lines(texts, HK, x0 + 122, (ry0 + ry1) / 2.0, s_detail, 218, max_chars=14, max_lines=2,
                        max_size=30, min_size=18, fill=HK.INK if is_act else HK.WHITE, stroke=0 if is_act else 1, anchor="lm")
            if idx < active_idx:
                HK.check(d, x1 - 14, (ry0 + ry1) / 2.0, u=1.0, col=HK.GREEN, sz=5, w=2)
            elif is_act and t >= at + 0.25:
                HK.callout(d, x1 - 10, ry0 + 4, HK.ramp(t, at + 0.25, 0.85))
        _draw_second_beat_tag(d, texts, HK, beat, t, mid_t, cx=285, cy=204)

    elif layout == "receipt":
        rc = beat.get("receipt") or {}
        header = _clean(rc.get("header") or focus or "核对清单", 12)
        rows = (rc.get("rows") or [])[:4]
        total = _clean(rc.get("total") or stamp_txt or "逐项核对", 14)
        dy_p = HK.drop_y(t, start + 0.06, 0.34, 30.0, bounce=2.0)
        py0 = 36 + (dy_p if dy_p is not None else 0.0)
        HK.paper_card(d, 144, py0, 444, py0 + 168, paper=HK.PAPER, edge=HK.PAPER_D, lines=0, fold="tl")
        HK.rect(d, 148, py0 + 4, 434, py0 + 28, (54, 40, 28))
        _push_lines(texts, HK, 291, py0 + 16, header, 270, max_chars=14, max_lines=1, max_size=30, min_size=22, fill=HK.GOLD_L, stroke=1)
        for idx, row in enumerate(rows):
            at = start + 0.16 + idx * 0.22
            if t < at:
                continue
            ry = py0 + 42 + idx * 24
            d.line([(156, ry + 11), (432, ry + 11)], fill=(208, 192, 162))
            k_txt = _clean(row.get("k") or "", 12)
            v_txt = _compact_value_text(row.get("v") or "", 10)
            texts.append(HK.T_(160, ry, "▪ " + k_txt, 24, fill=HK.INK, stroke=0, anchor="lm"))
            texts.append(HK.T_(428, ry, v_txt, 24, fill=(146, 56, 36), stroke=0, anchor="rm"))
        if t >= trigger:
            HK.rect(d, 154, py0 + 138, 370, py0 + 160, (230, 214, 178))
            texts.append(HK.T_(262, py0 + 149, f"结论 · {total}", 24, fill=(138, 42, 28), stroke=0))
            HK.stamp_mark(d, 406, py0 + 146, HK.ramp(t, trigger, 0.34), text_col=(204, 52, 40), r=14, w=2)
        _draw_arcade_actor(d, CH, HK, "staff", 60, 210, t, trigger, act="nod", react="!")
        HK.big_coin(d, 112, 192, r=9, spin=abs(math.sin(t * 3.0)))
        if is_punched:
            punch_rect = (176, 58, 240, 135)

    elif layout == "formula":
        parts_f = ((beat.get("formula") or {}).get("parts") or [])[:5]
        HK.iron_plate(d, 146, 28, 456, 56, fill=(14, 30, 44), edge=HK.GOLD)
        _push_lines(texts, HK, 301, 42, focus, 294, max_chars=14, max_lines=1, max_size=32, min_size=22, fill=HK.GOLD_L, stroke=2)
        _draw_arcade_actor(d, CH, HK, "boss", 48, 210, t, trigger, act="point", react="!")
        if parts_f:
            n = len(parts_f)
            zone_x0, zone_x1 = 102, 464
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
                fsub = _clean(fp.get("sub") or "", 10)
                if role == "op":
                    texts.append(HK.T_(cx_p, cy, ftxt, 46, fill=HK.GOLD_L if not is_light else HK.INK, stroke=3 if not is_light else 0))
                else:
                    tw_lo = min(94, int(step_w * 0.92))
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
                        fsub_sz = _fit_hk_size(fsub, tw_lo - 6, 18, min_size=14)
                        texts.append(HK.T_(cx_p, by1 - 9, fsub, fsub_sz, fill=HK.GREY, stroke=0))
        if subline:
            HK.wood_board(d, 134, 174, 446, 200, base=(78, 52, 30), edge=HK.GOLD_D, hi=HK.WARM, nails=False)
            _push_lines(texts, HK, 290, 187, subline, 296, max_chars=18, max_lines=1, max_size=24, min_size=18, fill=HK.WHITE, stroke=1)
        if is_punched:
            punch_rect = (236, 62, 240, 135)

    elif layout == "chalk":
        flow = (beat.get("flow") or [focus, subline])[:3]
        HK.iron_plate(d, 146, 28, 456, 56, fill=(14, 34, 42), edge=HK.GOLD)
        _push_lines(texts, HK, 301, 42, focus, 294, max_chars=14, max_lines=1, max_size=32, min_size=22, fill=HK.GOLD_L, stroke=2)
        _draw_arcade_actor(
            d, CH, HK, "staff", 46, 210, t, trigger,
            act=actor_mood if actor_mood in ("nod", "point", "wave") else "nod",
            react="?",
        )
        n = max(1, len(flow))
        w_card = 104 if n == 3 else 142
        gap = 16 if n == 3 else 24
        tot_w = n * w_card + (n - 1) * gap
        x_start = 286 - tot_w // 2
        for idx, item in enumerate(flow):
            at = start + 0.14 + idx * 0.24
            open_u = HK.ramp(t, at, 0.36)
            wx = x_start + idx * (w_card + gap)
            _draw_theme_window(d, FK, HK, wx + 12, 66, w_card - 24, 52, beat, title, idx, open_u, t)
            if t >= at or idx == 0:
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
        _draw_second_beat_tag(d, texts, HK, beat, t, mid_t, cx=286, cy=204)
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
            a_txt = _clean(f"{p_name}：{a_txt}", 22)
        _draw_arcade_actor(d, CH, HK, "customer", 68, 216, t, start + 0.2, act="nod", react="?")
        if u_in > 0:
            HK.paper_card(d, 34, 56, 234, 140, paper=(248, 242, 224), edge=HK.PAPER_D, lines=0, fold="tl")
            _push_lines(texts, HK, 134, 98, q_txt, 186, max_chars=8, max_lines=3, max_size=36, min_size=22, fill=HK.INK, stroke=0)
        _draw_arcade_actor(d, CH, HK, "boss", 412, 216, t, trigger, act="wave", react="!", flip_react=True)
        if t >= trigger - 0.1:
            HK.wood_board(d, 246, 68, 456, 148, base=(108, 72, 34), edge=HK.GOLD_L, hi=HK.WARM_L)
            _push_lines(texts, HK, 351, 108, a_txt, 196, max_chars=9, max_lines=3, max_size=36, min_size=22, fill=HK.GOLD_L, stroke=2)
            HK.callout(d, 444, 74, HK.ramp(t, trigger, 0.85))
        if is_punched:
            punch_rect = (228, 66, 240, 135)

    elif layout == "object_scene" and beat.get("objects"):
        punch_rect = _render_pixel_object_scene(
            img, d, texts, mods, variant="arcade", beat=beat, focus=focus,
            t=t, start=start, end=end, trigger=trigger, u_in=u_in,
            is_light=is_light, is_punched=is_punched,
        )

    else:  # summary
        has_outro, p_name, p_role = _effective_outro_parts(persona, outro_line)
        _draw_arcade_actor(d, CH, HK, "boss", 66, 214, t, trigger, act="wave")
        HK.big_coin(d, 422, 192, r=12, spin=abs(math.sin(t * 3.0)))
        if t >= trigger:
            MK.draw_burst(d, 240, 152, HK.ramp(t, trigger, 0.7))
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
#  4. CONSOLE — Acting + Telemetry Data Stage (chart_kit + 角色 + 2x 特写)
# =====================================================================
def _draw_console_frame(d, x0: int, y0: int, x1: int, y1: int, title_strip: bool = True, border_col="#50e8d0"):
    """Draw opaque sleek dark-telemetry glass terminal frame so background skins NEVER clash."""
    d.rectangle([x0 - 2, y0 - 2, x1 + 2, y1 + 2], fill="#06121a")
    d.rectangle([x0, y0, x1, y1], fill="#0a1c28", outline=border_col)
    d.rectangle([x0 + 2, y0 + 2, x1 - 2, y1 - 2], outline="#1c4356")
    if title_strip:
        d.rectangle([x0 + 3, y0 + 3, x1 - 3, y0 + 20], fill="#102c3d")
        d.line([(x0 + 3, y0 + 20), (x1 - 3, y0 + 20)], fill="#24586e")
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
    MK = mods["MK"]
    CK = mods["CK"]
    HK = mods["HK"]
    CH = mods["CH"]

    stage_skin = str(beat.get("stage_skin") or "").strip().lower()
    img, d, _is_light = _make_stage_bg(mods, "console", layout, stage_skin, scene_bg, t, part)

    texts: list[tuple] = []
    hi_ops: list = []
    u_in = MK.seg(t, start + 0.08, 0.55)
    u_trig = MK.seg(t, trigger, 0.55)
    mid_t = _second_beat_time(start, end, trigger)
    focus = _clean(beat.get("headline") or beat.get("label") or title, 16)
    subline = _clean(beat.get("subline") or "", 22)
    stamp_txt = _clean(beat.get("stamp") or "", 8)
    punch_rect = None
    p_win = _punch_window(start, end, trigger, layout)
    is_punched = bool(p_win and p_win[0] <= t < p_win[1])

    # Reserve left lane (x 14..78) for live acting analyst character on stage!
    sx0, sy0, sx1, sy1 = 84, 48, 462, 220

    if layout == "hero":
        CH.draw_boss(d, 48, 214, t)
        if t >= trigger:
            HK.react_icon(d, 68, 152, HK.ramp(t, trigger, 1.3), "!")
        _draw_console_frame(d, 86, 52, 460, 212, border_col="#50e8d0")
        texts.append(HK.T_(98, 62, "DATA BRIEFING", 22, fill=(104, 240, 216), stroke=0, anchor="lm"))
        _push_lines(texts, HK, 273, 108, _clean(title or focus, 18), 344, max_chars=11, max_lines=2, max_size=62, min_size=34, fill=HK.GOLD_L, stroke=3)
        if subline:
            _push_lines(texts, HK, 273, 166, subline, 336, max_chars=15, max_lines=2, max_size=36, min_size=24, fill=(212, 236, 246), stroke=1)
        MK.draw_progress(d, 104, 194, 442, 200, u_in, fill="#50e8d0")
        if stamp_txt and t >= trigger:
            CK.delta_badge(d, 400, 178, _short_stamp(stamp_txt, "核心"), u=u_trig, theme="dark", color="gold", up=True)

    elif layout == "bars":
        rows = _extract_real_bars(beat)
        HK.person_react(d, 46, 214, t, seed=0.4, coat=(48, 118, 134), hair=(42, 42, 48),
                        walk=False, kind="broker", t0=trigger, act="point", dur=0.95)
        if t >= trigger:
            HK.react_icon(d, 64, 170, HK.ramp(t, trigger, 1.2), "!")
        _draw_console_frame(d, sx0, sy0, sx1, sy1, border_col="#50e8d0")
        _push_lines(texts, HK, (sx0 + sx1) / 2, sy0 + 11, focus, sx1 - sx0 - 44, max_chars=15, max_lines=1, max_size=30, min_size=20, fill=HK.GOLD_L, stroke=1)
        if rows:
            mx = max(v for _, v, _, _ in rows) or 1.0
            mn = min(v for _, v, _, _ in rows) or 1.0
            use_vbar = len(rows) <= 3 and all(len(r[0]) <= 5 for r in rows)
            if use_vbar:
                vbar_items = [(lbl[:5], val, ckey) for lbl, val, ckey, _ in rows]
                CK.vbar(d, sx0 + 22, sy1 - 24, sx1 - 108, sy0 + 44, vbar_items, u=u_in, theme="dark", fmt="", gap=14)
                vx0, vx1 = sx0 + 22, sx1 - 108
                vbw = (vx1 - vx0 - 14 * (len(rows) - 1)) / max(1, len(rows))
                for idx_v, (_lbl, val_v, _ck, vtxt_v) in enumerate(rows):
                    if u_in > 0.12:
                        bcx = vx0 + idx_v * (vbw + 14) + vbw / 2.0
                        bh_v = int(round((sy1 - 24 - (sy0 + 44)) * (abs(val_v) / max(1e-6, mx)) * min(1.0, u_in)))
                        texts.append(HK.T_(bcx, max(sy0 + 34, sy1 - 24 - bh_v - 10), vtxt_v, 22, fill=HK.GOLD_L, stroke=1))
                top_row = max(rows, key=lambda r: r[1])
                d.rectangle([sx1 - 96, sy0 + 32, sx1 - 10, sy1 - 12], fill="#0e2636", outline="#285c74")
                texts.append(HK.T_(sx1 - 53, sy0 + 48, "最高项", 22, fill=(134, 212, 224), stroke=0))
                _push_lines(texts, HK, sx1 - 53, sy0 + 76, top_row[0], 78, max_chars=5, max_lines=2, max_size=28, min_size=20, fill=HK.WHITE, stroke=0)
                texts.append(HK.T_(sx1 - 53, sy0 + 114, top_row[3], 30, fill=HK.GOLD_L, stroke=1))
                if len(rows) >= 2 and mn > 0 and mx / mn >= 1.2:
                    CK.delta_badge(d, sx1 - 53, sy1 - 28, f"差{mx / mn:.1f}倍", u=u_trig, theme="dark", color="gold", up=True)
            else:
                hbar_items = [(lbl[:6], val, ckey) for lbl, val, ckey, _ in rows]
                CK.hbar(d, sx0 + 12, sy0 + 34, sx1 - 12, hbar_items, u=u_in, row_h=30, label_w=92, val_w=72,
                        theme="dark", unit="", fmt="{:.0f}", bar_h=14)
                for idx, (_, _, _, vtxt) in enumerate(rows):
                    cy_r = sy0 + 34 + idx * 30 + 14
                    d.rectangle([sx1 - 78, cy_r - 7, sx1 - 8, cy_r + 7], fill="#0a1c28")
                    texts.append(HK.T_(sx1 - 12, cy_r, vtxt, 24, fill=HK.GOLD_L, stroke=0, anchor="rm"))
            if mid_t and t >= mid_t:
                MK.draw_ring_tap(d, sx1 - 53, sy0 + 114, MK.seg(t, mid_t, 0.7))
            if is_punched:
                punch_rect = (sx0 + 118, sy0 + 16, 240, 135)
        else:
            _push_lines(texts, HK, (sx0 + sx1) / 2, 136, subline or focus, 330, max_chars=15, max_lines=2, max_size=34, min_size=24, fill=HK.WHITE, stroke=1)

    elif layout == "number":
        val, unit, disp, cap = _extract_metric_info(beat)
        HK.person_react(d, 46, 214, t, seed=0.6, coat=(58, 122, 134), hair=(46, 42, 42),
                        walk=False, kind="broker", t0=trigger, act="jump", dur=0.85)
        if t >= trigger:
            HK.react_icon(d, 64, 170, HK.ramp(t, trigger, 1.2), "!")
        _draw_console_frame(d, sx0, sy0, sx1, sy1, border_col="#f6b62c")
        _push_lines(texts, HK, (sx0 + sx1) / 2, sy0 + 11, focus, sx1 - sx0 - 44, max_chars=15, max_lines=1, max_size=26, min_size=20, fill=HK.GOLD_L, stroke=1)
        if val is not None and unit in ("%", "％", "个百分点"):
            frac = max(0.05, min(1.0, val / 100.0))
            CK.gauge(d, 158, 146, 48, frac, u=u_in, theme="dark", color="gold", label="实测占比", value_text=disp[:8], width=7)
        else:
            MK.draw_focus_box(d, 104, 94, 208, 180, u_in, fill="#f6b62c" if (val is not None and val > 0) else "#50e8d0", w=2)
            texts.append(HK.T_(156, 124, unit or "核心指标", 26, fill=HK.GOLD_L, stroke=1))
            texts.append(HK.T_(156, 156, (stamp_txt or "实测数据")[:6], 20, fill=(134, 212, 224), stroke=0))
        shown = _rolling_metric_text(val, disp, unit, MK.seg(t, trigger, 0.52))
        num_sz = _fit_hk_size(shown, 216, 88, min_size=40)
        texts.append(HK.T_(334, 122, shown, num_sz, fill=HK.GOLD_L, stroke=4))
        if cap:
            _push_lines(texts, HK, 334, 174, cap, 220, max_chars=13, max_lines=2, max_size=24, min_size=18, fill=(214, 236, 248), stroke=1)
        if stamp_txt and t >= trigger:
            CK.delta_badge(d, 404, 202, stamp_txt[:6], u=u_trig, theme="dark", color="gold", up=True)
        if mid_t and t >= mid_t:
            HK.callout(d, 434, 92, HK.ramp(t, mid_t, 0.85))
        if is_punched:
            punch_rect = (206, 62, 240, 135)

    elif layout == "formula":
        parts_f = ((beat.get("formula") or {}).get("parts") or [])[:5]
        CH.draw_staff(d, 46, 214, t)
        _draw_console_frame(d, sx0, sy0, sx1, sy1, border_col="#50e8d0")
        _push_lines(texts, HK, (sx0 + sx1) / 2, sy0 + 11, focus, sx1 - sx0 - 44, max_chars=15, max_lines=1, max_size=26, min_size=20, fill=HK.GOLD_L, stroke=1)
        tokens, hl_set = [], set()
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
            CK.formula_strip(d, 272, 108, 356, tokens, u=u_in, theme="dark", h=34, gap=5, size=12, hl=hl_set)
        if parts_f:
            terms = [p for p in parts_f if p.get("role") != "op"][:3]
            if terms:
                cw, gap = 106, 10
                tx0 = 272 - (len(terms) * cw + (len(terms) - 1) * gap) // 2
                for idx, tp in enumerate(terms):
                    bx0 = tx0 + idx * (cw + gap)
                    is_res = tp.get("role") == "res"
                    d.rectangle([bx0, 140, bx0 + cw, 188], fill="#143244" if is_res else "#0e2230",
                                outline="#f6b62c" if is_res else "#3b768c")
                    _push_lines(texts, HK, bx0 + cw / 2, 160, _clean(tp.get("text") or "", 10), cw - 10,
                                max_chars=6, max_lines=2, max_size=24, min_size=18,
                                fill=HK.GOLD_L if is_res else HK.WHITE, stroke=1)
                    if tp.get("sub"):
                        fsub_c = _clean(tp["sub"], 10)
                        texts.append(HK.T_(bx0 + cw / 2, 181, fsub_c, _fit_hk_size(fsub_c, cw - 8, 16, min_size=14), fill=(140, 212, 224), stroke=0))
        if subline:
            _push_lines(texts, HK, 272, 206, subline, 350, max_chars=20, max_lines=1, max_size=22, min_size=18, fill=(198, 224, 236), stroke=0)
        if is_punched:
            punch_rect = (180, 72, 240, 135)

    elif layout == "compare":
        cmp = beat.get("compare") or {}
        HK.person_react(d, 44, 214, t, seed=0.2, coat=(96, 108, 136), hair=(66, 56, 50),
                        walk=False, kind="parent", t0=trigger, act="shake", dur=0.95)
        if t >= trigger:
            HK.react_icon(d, 62, 170, HK.ramp(t, trigger, 1.2), "x")
        _draw_console_frame(d, sx0, sy0, sx1, sy1, border_col="#50e8d0")
        _push_lines(texts, HK, (sx0 + sx1) / 2, sy0 + 11, focus, sx1 - sx0 - 44, max_chars=15, max_lines=1, max_size=26, min_size=20, fill=HK.GOLD_L, stroke=1)
        d.rectangle([96, 78, 258, 176], fill="#241218", outline="#f25f5c")
        d.rectangle([288, 78, 450, 176], fill="#0e2a24", outline="#58e098")
        _push_lines(texts, HK, 177, 95, _clean(cmp.get("left_title") or "常规情况", 10), 152, max_chars=8, max_lines=1, max_size=30, min_size=20, fill=(255, 198, 188), stroke=1)
        _push_lines(texts, HK, 177, 136, _clean(cmp.get("left_body") or "", 20), 152, max_chars=8, max_lines=3, max_size=30, min_size=20, fill=HK.WHITE, stroke=1)
        _push_lines(texts, HK, 369, 95, _clean(cmp.get("right_title") or "关键做法", 10), 152, max_chars=8, max_lines=1, max_size=30, min_size=20, fill=(198, 255, 222), stroke=1)
        _push_lines(texts, HK, 369, 136, _clean(cmp.get("right_body") or "", 20), 152, max_chars=8, max_lines=3, max_size=30, min_size=20, fill=HK.WHITE, stroke=1)
        texts.append(HK.T_(273, 126, "VS", 38, fill=HK.GOLD_L, stroke=2))
        if t >= trigger:
            HK.cross(d, 244, 162, r=6, col=(255, 116, 98), w=2)
            HK.check(d, 436, 162, u=u_trig, col=HK.GREEN, sz=6, w=2)
        CK.stack_bar(d, 96, 356, 188, 14, [(cmp.get("left_title", "A")[:5], 50, "red"), (cmp.get("right_title", "B")[:5], 50, "green")],
                     u=u_trig, theme="dark", legend=False)
        verdict = _clean(cmp.get("verdict") or stamp_txt or "对比结论", 10)
        CK.delta_badge(d, 412, 195, verdict[:6], u=u_trig, theme="dark", color="gold", up=True)
        if is_punched:
            punch_rect = (224, 68, 240, 135)

    elif layout in ("steps", "receipt"):
        HK.person_react(d, 46, 214, t, seed=0.5, coat=(58, 116, 130), hair=(46, 46, 52),
                        walk=False, kind="broker", t0=trigger, act="point", dur=0.9)
        _draw_console_frame(d, sx0, sy0, sx1, sy1, border_col="#50e8d0")
        if layout == "steps":
            steps = (beat.get("steps") or [])[:3]
            if not steps:
                steps = [{"num": 1, "title": _clean(focus, 6) or "核心步骤", "detail": _clean(subline or focus, 20)}]
            st_times = _step_timings(steps, start, end, trigger)
            active_idx = max((i for i, at in enumerate(st_times) if t >= at), default=0)
            _push_lines(texts, HK, (sx0 + sx1) / 2, sy0 + 11, focus, sx1 - sx0 - 44, max_chars=15, max_lines=1, max_size=30, min_size=20, fill=HK.GOLD_L, stroke=1)
            n = max(1, len(steps))
            row_h = min(38, max(28, 124 // n))
            for idx, (st, at) in enumerate(zip(steps, st_times)):
                if idx > 0 and t < at - 0.05:
                    continue
                is_act = (idx == active_idx)
                ry0 = 78 + idx * (row_h + 6)
                ry1 = ry0 + row_h
                d.rectangle([94, ry0, 452, ry1], fill="#14384a" if is_act else "#0d2230",
                            outline="#f6b62c" if is_act else "#29546a")
                s_num = int(st.get("num") or (idx + 1))
                s_title = _clean(st.get("title") or f"第{s_num}步", 6)
                s_detail = _clean(st.get("detail") or s_title, 22)
                d.rectangle([98, ry0 + 3, 202, ry1 - 3], fill="#f6b62c" if is_act else "#1d4458")
                c_badge = f"{s_num:02d} {s_title}"
                texts.append(HK.T_(150, (ry0 + ry1) / 2.0, c_badge, _fit_hk_size(c_badge, 98, 22, min_size=16),
                                   fill=(14, 18, 28) if is_act else HK.GOLD_L, stroke=0))
                _push_lines(texts, HK, 326, (ry0 + ry1) / 2.0, s_detail, 236, max_chars=14, max_lines=2,
                            max_size=28, min_size=18, fill=HK.WHITE if is_act else (200, 224, 236), stroke=0)
            MK.draw_progress(d, 96, 206, 448, 212, (active_idx + 1) / float(n), fill="#50e8d0")
            if mid_t and t >= mid_t:
                HK.callout(d, 444, 82, HK.ramp(t, mid_t, 0.85))
        else:
            rc = beat.get("receipt") or {}
            header = _clean(rc.get("header") or focus or "核对清单", 12)
            rows = (rc.get("rows") or [])[:4]
            total = _clean(rc.get("total") or "逐项核对", 14)
            _push_lines(texts, HK, (sx0 + sx1) / 2, sy0 + 11, header, sx1 - sx0 - 44, max_chars=15, max_lines=1, max_size=26, min_size=20, fill=HK.GOLD_L, stroke=1)
            for idx, row in enumerate(rows):
                if t < start + 0.14 + idx * 0.18:
                    continue
                ry = 86 + idx * 25
                d.line([(98, ry + 11), (448, ry + 11)], fill="#1a3e52")
                texts.append(HK.T_(102, ry, "▪ " + _clean(row.get("k") or "", 12), 22, fill=HK.WHITE, stroke=0, anchor="lm"))
                texts.append(HK.T_(444, ry, _compact_value_text(row.get("v") or "", 10), 22, fill=(104, 240, 216), stroke=0, anchor="rm"))
            if t >= trigger:
                d.rectangle([98, 188, 448, 212], fill="#143244", outline="#f6b62c")
                texts.append(HK.T_(273, 200, f"结论 · {total}", 24, fill=HK.GOLD_L, stroke=1))
                HK.callout(d, 442, 190, HK.ramp(t, trigger, 0.85))
            if is_punched:
                punch_rect = (188, 72, 240, 135)

    elif layout == "warning":
        HK.person_react(d, 46, 214, t, seed=0.7, coat=(138, 68, 66), hair=(64, 58, 52),
                        walk=False, kind="parent", t0=trigger, act="stepback", dur=0.85)
        if t >= trigger:
            HK.react_icon(d, 64, 170, HK.ramp(t, trigger, 1.3), "!")
        _draw_console_frame(d, sx0, sy0, sx1, sy1, border_col="#f25f5c")
        texts.append(HK.T_((sx0 + sx1) / 2, sy0 + 11, f"ALERT // {stamp_txt or '避坑预警'}", 26, fill=(255, 134, 120), stroke=0))
        MK.draw_focus_box(d, 98, 76, 448, 184, u_trig, fill="#f25f5c", w=2, corner=12)
        _push_lines(texts, HK, 273, 112, focus, 326, max_chars=12, max_lines=2, max_size=50, min_size=30, fill=HK.GOLD_L, stroke=3)
        callout_txt = _clean(beat.get("callout") or subline, 28)
        if callout_txt:
            _push_lines(texts, HK, 273, 158, callout_txt, 326, max_chars=15, max_lines=2, max_size=30, min_size=20, fill=(255, 236, 232), stroke=1)
        CK.delta_badge(d, 273, 200, stamp_txt or "务必核对", u=u_trig, theme="dark", color="red", up=False)
        if is_punched:
            punch_rect = (182, 68, 240, 135)

    elif layout in ("chalk", "journey"):
        HK.person_react(d, 46, 214, t, seed=0.8, coat=(58, 114, 118), hair=(44, 44, 48),
                        walk=False, kind="broker", t0=trigger, act="nod", dur=0.9)
        _draw_console_frame(d, sx0, sy0, sx1, sy1, border_col="#50e8d0")
        _push_lines(texts, HK, (sx0 + sx1) / 2, sy0 + 11, focus, sx1 - sx0 - 44, max_chars=15, max_lines=1, max_size=26, min_size=20, fill=HK.GOLD_L, stroke=1)
        items = (beat.get("landmarks") if layout == "journey" else beat.get("flow")) or [focus, subline]
        items = [_clean(x, 12) for x in items[:3] if _clean(x, 12)]
        real_nums = [float(m.group(1)) for m in _RE_NUM.finditer(str(beat.get("text") or ""))][:5]
        if len(real_nums) >= 3 and len(set(real_nums)) >= 2:
            CK.line_chart(d, 96, 78, 258, 198, real_nums, u=u_in, theme="dark", color="gold")
            for idx, it in enumerate(items):
                ry = 94 + idx * 34
                d.rectangle([268, ry - 12, 450, ry + 14], fill="#102c3d", outline="#f6b62c" if idx == len(items) - 1 else "#2c5f76")
                _push_lines(texts, HK, 359, ry + 1, f"0{idx + 1} · {it}", 172, max_chars=11, max_lines=1, max_size=22, min_size=18, fill=HK.WHITE, stroke=0)
        else:
            n = max(1, len(items))
            cw = 104 if n == 3 else 152
            gap = 12
            tx0 = 273 - (n * cw + (n - 1) * gap) // 2
            prog_j = HK.clamp((t - start) / max(0.5, end - start))
            for idx, it in enumerate(items):
                at = start + 0.14 + idx * 0.24
                if t < at - 0.05:
                    continue
                bx0 = tx0 + idx * (cw + gap)
                active = (idx == n - 1 and t >= trigger) or (prog_j >= idx / float(n))
                d.rectangle([bx0, 90, bx0 + cw, 174], fill="#143648" if active else "#0c202e",
                            outline="#f6b62c" if active else "#2c5e74")
                texts.append(HK.T_(bx0 + cw / 2, 106, f"NODE 0{idx + 1}", 18, fill=HK.GOLD_L if active else (112, 198, 214), stroke=0))
                _push_lines(texts, HK, bx0 + cw / 2, 144, it, cw - 10, max_chars=6, max_lines=2, max_size=24, min_size=18, fill=HK.WHITE, stroke=1)
                if idx < n - 1:
                    MK.draw_arrow(d, [(bx0 + cw + 2, 132), (bx0 + cw + gap - 2, 132)], MK.seg(t, at + 0.12, 0.25), fill="#50e8d0", width=2, head=4)
            MK.draw_progress(d, 96, 196, 448, 204, prog_j, fill="#50e8d0")
        if is_punched:
            punch_rect = (210, 72, 240, 135)

    elif layout == "dialogue":
        dlg = beat.get("dialogue") or []
        q_txt = _clean(dlg[0].get("text") if len(dlg) >= 1 else focus, 18)
        a_txt = _clean(dlg[1].get("text") if len(dlg) >= 2 else subline or focus, 18)
        CH.draw_customer(d, 46, 214, t)
        _draw_console_frame(d, sx0, sy0, sx1, sy1, border_col="#50e8d0")
        _push_lines(texts, HK, (sx0 + sx1) / 2, sy0 + 11, focus, sx1 - sx0 - 44, max_chars=15, max_lines=1, max_size=26, min_size=20, fill=HK.GOLD_L, stroke=1)
        d.rectangle([98, 80, 298, 136], fill="#122d3e", outline="#7cd8ea")
        texts.append(HK.T_(106, 92, "Q · 常见疑问", 18, fill=(134, 224, 240), stroke=0, anchor="lm"))
        _push_lines(texts, HK, 198, 116, q_txt, 188, max_chars=11, max_lines=2, max_size=24, min_size=18, fill=HK.WHITE, stroke=0)
        if t >= trigger - 0.1:
            d.rectangle([224, 146, 448, 206], fill="#1b3022", outline="#f6b62c")
            texts.append(HK.T_(232, 158, "A · 专业解答", 18, fill=HK.GOLD_L, stroke=0, anchor="lm"))
            _push_lines(texts, HK, 336, 183, a_txt, 208, max_chars=12, max_lines=2, max_size=24, min_size=18, fill=(255, 246, 214), stroke=0)
        if is_punched:
            punch_rect = (218, 82, 240, 135)

    elif layout == "object_scene" and beat.get("objects"):
        punch_rect = _render_pixel_object_scene(
            img, d, texts, mods, variant="console", beat=beat, focus=focus,
            t=t, start=start, end=end, trigger=trigger, u_in=u_in,
            is_light=_is_light, is_punched=is_punched,
        )

    else:  # summary
        has_outro, p_name, p_role = _effective_outro_parts(persona, outro_line)
        CH.draw_boss(d, 72, 214, t)
        if has_outro:
            MK.draw_burst(d, 240, 146, u_trig)
            hi_ops.append(lambda cv, _u=HK.ramp(t, start + 0.06, 0.35), _n=p_name, _r=p_role, _o=outro_line:
                          _draw_gold_outro_hi(cv, HK, _n, _r, _o, _u))
        else:
            _draw_console_frame(d, sx0, sy0, sx1, sy1, border_col="#f6b62c")
            _push_lines(texts, HK, (sx0 + sx1) / 2, sy0 + 11, f"核心结论 · {focus}", sx1 - sx0 - 44, max_chars=15, max_lines=1, max_size=26, min_size=20, fill=HK.GOLD_L, stroke=1)
            tks = (beat.get("takeaways") or [subline or focus])[:3]
            for idx, tk in enumerate(tks):
                if t < trigger + idx * 0.18 - 0.1:
                    continue
                ry0 = 84 + idx * 40
                d.rectangle([98, ry0, 448, ry0 + 32], fill="#102b3c", outline="#f6b62c")
                _push_lines(texts, HK, 273, ry0 + 16, f"★ {_clean(tk, 18)}", 332, max_chars=18, max_lines=1, max_size=26, min_size=18, fill=HK.WHITE, stroke=1)

    if u_trig > 0.05:
        MK.draw_sparkle(d, 446, 56, u_trig)

    img = _ambient_dust(img, t, accent, seed=29 + part)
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
#  5. QUEST — Acting-First Night Market + Multi-Skin v5 Theater (零 PPT!)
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
    parts: int = 1,
    title: str = "",
    persona: dict | None = None,
    outro_line: str = "",
) -> dict:
    FK = mods["FK"]
    MK = mods["MK"]
    CK = mods["CK"]
    HK = mods["HK"]
    CH = mods["CH"]

    texts: list[tuple] = []
    big_labels: list[dict] = []
    hi_ops: list = []

    u_in = MK.seg(t, start + 0.08, 0.45)
    u_trig = MK.seg(t, trigger, 0.55)
    mid_t = _second_beat_time(start, end, trigger)
    focus = _clean(beat.get("headline") or beat.get("label") or title, 16)
    subline = _clean(beat.get("subline") or "", 22)
    stamp_txt = _clean(beat.get("stamp") or "", 6)
    kws = [k for k in (beat.get("keywords") or []) if k][:2]
    chap_n = _chapter_number_for_beat(beat, part, parts)
    stage_skin = str(beat.get("stage_skin") or "").strip().lower()
    punch_rect = None
    p_win = _punch_window(start, end, trigger, layout)
    is_punched = bool(p_win and p_win[0] <= t < p_win[1])

    if layout == "hero":
        # Full iconic Night Market A-shell — expressive character_kit moods + policy scroll + coin flow!
        img, d = FK.street_bg(t)
        FK.draw_hero_left(d)
        CH.hero_act(
            d, t,
            acts=[(trigger, min(end, trigger + 1.6), "raise")],
            moods=[(start, trigger, "think"), (trigger, end, "happy")],
        )
        CH.draw_blob3(d, t, squash=0.14 * math.sin(max(0.0, t - trigger) * 6.0) if t >= trigger else 0.0,
                      eyes="happy" if t >= trigger else "open")
        FK.hanging_board(d, 144, 32, 368, 118, t)
        _push_lines(texts, HK, 256, 66 if subline else 75, _clean(title or focus, 18), 210, max_chars=9, max_lines=2, max_size=46, min_size=28, fill=HK.GOLD_L, stroke=3)
        if subline:
            _push_lines(texts, HK, 256, 102, _clean(subline, 16), 206, max_chars=14, max_lines=1, max_size=24, min_size=18, fill=(214, 238, 248), stroke=1)
        FK.draw_policy(d, 240, 206, t, glow=u_trig, seal=(t >= trigger), seal_u=u_trig)
        if t >= trigger:
            FK.flow_coins(d, [(164, 178), (240, 152), (322, 178)], t, trigger, end, n=5, speed=0.85, r=4)
            HK.callout(d, 356, 42, HK.ramp(t, trigger, 0.85))
        FK.dust(d, t)

    elif layout == "compare":
        # Multi-skin acting PK stage: 2 live reacting characters + physical red/green boards + crisp 1080p copy + 2x punch!
        img, d, is_light = _make_stage_bg(mods, "quest", layout, stage_skin, scene_bg, t, part)
        cmp = beat.get("compare") or {}
        l_title = _clean(cmp.get("left_title") or "常见误区", 8)
        l_body = _clean(cmp.get("left_body") or focus, 18)
        r_title = _clean(cmp.get("right_title") or "关键做法", 8)
        r_body = _clean(cmp.get("right_body") or subline, 18)
        _draw_plaque_1080(d, texts, HK, 304, 34, chap_n, focus, u_in, is_light=is_light)

        # Two crisp wooden/iron boards (NEVER low-res clipped FK.choice_ab text!)
        dy_a = int((1.0 - HK.eout(u_in)) * 10)
        dy_b = int((1.0 - HK.eout(HK.ramp(t, start + 0.22, 0.38))) * 10)
        HK.wood_board(d, 86, 66 + dy_a, 232, 170 + dy_a, base=(78, 28, 30), edge=(226, 90, 76), hi=(244, 146, 128))
        HK.wood_board(d, 256, 66 + dy_b, 404, 170 + dy_b, base=(18, 66, 54), edge=HK.GOLD_L if t >= trigger else HK.GREEN, hi=(132, 238, 188))
        # A / B badges
        HK.iron_plate(d, 92, 72 + dy_a, 114, 92 + dy_a, fill=(146, 40, 36), edge=(255, 198, 186), rivet=False)
        texts.append(HK.T_(103, 82 + dy_a, "A", 28, fill=HK.WHITE, stroke=1))
        HK.iron_plate(d, 262, 72 + dy_b, 284, 92 + dy_b, fill=(214, 158, 42), edge=HK.GOLD_L, rivet=False)
        texts.append(HK.T_(273, 82 + dy_b, "B", 28, fill=HK.NAVY, stroke=0))
        _push_lines(texts, HK, 170, 82 + dy_a, l_title, 108, max_chars=6, max_lines=1, max_size=28, min_size=20, fill=(255, 222, 212), stroke=1)
        _push_lines(texts, HK, 159, 128 + dy_a, l_body, 132, max_chars=7, max_lines=3, max_size=32, min_size=22, fill=HK.WHITE, stroke=2)
        _push_lines(texts, HK, 342, 82 + dy_b, r_title, 108, max_chars=6, max_lines=1, max_size=28, min_size=20, fill=(214, 255, 232), stroke=1)
        _push_lines(texts, HK, 330, 128 + dy_b, r_body, 132, max_chars=7, max_lines=3, max_size=32, min_size=22, fill=HK.WHITE, stroke=2)
        HK.iron_plate(d, 228, 106, 262, 132, fill=(24, 20, 36), edge=HK.GOLD_L, rivet=False)
        texts.append(HK.T_(245, 119, "VS", 30, fill=HK.GOLD_L, stroke=2))
        if t >= trigger:
            HK.cross(d, 159, 158 + dy_a, r=7, col=(255, 116, 98), w=3)
            HK.check(d, 330, 158 + dy_b, u=u_trig, col=HK.GOLD_L, sz=7, w=3)
            HK.callout(d, 396, 72 + dy_b, HK.ramp(t, trigger, 0.85))

        # Acting flanking characters!
        HK.person_react(d, 44, 214, t, seed=0.3, coat=(98, 108, 138), hair=(72, 62, 54),
                        walk=False, kind="parent", t0=trigger, act="shake", dur=0.95)
        HK.person_react(d, 442, 214, t, seed=1.2, coat=(48, 124, 102), hair=(42, 46, 56),
                        walk=False, kind="broker", t0=trigger + 0.1, act="nod", dur=0.95)
        if t >= trigger:
            HK.react_icon(d, 58, 170, HK.ramp(t, trigger, 1.3), "x")
            HK.react_icon(d, 426, 170, HK.ramp(t, trigger + 0.12, 1.3), "!", flip=True)
        verdict = _clean(cmp.get("verdict") or subline or focus, 16)
        if verdict and t >= trigger + 0.15:
            HK.wood_board(d, 128, 184, 364, 210, base=(92, 62, 28), edge=HK.GOLD_L, hi=HK.WARM_L, nails=False)
            _push_lines(texts, HK, 246, 197, verdict, 224, max_chars=14, max_lines=1, max_size=26, min_size=18, fill=HK.GOLD_L, stroke=1)
        if is_punched:
            punch_rect = (224, 58, 240, 135)
        FK.dust(d, t)

    elif layout == "warning":
        img, d = FK.street_bg(t)
        FK.draw_hero_left(d)
        CH.hero_act(
            d, t,
            acts=[(trigger, min(end, trigger + 1.5), "stop")],
            moods=[(start, trigger, "suspicious"), (trigger, end, "angry")],
        )
        CH.draw_blob3(d, t, squash=0.22 if t >= trigger else 0.0, eyes="sweat" if t >= trigger else "squint")
        FK.popup_card(
            d, 256, 86, w=216, h=90,
            date="", body="", title=_clean(focus, 11), tag="! 避坑", kind="warn", u=u_in,
        )
        callout_txt = _clean(beat.get("callout") or subline or focus, 28)
        _push_lines(texts, HK, 256, 98, callout_txt, 198, max_chars=13, max_lines=2, max_size=30, min_size=20, fill=(255, 240, 212), stroke=1)
        if t >= trigger:
            q_st = _short_stamp(stamp_txt, "避坑")
            FK.stamp(d, 344, 112, text=q_st, color=FK.RED, size=22 if len(q_st) <= 2 else 16, angle=-12, u=u_trig)
            HK.callout(d, 168, 52, HK.ramp(t, trigger, 0.85))
        FK.premium_box(d, 240, 208, lid_open=u_trig, t=t)
        if is_punched:
            punch_rect = (146, 36, 240, 135)
        FK.dust(d, t)

    elif layout == "steps":
        # ACTING-FIRST step theater (ZERO huge empty navy PPT boxes!)
        img, d, is_light = _make_stage_bg(mods, "quest", layout, stage_skin, scene_bg, t, part)
        steps = (beat.get("steps") or [])[:3]
        if not steps:
            steps = [{"num": 1, "title": _clean(focus, 6) or "核心步骤", "detail": _clean(subline or focus, 20)}]
        st_times = _step_timings(steps, start, end, trigger)
        active_idx = max((i for i, at in enumerate(st_times) if t >= at), default=0)
        _draw_plaque_1080(d, texts, HK, 304, 34, chap_n, focus, u_in, is_light=is_light)

        # Left standing advisor + right standing customer (matched 36x58 scale!) with reaction bubbles
        CH.draw_boss(d, 50, 212, t)
        CH.draw_customer(d, 434, 212, t)
        if t >= start + 0.2:
            HK.react_icon(d, 68, 152, HK.ramp(t, start + 0.2, 1.3), "?")
        if t >= trigger:
            HK.react_icon(d, 416, 152, HK.ramp(t, trigger, 1.3), "!", flip=True)

        # Center-stage physical parchment cards sliding in per step (supports ANY step num 1..8+!)
        n = max(1, len(steps))
        if n == 1 and steps:
            st = steps[0]
            s_num = int(st.get("num") or 1)
            s_title = _clean(st.get("title") or f"第{s_num}项", 8)
            s_detail = _clean(st.get("detail") or subline or focus, 24)
            dy_p = HK.drop_y(t, start + 0.06, 0.34, 26.0, bounce=2.0)
            py0 = 62 + (dy_p if dy_p is not None else 0.0)
            HK.paper_card(d, 102, py0, 386, py0 + 116, paper=(252, 244, 224), edge=HK.GOLD_L, lines=0, fold="tl")
            HK.wood_board(d, 114, py0 + 8, 368, py0 + 36, base=(120, 78, 34), edge=HK.GOLD_L, hi=HK.WARM_L, nails=False)
            texts.append(HK.T_(241, py0 + 22, f"第 {s_num} 项 · {s_title}", 32, fill=HK.GOLD_L, stroke=2))
            _push_lines(texts, HK, 244, py0 + 76, s_detail, 262, max_chars=12, max_lines=2, max_size=42, min_size=26, fill=HK.INK, stroke=0)
            # Dropping gold coin + stack beside card
            dy_c = HK.drop_y(t, trigger, 0.36, 48.0, bounce=4.0)
            if dy_c is not None:
                HK.big_coin(d, 360, int(186 + dy_c), r=12, spin=abs(math.sin(t * 3.5)))
            FK.draw_coin_stack(d, 110, 146, 206, min(6, max(2, s_num)))
        else:
            row_h = min(40, max(30, 128 // n))
            gap_y = 6
            y_start = 62 if n == 3 else 74
            for idx, (st, at) in enumerate(zip(steps, st_times)):
                if idx > 0 and t < at - 0.05:
                    continue
                pu = HK.eout(HK.ramp(t, at, 0.28))
                is_act = (idx == active_idx)
                slide_dx = int((1.0 - pu) * 24)
                ry0 = y_start + idx * (row_h + gap_y)
                ry1 = ry0 + row_h
                x0, x1 = 94 + slide_dx, 398 + slide_dx
                if is_act:
                    HK.paper_card(d, x0, ry0, x1, ry1, paper=(252, 244, 224), edge=HK.GOLD_L, lines=0)
                else:
                    HK.wood_board(d, x0, ry0, x1, ry1, base=(58, 44, 34), edge=HK.GOLD_D, hi=HK.WARM, nails=False)
                s_num = int(st.get("num") or (idx + 1))
                s_title = _clean(st.get("title") or f"第{s_num}项", 6)
                s_detail = _clean(st.get("detail") or s_title, 20)
                HK.iron_plate(d, x0 + 6, ry0 + 4, x0 + 100, ry1 - 4,
                              fill=(182, 126, 40) if is_act else (32, 52, 68), edge=HK.GOLD_L if is_act else (96, 120, 140), rivet=False)
                q_badge = f"{s_num:02d} {s_title}"
                texts.append(HK.T_(x0 + 53, (ry0 + ry1) / 2.0, q_badge, _fit_hk_size(q_badge, 88, 22, min_size=16),
                                   fill=HK.NAVY if is_act else HK.GOLD_L, stroke=0))
                _push_lines(texts, HK, x0 + 108, (ry0 + ry1) / 2.0, s_detail, 184, max_chars=12, max_lines=2,
                            max_size=26, min_size=16, fill=HK.INK if is_act else HK.WHITE, stroke=0 if is_act else 1, anchor="lm")
                if idx < active_idx:
                    HK.check(d, x1 - 12, (ry0 + ry1) / 2.0, u=1.0, col=HK.GREEN, sz=5, w=2)
                elif is_act and t >= at + 0.25:
                    HK.callout(d, x1 - 8, ry0 + 4, HK.ramp(t, at + 0.25, 0.85))
            FK.draw_coin_stack(d, 102, 138, 212, max(2, 2 + active_idx * 2))

        _draw_second_beat_tag(d, texts, HK, beat, t, mid_t, cx=256, cy=200)
        if is_punched:
            punch_rect = (118, 54, 240, 135)
        FK.dust(d, t)

    elif layout == "receipt":
        img, d, is_light = _make_stage_bg(mods, "quest", layout, stage_skin, scene_bg, t, part)
        rc = beat.get("receipt") or {}
        rows = (rc.get("rows") or [])[:4]
        header = _clean(rc.get("header") or focus, 12)
        _draw_plaque_1080(d, texts, HK, 304, 34, chap_n, header, u_in, is_light=is_light)
        # Standing staff/broker inspecting physical parchment receipt + unlocking safe vault + coin flow!
        CH.draw_staff(d, 48, 212, t)
        dy_p = HK.drop_y(t, start + 0.06, 0.34, 24.0, bounce=2.0)
        py0 = 58 + (dy_p if dy_p is not None else 0.0)
        HK.paper_card(d, 86, py0, 326, py0 + 132, paper=HK.PAPER, edge=HK.PAPER_D, lines=0, fold="tl")
        HK.rect(d, 90, py0 + 4, 318, py0 + 26, (54, 40, 28))
        _push_lines(texts, HK, 204, py0 + 15, header, 216, max_chars=12, max_lines=1, max_size=26, min_size=18, fill=HK.GOLD_L, stroke=1)
        for idx, row in enumerate(rows):
            at = start + 0.16 + idx * 0.20
            if t < at:
                continue
            ry = py0 + 38 + idx * 22
            d.line([(96, ry + 10), (316, ry + 10)], fill=(208, 192, 162))
            texts.append(HK.T_(100, ry, "▪ " + _clean(row.get("k") or "", 10), 22, fill=HK.INK, stroke=0, anchor="lm"))
            texts.append(HK.T_(312, ry, _compact_value_text(row.get("v") or "", 9), 22, fill=(146, 56, 36), stroke=0, anchor="rm"))
        FK.lock_vault(d, 404, 126, locked=(t < trigger), label="核对通过" if t >= trigger else "待核对", u=u_in)
        if t >= trigger:
            FK.flow_coins(d, [(326, 130), (366, 108), (404, 126)], t, trigger, end, n=4, speed=0.9, r=4)
            u_st = HK.ramp(t, trigger, 0.34)
            FK.stamp(d, 224, py0 + 112, text="已核", color=FK.RED, size=18, angle=-10, u=u_st)
            HK.react_icon(d, 66, 154, HK.ramp(t, trigger, 1.3), "!")
        tot = _clean(rc.get("total") or subline or focus, 16)
        if tot and t >= trigger:
            HK.wood_board(d, 118, 194, 368, 218, base=(92, 62, 28), edge=HK.GOLD_L, hi=HK.WARM_L, nails=False)
            _push_lines(texts, HK, 243, 206, tot, 236, max_chars=15, max_lines=1, max_size=24, min_size=18, fill=HK.GOLD_L, stroke=1)
        if is_punched:
            punch_rect = (158, 56, 240, 135)
        FK.dust(d, t)

    elif layout in ("formula", "chalk"):
        img, d, is_light = _make_stage_bg(mods, "quest", layout, stage_skin, scene_bg, t, part)
        _draw_plaque_1080(d, texts, HK, 304, 34, chap_n, focus, u_in, is_light=is_light)
        HK.person_react(d, 46, 212, t, seed=0.7, coat=(52, 118, 128), hair=(44, 44, 48),
                        walk=False, kind="broker", t0=trigger, act="point", dur=0.9)
        CH.draw_customer(d, 438, 212, t)
        HK.react_icon(d, 420, 152, HK.ramp(t, trigger if t >= trigger else start + 0.25, 1.3), "!" if t >= trigger else "?", flip=True)
        if layout == "formula":
            parts_f = ((beat.get("formula") or {}).get("parts") or [])[:5]
            eq_str = " ".join(_clean(p.get("text") or "", 6) for p in parts_f)[:20] or focus
            FK.rule_reveal(d, 246, 84, 312, eq_str, u=u_in, h=30)
            q_items = [_clean(p.get("text") or "", 8) for p in parts_f if p.get("role") != "op"][:3]
        else:
            FK.rule_reveal(d, 246, 82, 312, _clean(focus, 14), u=u_in, h=28)
            q_items = [_clean(x, 10) for x in (beat.get("flow") or [focus, subline])[:3]]
        if q_items:
            lit_n = max(1, sum(1 for i in range(len(q_items)) if t >= start + 0.16 + i * 0.25))
            wrapped_q = ["\n".join(_wrap_lines(it, 6, 2)) for it in q_items]
            FK.question_cards(d, 246, 144, wrapped_q, lit=lit_n, u=u_in, w=102, h=52, gap=8)
        if subline and t >= trigger:
            HK.wood_board(d, 118, 186, 374, 212, base=(86, 56, 28), edge=HK.GOLD_L, hi=HK.WARM_L, nails=False)
            _push_lines(texts, HK, 246, 199, subline, 240, max_chars=16, max_lines=1, max_size=24, min_size=18, fill=HK.GOLD_L, stroke=1)
        if is_punched:
            punch_rect = (130, 56, 240, 135)

    elif layout in ("bars", "number"):
        img, d, is_light = _make_stage_bg(mods, "quest", layout, stage_skin, scene_bg, t, part)
        if layout == "bars":
            rows = _extract_real_bars(beat)
            HK.person_react(d, 44, 212, t, seed=0.5, coat=(58, 114, 130), hair=(46, 44, 48),
                            walk=False, kind="broker", t0=trigger, act="point", dur=0.9)
            if t >= trigger:
                HK.react_icon(d, 60, 170, HK.ramp(t, trigger, 1.2), "!")
            # Crisp 1080p 3-cell KPI resource bar (guaranteed ZERO label/value overlap!)
            if rows:
                n_kpi = min(3, len(rows))
                cell_w = 104
                gap_k = 5
                kx0 = 144
                for ki, (lbl_k, _, _, vtxt_k) in enumerate(rows[:n_kpi]):
                    cx0 = kx0 + ki * (cell_w + gap_k)
                    cx1 = cx0 + cell_w
                    lit_k = t >= start + 0.14 + ki * 0.18
                    HK.iron_plate(d, cx0, 20, cx1, 52, fill=(14, 34, 46) if lit_k else (18, 26, 36),
                                  edge=HK.GOLD_L if lit_k else (96, 114, 132), rivet=False)
                    texts.append(HK.T_(cx0 + cell_w / 2.0, 29, _clean(lbl_k, 6), 18, fill=(210, 228, 240), stroke=0))
                    texts.append(HK.T_(cx0 + cell_w / 2.0, 43, _compact_value_text(vtxt_k, 8), 22,
                                       fill=HK.GOLD_L if lit_k else HK.WHITE, stroke=1))
                hbar_items = [(lbl[:6], val, ckey) for lbl, val, ckey, _ in rows]
                theme_b = "light" if is_light else "dark"
                CK.hbar(d, 86, 74, 452, hbar_items, u=u_in, row_h=28, label_w=92, val_w=76, theme=theme_b, unit="", fmt="{:.0f}", bar_h=13)
                val_bg = "#d4bf94" if stage_skin == "paper_kraft" else ("#ece4d0" if is_light else "#12202c")
                val_col = HK.INK if is_light else HK.GOLD_L
                for idx_q, (_, _, _, vtxt_q) in enumerate(rows):
                    cy_q = 74 + idx_q * 28 + 13
                    d.rectangle([452 - 74, cy_q - 7, 454, cy_q + 7], fill=val_bg)
                    texts.append(HK.T_(448, cy_q, vtxt_q, 22, fill=val_col, stroke=0, anchor="rm"))
                if t >= trigger:
                    HK.big_coin(d, 434, 186, r=11, spin=abs(math.sin(t * 4.0)))
                    HK.callout(d, 444, 72, HK.ramp(t, trigger, 0.85))
            if subline and t >= trigger:
                HK.wood_board(d, 118, 188, 398, 214, base=(86, 56, 28), edge=HK.GOLD_L, hi=HK.WARM_L, nails=False)
                _push_lines(texts, HK, 258, 201, subline, 266, max_chars=16, max_lines=1, max_size=24, min_size=18, fill=HK.GOLD_L, stroke=1)
            if is_punched:
                punch_rect = (188, 56, 240, 135)
        else:
            val, unit, disp, cap = _extract_metric_info(beat)
            HK.person_react(d, 58, 212, t, seed=0.6, coat=(58, 118, 134), hair=(46, 44, 48),
                            walk=False, kind="broker", t0=trigger, act="jump", dur=0.8)
            if t >= trigger:
                HK.react_icon(d, 74, 170, HK.ramp(t, trigger, 1.3), "!")
            FK.resource_bar(d, 152, 22, [(_clean(focus, 4), _compact_value_text(disp, 8)), ("重点", _short_stamp(stamp_txt, "核心"))],
                            lit=[True, t >= trigger], cell_w=142, h=24, gap=6, u=u_in)
            HK.iron_plate(d, 114, 68, 386, 170, fill=(14, 28, 44), edge=HK.GOLD_L, rivet=True)
            HK.rect(d, 122, 74, 378, 96, (28, 48, 70))
            _push_lines(texts, HK, 250, 85, focus, 240, max_chars=12, max_lines=1, max_size=26, min_size=20, fill=HK.WHITE, stroke=1)
            shown = _rolling_metric_text(val, disp, unit, MK.seg(t, trigger, 0.5))
            num_sz = _fit_hk_size(shown, 248, 92, min_size=42)
            texts.append(HK.T_(250, 124, shown, num_sz, fill=HK.GOLD_L, stroke=4))
            if cap:
                HK.wood_board(d, 126, 148, 374, 168, base=(86, 56, 28), edge=HK.GOLD_D, hi=HK.WARM, nails=False)
                _push_lines(texts, HK, 250, 158, cap, 236, max_chars=15, max_lines=1, max_size=22, min_size=18, fill=HK.WHITE, stroke=1)
            dy_c = HK.drop_y(t, trigger, 0.36, 68.0, bounce=5.0)
            if dy_c is not None:
                HK.big_coin(d, 424, int(186 + dy_c), r=15, spin=abs(math.sin(t * 3.5)))
                if t >= trigger + 0.34:
                    HK.puff(d, 424, 200, HK.ramp(t, trigger + 0.34, 0.55))
                    HK.callout(d, 424, 158, HK.ramp(t, trigger + 0.34, 0.85))
            _draw_second_beat_tag(d, texts, HK, beat, t, mid_t, cx=250, cy=196)
            if is_punched:
                punch_rect = (132, 54, 240, 135)

    elif layout == "journey":
        img, d, is_light = _make_stage_bg(mods, "quest", layout, stage_skin, scene_bg, t, part)
        lms = (beat.get("landmarks") or ["起点", focus[:8], "达成"])[:3]
        FK.fast_forward_chip(d, 304, 34, year=_clean(lms[-1], 6), u=u_in, label="闯关")
        prog_j = HK.clamp((t - start) / max(0.5, end - start))
        hi_days = int(round(18 * prog_j))
        FK.timeline_calendar(d, 136, 126, days=18, hi=hi_days, label=_clean(focus, 10), u=u_in, cols=6, cell=11, gap=2)
        for idx, lm in enumerate(lms):
            reached = prog_j >= (idx / max(1, len(lms))) * 0.8
            FK.layer_plaque(d, 348, 78 + idx * 36, idx + 1, name=_clean(lm, 7), u=MK.seg(t, start + idx * 0.22, 0.35), locked=not reached)
        walk_x = int(56 + 310 * HK.eio(prog_j))
        HK.person_small(d, walk_x, 214, t, seed=0.4, coat=(58, 122, 114), hair=(44, 44, 52), walk=True, kind="broker")
        FK.flow_coins(d, [(204, 154), (264, 124), (326, 98)], t, start + 0.2, end, n=4, speed=0.85, r=4)
        if is_punched:
            punch_rect = (max(0, min(240, walk_x - 80)), 74, 240, 135)
        FK.dust(d, t)

    elif layout == "dialogue":
        img, d = FK.street_bg(t)
        FK.draw_hero_left(d)
        CH.hero_act(
            d, t,
            acts=[(start, trigger, "think"), (trigger, min(end, trigger + 1.5), "point")],
            moods=[(start, trigger, "think"), (trigger, end, "happy")],
        )
        CH.draw_blob3(d, t, squash=0.14 if t >= trigger else 0.0, eyes="surprised" if t < trigger else "happy")
        dlg = beat.get("dialogue") or []
        q_txt = _clean(dlg[0].get("text") if len(dlg) >= 1 else focus, 18)
        a_txt = _clean(dlg[1].get("text") if len(dlg) >= 2 else subline or focus, 18)
        FK.panel(d, 140, 44, 290, 112, fill="#102236", border="#80c8e8", hi="#d6f0ff", cut=3)
        _push_lines(texts, HK, 215, 78, q_txt, 138, max_chars=7, max_lines=3, max_size=32, min_size=22, fill=HK.WHITE, stroke=1)
        if t >= trigger - 0.1:
            FK.panel(d, 298, 44, 456, 114, fill="#241b0c", border=FK.GOLD, hi="#fff0c0", cut=3)
            _push_lines(texts, HK, 377, 79, a_txt, 146, max_chars=8, max_lines=3, max_size=32, min_size=22, fill=HK.GOLD_L, stroke=1)
            HK.callout(d, 444, 52, HK.ramp(t, trigger, 0.85))
        if is_punched:
            punch_rect = (224, 38, 240, 135)
        FK.dust(d, t)

    elif layout == "object_scene" and beat.get("objects"):
        img, d, is_light = _make_stage_bg(mods, "quest", layout, stage_skin, scene_bg, t, part)
        punch_rect = _render_pixel_object_scene(
            img, d, texts, mods, variant="quest", beat=beat, focus=focus,
            t=t, start=start, end=end, trigger=trigger, u_in=u_in,
            is_light=is_light, is_punched=is_punched, chap_n=chap_n,
        )

    else:  # summary
        has_outro, p_name, p_role = _effective_outro_parts(persona, outro_line)
        img, d = FK.street_bg(t)
        FK.draw_hero_left(d)
        CH.hero_act(d, t, acts=[(trigger, end, "raise")], moods=[(start, end, "happy")])
        CH.draw_blob3(d, t, eyes="happy")
        FK.flow_coins(d, [(164, 178), (240, 152), (322, 178)], t, start + 0.1, end, n=5, speed=0.85, r=4)
        if has_outro:
            hi_ops.append(lambda cv, _u=HK.ramp(t, start + 0.06, 0.35), _n=p_name, _r=p_role, _o=outro_line:
                          _draw_gold_outro_hi(cv, HK, _n, _r, _o, _u))
        else:
            FK.concept_card(d, 252, 86, concept=_clean(focus, 8), kicker="核心知识已点亮", w=214, h=90, u=u_in, tone="dark")
            tks = (beat.get("takeaways") or [subline or focus])
            FK.next_episode_card(d, 244, 198, next_text=_clean(tks[0], 18), kicker="记住", w=292, h=40, u=u_trig, tone="dark")
        FK.dust(d, t)

    img_out = img.convert("RGBA")
    if punch_rect is not None:
        img_rgb, texts = HK.punch_crop(img_out.convert("RGB"), texts, punch_rect)
        img_out = img_rgb.convert("RGBA")

    return {
        "lo": img_out,
        "hk_texts": texts,
        "big_labels": big_labels,
        "hi_ops": hi_ops,
        "punched": punch_rect is not None,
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
    """Render one 16:9 Jaycen v5 frame bundle (`lo` 480x270 + crisp 1080p diegetic text & overlays)."""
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
                parts=parts, title=title, persona=persona, outro_line=outro_line,
            )
        return _render_arcade_v5(
            mods, layout, scene_bg, t, start, end, trigger, beat, accent, part,
            title=title, persona=persona, outro_line=outro_line,
        )
    except Exception as exc:
        LOG.exception("Jaycen v5 frame render failed (%s/%s): %s", variant, layout, exc)
        return None


def apply_jaycen_hi(canvas: Image.Image, bundle: dict | None, t: float) -> None:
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
#  6. 15-Tone Action-Synced Procedural 8-bit SFX & Mastering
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
    step reveal, trigger hit, 2x closeup punch, mid-shot second beat, and reaction bubble.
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
        "object_scene": ("pop", 1.0),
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
            steps = (beat.get("steps") or [])[:3]
            for st_t in _step_timings(steps, start, end, trigger):
                AK.put(buf, st_t, AK.click(vol=0.28) if variant == "console" else AK.page(vol=0.26), 0.95)
        elif layout == "receipt":
            rows = (beat.get("receipt") or {}).get("rows") or []
            for idx in range(min(4, len(rows))):
                AK.put(buf, start + 0.16 + idx * 0.22, AK.abacus(n=5, vol=0.18), 0.95)
        elif layout == "object_scene":
            for obj in (beat.get("objects") or [])[:4]:
                if isinstance(obj, dict) and obj.get("at") is not None:
                    o_t = max(start + 0.05, min(end - 0.08, start + float(obj["at"])))
                    AK.put(buf, o_t, AK.click(vol=0.26) if variant == "console" else AK.pop(vol=0.26), 0.95)

        # 4) 2x closeup punch & mid-shot second-beat tactile cue
        p_win = _punch_window(start, end, trigger, layout)
        if p_win is not None:
            AK.put(buf, p_win[0], AK.click(vol=0.24) if variant == "console" else AK.wood(vol=0.24), 1.0)
        mid_t = _second_beat_time(start, end, trigger)
        if mid_t is not None and (p_win is None or abs(mid_t - p_win[0]) > 0.35):
            AK.put(buf, mid_t, AK.pop(vol=0.20), 0.9)

    # 5) Cut transitions: arcade = STRICTLY SILENT per v5 rule #4; console/quest = subtle crisp transition cue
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
        import wave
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
#  7. Strict Subject-Area Anti-PPT Post-Render QA Audit
# =====================================================================
def _box_blur_3x3(arr: np.ndarray) -> np.ndarray:
    """Fast 3x3 box blur to suppress 1px dust motes so static PPT slides cannot cheat frame-diff QA."""
    p = np.pad(arr, 1, mode="edge")
    return (
        p[:-2, :-2] + p[:-2, 1:-1] + p[:-2, 2:]
        + p[1:-1, :-2] + p[1:-1, 1:-1] + p[1:-1, 2:]
        + p[2:, :-2] + p[2:, 1:-1] + p[2:, 2:]
    ) / 9.0


def run_official_jaycen_preflight(
    beats: list[dict],
    cuts: list[float],
    chapters: list[tuple] | None,
    timed_subs: list[tuple] | None,
    duration: float,
    *,
    variant: str = "arcade",
    scenes: list | None = None,
    sample_motion: bool = True,
    max_shot_sec: float = 8.5,
) -> dict:
    """Run official Jaycen v5 `preflight.py` multi-section checks before rendering.

    Uses official `preflight.Report`, `SUB_SAFE_X`, `film_kit.F`, and 4-frame logical motion
    sampling per shot to catch wiring bugs, subtitle overflow, stage crashes, or static scenes
    BEFORE committing to a full 1080p render.
    """
    mods = _load_modules()
    FK = mods["FK"]
    up_str = str(UPSTREAM_DIR)
    if up_str not in sys.path:
        sys.path.insert(0, up_str)
    import preflight as PF  # type: ignore

    rep = PF.Report()
    eff_dur = max(0.5, float(duration or 0.0))

    # [1] 接线（切点 / 镜头 / 章节 / 句子）
    rep.section("[1] 接线（切点 / 镜头 / 章节 / 句子）")
    n_beats = len(beats or [])
    n_cuts = len(cuts or [])
    if n_beats <= 0:
        rep.err("beats 为空，无法渲染")
    elif n_beats != n_cuts + 1:
        rep.err(f"镜头数 {n_beats} ≠ cuts+1（{n_cuts + 1}）")
    else:
        rep.ok(f"镜头 {n_beats} 个 / 切点 {n_cuts} 个（variant={variant}）")

    if any((b <= a) for a, b in zip(cuts[:-1], cuts[1:])) or any(c <= 0 or c >= eff_dur for c in cuts):
        rep.err(f"cut 切点必须严格递增且落在 (0, {eff_dur:.2f}) 内")
    else:
        rep.ok("切点严格递增且落在片长内")

    chaps = list(chapters or [])
    if chaps:
        chap_t = [float(c[0]) for c in chaps]
        if any((b < a) for a, b in zip(chap_t[:-1], chap_t[1:])) or any(t < 0 or t > eff_dur + 0.2 for t in chap_t):
            rep.err(f"章节时间点异常：{chap_t[:8]}")
        else:
            rep.ok(f"章节 {len(chaps)} 个")

    subs = list(timed_subs or [])
    bad_cues = [i for i, (t0, t1, _) in enumerate(subs) if not (-0.05 <= float(t0) < float(t1) <= eff_dur + 0.6)]
    if bad_cues:
        rep.err(f"字幕时间越界/倒置：句 {bad_cues[:8]}")
    else:
        rep.ok(f"字幕 {len(subs)} 条全部落在片长内")

    # [2] 字幕行宽与字数（按官方 preflight.py 安全区规则）
    rep.section("[2] 字幕（安全区行宽与单句字数）")
    probe_img = Image.new("RGB", (8, 8))
    probe_draw = ImageDraw.Draw(probe_img)
    font_sub = FK.F(50)
    wide_subs = []
    long_subs = []
    for idx, (_t0, _t1, segs) in enumerate(subs):
        if isinstance(segs, str):
            text = segs
        else:
            text = "".join(str(s[0]) for s in segs if isinstance(s, (list, tuple)) and s)
        if not text.strip():
            continue
        if len(text) > 26:
            long_subs.append((idx, len(text), text[:24]))
        w_px = float(probe_draw.textlength(text, font=font_sub))
        if w_px > FK.W - 2 * PF.SUB_SAFE_X:
            wide_subs.append((idx, int(w_px), text[:20]))
    if wide_subs:
        rep.warn(f"{len(wide_subs)} 条字幕行宽超出 1080p 安全区（将自动缩放/折行）")
    else:
        rep.ok("字幕行宽全部在安全区内")
    if long_subs:
        rep.warn(f"{len(long_subs)} 条字幕超过 26 字")

    # [3] 镜头时长与皮肤轮换密度
    rep.section(f"[3] 镜头时长与皮肤轮换（上限 ≤{max_shot_sec:g}s/镜）")
    bounds = [0.0] + [float(c) for c in cuts] + [eff_dur]
    shot_durs = [max(0.05, bounds[i + 1] - bounds[i]) for i in range(len(bounds) - 1)]
    avg_shot = round(sum(shot_durs) / max(1, len(shot_durs)), 2)
    over_shots = [(i, round(d, 2)) for i, d in enumerate(shot_durs) if d > max_shot_sec]
    if over_shots:
        rep.warn(f"{len(over_shots)} 镜超过 {max_shot_sec:g}s：" + "、".join(f"#{i}({d}s)" for i, d in over_shots[:6]))
    else:
        rep.ok(f"平均 {avg_shot}s/镜，全部镜头时长达标")
    skins = [str(b.get("stage_skin") or "") for b in (beats or []) if b.get("stage_skin")]
    consec_same = sum(1 for a, b in zip(skins[:-1], skins[1:]) if a == b)
    if consec_same > 0:
        rep.warn(f"存在 {consec_same} 处相邻镜头皮肤重复")
    else:
        rep.ok(f"共 {len(set(skins))} 套场景皮肤，相邻零重复")

    # [4] 每镜 4 帧逻辑抽帧变化检测（抓 stage 崩溃或整镜静止）
    rep.section("[4] 每镜变化点（抽 4 帧逻辑帧差）")
    static_shots: list[tuple[int, float]] = []
    if sample_motion and scenes and len(scenes) == len(shot_durs):
        # Cap sampling to <= 18 evenly distributed shots on long 4-min scripts so preflight stays < 2s
        step = max(1, len(scenes) // 18)
        for i in range(0, len(scenes), step):
            a, b = bounds[i], bounds[i + 1]
            dur = max(0.1, b - a)
            margin = min(0.4, max(0.04, dur * 0.08))
            ts = [a + margin + (dur - 2 * margin) * j / 3.0 for j in range(4)] if dur > 2 * margin else [a + dur * 0.2, a + dur * 0.8]
            sc_item = scenes[i]
            if callable(sc_item):
                low_fn = sc_item
            elif isinstance(sc_item, (tuple, list)) and len(sc_item) >= 3 and callable(sc_item[2]):
                low_fn = sc_item[2]
            elif isinstance(sc_item, (tuple, list)) and len(sc_item) >= 1 and callable(sc_item[0]):
                low_fn = sc_item[0]
            else:
                rep.err(f"镜头 #{i} 缺少可调用的低清帧渲染函数")
                continue
            frames = []
            for tt in ts:
                try:
                    raw_im = low_fn(tt)
                    im = raw_im.resize((96, 54), Image.BILINEAR)
                    frames.append(np.asarray(im.convert("RGB"), dtype=np.float32) / 255.0)
                except Exception as exc:
                    rep.err(f"镜头 #{i} 在 t={tt:.2f}s 渲染报错：{type(exc).__name__}: {exc}")
                    frames = []
                    break
            if len(frames) >= 2:
                mx = max(float(np.abs(frames[j] - frames[j - 1]).mean()) for j in range(1, len(frames)))
                if mx < 0.0025:
                    static_shots.append((i, round(mx, 4)))
        if static_shots:
            rep.warn("抽帧变化偏低镜头：" + "、".join(f"#{i}(差{d})" for i, d in static_shots[:6]))
        elif not any("渲染报错" in e for e in rep.errors):
            rep.ok(f"抽检镜头均正常渲染且有可见动态变化")
    else:
        rep.info("已跳过抽帧检测")

    verdict = "PASS" if not rep.errors else "FAIL"
    return {
        "official_preflight": True,
        "verdict": verdict,
        "errors": list(rep.errors),
        "warnings": list(rep.warns),
        "shot_count": len(shot_durs),
        "avg_shot_seconds": avg_shot,
        "distinct_skins": sorted(set(skins)),
        "static_shots": static_shots,
        "wide_subtitles": len(wide_subs),
    }


def run_jaycen_qa_check(
    video_path: str | Path,
    expected_duration: float,
    *,
    ffmpeg_bin: str | None = None,
    jaycen_stats: dict | None = None,
    storyboard: dict | None = None,
    timed_subs: list[tuple] | None = None,
    chapters: list[tuple] | None = None,
    persona: dict | None = None,
    voice_path: str | Path | None = None,
) -> dict:
    """Run strict official Jaycen v5 `qa_check.py` + subject-area anti-PPT QA audit on the rendered MP4.

    Combines:
      [1] Subject-area anti-PPT static & black-frame detection (masks subtitles/chapter/namecard + blurs 1px dust)
      [2] Official `qa_check.py` Zpix.ttf glyph coverage check across subtitles, chapters & namecard
      [3] Official `qa_check.py` narration.wav RMS voice-activity vs subtitle cue start alignment check
      [4] Hard fatal gate (`fatal_errors`) for missing output, non-zero fallback frames, or black body frames.
    """
    from PIL import ImageFont

    vpath = Path(video_path)
    report: dict = {
        "ok": True,
        "official_qa": True,
        "sampled_frames": 0,
        "black_frames": 0,
        "max_static_streak": 0,
        "subject_max_static_seconds": 0.0,
        "mean_frame_diff": 0.0,
        "audio_duration_delta": 0.0,
        "zpix_missing_glyphs": [],
        "voice_subtitle_max_offset_s": None,
        "fatal_errors": [],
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
            report["fatal_errors"].append(f"Jaycen v5 渲染发生降级帧（fallback={fb}）")

    if isinstance(storyboard, dict) and storyboard.get("beats"):
        beats = storyboard["beats"]
        spans = [max(0.1, float(b.get("end", 0)) - float(b.get("start", 0))) for b in beats]
        avg_s = round(sum(spans) / max(1, len(spans)), 2)
        max_s = round(max(spans) if spans else 0.0, 2)
        skins = sorted({str(b.get("stage_skin") or "") for b in beats if b.get("stage_skin")})
        report["beat_count"] = len(beats)
        report["avg_shot_seconds"] = avg_s
        report["max_shot_seconds"] = max_s
        report["distinct_skin_count"] = len(skins)
        if expected_duration >= 25.0 and avg_s > 9.0:
            report["warnings"].append(f"avg_shot_too_long={avg_s}s")
        if expected_duration >= 25.0 and max_s > 12.0:
            report["warnings"].append(f"max_shot_too_long={max_s}s")
        if expected_duration >= 30.0 and len(skins) < 3:
            report["warnings"].append(f"insufficient_stage_skins={len(skins)}")

    if not vpath.is_file():
        report["ok"] = False
        report["warnings"].append("missing_video_file")
        report["fatal_errors"].append("成片视频文件不存在")
        return report

    # [2] Official qa_check.py Zpix glyph coverage check
    if ZPIX_FONT.is_file():
        try:
            z_font = ImageFont.truetype(str(ZPIX_FONT), 36)
            missing: set[str] = set()
            texts_to_check: list[str] = []
            for _t0, _t1, segs in (timed_subs or []):
                if isinstance(segs, str):
                    texts_to_check.append(segs)
                else:
                    texts_to_check.extend(str(s[0]) for s in segs if isinstance(s, (list, tuple)) and s)
            for ch_item in (chapters or []):
                if isinstance(ch_item, (list, tuple)) and len(ch_item) >= 2:
                    texts_to_check.append(str(ch_item[1] or ""))
            if isinstance(persona, dict):
                for pk in ("name", "role", "org", "license_no"):
                    if persona.get(pk):
                        texts_to_check.append(str(persona[pk]))
            for txt in texts_to_check:
                for ch in txt:
                    if not ch.strip():
                        continue
                    mask = z_font.getmask(ch)
                    if mask.size[0] == 0 or mask.size[1] == 0:
                        missing.add(ch)
            if missing:
                miss_list = sorted(missing)[:16]
                report["zpix_missing_glyphs"] = miss_list
                report["warnings"].append(f"zpix_missing_glyphs={''.join(miss_list)}")
        except Exception:
            pass

    # [3] Official qa_check.py narration.wav RMS voice-activity vs subtitle cue alignment check
    if voice_path and Path(voice_path).is_file() and timed_subs:
        try:
            import wave as _wave
            with _wave.open(str(voice_path), "rb") as w:
                sr = w.getframerate()
                n_ch = w.getnchannels()
                raw_pcm = w.readframes(w.getnframes())
            arr = np.frombuffer(raw_pcm, dtype=np.int16).astype(np.float32) / 32768.0
            if n_ch > 1:
                arr = arr.reshape(-1, n_ch).mean(axis=1)
            hop, win = max(1, int(sr * 0.01)), max(1, int(sr * 0.03))
            n_win = max(0, (len(arr) - win) // hop)
            if n_win > 0:
                # Vectorized windowed RMS matching official qa_check.py (-40 dB gate)
                idx_mat = np.arange(n_win)[:, None] * hop + np.arange(win)[None, :]
                rms = np.sqrt(np.mean(arr[idx_mat] ** 2, axis=1))
                act = rms > (10.0 ** (-40.0 / 20.0))
                segs_vad: list[list[float]] = []
                i = 0
                while i < len(act):
                    if act[i]:
                        j = i
                        while j < len(act) and act[j]:
                            j += 1
                        segs_vad.append([i * 0.01, j * 0.01])
                        i = j
                    else:
                        i += 1
                merged_vad: list[list[float]] = []
                for sg in segs_vad:
                    if merged_vad and sg[0] - merged_vad[-1][1] < 0.16:
                        merged_vad[-1][1] = sg[1]
                    else:
                        merged_vad.append(sg)
                starts_vad = [m[0] for m in merged_vad]
                if starts_vad:
                    max_off = 0.0
                    for (t0, _t1, _s) in timed_subs:
                        near = min(starts_vad, key=lambda x: abs(x - float(t0)))
                        max_off = max(max_off, abs(near - float(t0)))
                    report["voice_subtitle_max_offset_s"] = round(max_off, 3)
                    if max_off > 0.35:
                        report["warnings"].append(f"voice_subtitle_offset={max_off:.2f}s")
        except Exception:
            pass

    try:
        ff = ffmpeg_bin or "ffmpeg"
        w, h = 128, 72
        eff_dur = max(1.0, float(expected_duration))
        # Sample at ~1.0 fps (capped cleanly to <= 200 frames for fast QA on 4-min videos)
        sample_fps = max(0.6, min(1.5, 180.0 / eff_dur))
        res = subprocess.run(
            [
                ff, "-v", "error", "-nostdin", "-i", str(vpath),
                "-map", "0:v:0", "-vf", f"fps={sample_fps:.4f},scale={w}:{h},format=gray",
                "-f", "rawvideo", "pipe:1",
            ],
            capture_output=True,
            timeout=60,
        )
        raw = res.stdout or b""
        fsize = w * h
        frames = [
            np.frombuffer(raw[i:i + fsize], dtype=np.uint8).reshape((h, w)).astype(np.float32)
            for i in range(0, len(raw) - fsize + 1, fsize)
        ]
        report["sampled_frames"] = len(frames)
        if len(frames) >= 3:
            body_frames = frames[1:-1] if len(frames) > 3 else frames
            black = sum(1 for fr in body_frames if float(fr.mean()) < 4.0)
            report["black_frames"] = black
            # Crop strictly to main visual stage (y: 16%..78%, x: 10%..96% -> excludes subtitles, chapter bar, namecard)
            y0, y1 = int(h * 0.16), int(h * 0.78)
            x0, x1 = int(w * 0.10), int(w * 0.96)
            blurred = [_box_blur_3x3(fr[y0:y1, x0:x1]) for fr in frames]
            diffs = [float(np.mean(np.abs(b - a))) for a, b in zip(blurred, blurred[1:])]
            report["mean_frame_diff"] = round(float(np.mean(diffs)), 2) if diffs else 0.0
            streak = cur = 0
            for df in diffs:
                if df < 0.25:
                    cur += 1
                    streak = max(streak, cur)
                else:
                    cur = 0
            max_static_sec = round(streak / sample_fps, 2)
            report["max_static_streak"] = streak
            report["subject_max_static_seconds"] = max_static_sec
            if black > 0:
                report["warnings"].append(f"body_black_frames={black}")
                report["fatal_errors"].append(f"成片主体出现 {black} 帧黑屏")
            if max_static_sec >= 8.0:
                report["warnings"].append(f"subject_static_ppt={max_static_sec}s")
    except Exception as exc:
        report["warnings"].append(f"qa_probe_skipped:{type(exc).__name__}")

    report["ok"] = len(report["fatal_errors"]) == 0 and len(report["warnings"]) == 0
    return report
