"""Built-in Pillow + PyAV 12-style Lanshu visual explainer renderer.

Used automatically on headless servers where HyperFrames + Chromium are not
installed, reading authentic colour tokens directly from the 12 upstream kit
stylesheets under `scripts/lanshu_upstream/kits/`.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
import re
import sys

import numpy as np
from PIL import Image, ImageDraw

if __package__:
    from .lanshu_runtime import OUTRO_TAIL_SECONDS, SOURCES, UPSTREAM_STYLES
    from .pixel_video import display_text, read_caption_rows, wrap
    from .pyav_media import (
        encode_video_pyav,
        load_font,
        media_ready,
        read_wav_stereo_float,
    )
    from .video_schemes import LANSHU_STYLES, render_options
else:
    from lanshu_runtime import OUTRO_TAIL_SECONDS, SOURCES, UPSTREAM_STYLES
    from pixel_video import display_text, read_caption_rows, wrap
    from pyav_media import (
        encode_video_pyav,
        load_font,
        media_ready,
        read_wav_stereo_float,
    )
    from video_schemes import LANSHU_STYLES, render_options


_HEX_RE = re.compile(r'--kit-([a-z0-9-]+)\s*:\s*(#[0-9a-fA-F]{6})\b')


def _parse_hex(value: str, fallback: tuple[int, int, int]) -> tuple[int, int, int]:
    text = (value or '').strip().lstrip('#')
    if len(text) == 6:
        try:
            return (int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16))
        except ValueError:
            pass
    return fallback


def _luminance(rgb: tuple[int, int, int]) -> float:
    return (0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]) / 255.0


def _mix(a: tuple[int, int, int], b: tuple[int, int, int], k: float) -> tuple[int, int, int]:
    k = max(0.0, min(1.0, k))
    return tuple(int(round(a[i] + (b[i] - a[i]) * k)) for i in range(3))


def kit_tokens(style: str) -> dict[str, tuple[int, int, int]]:
    folder = UPSTREAM_STYLES.get(style, 'v1-editorial')
    css_path = SOURCES / 'kits' / folder / 'kit.css'
    raw = css_path.read_text(encoding='utf-8') if css_path.is_file() else ''
    parsed = {m.group(1): m.group(2) for m in _HEX_RE.finditer(raw)}
    bg = _parse_hex(parsed.get('bg', '#f2eee6'), (242, 238, 230))
    dark = _luminance(bg) < 0.45
    surface_default = _mix(bg, (255, 255, 255), 0.12 if dark else 0.72)
    ink_default = (242, 240, 234) if dark else (24, 22, 20)
    muted_default = _mix(ink_default, bg, 0.35)
    return {
        'bg': bg,
        'surface': _parse_hex(parsed.get('surface', ''), surface_default),
        'ink': _parse_hex(parsed.get('ink', ''), ink_default),
        'muted': _parse_hex(parsed.get('muted', ''), muted_default),
        'accent': _parse_hex(parsed.get('accent', '#d2462c'), (210, 70, 44)),
        'accent2': _parse_hex(parsed.get('accent-2', '#2e5a9c'), (46, 90, 156)),
        'warn': _parse_hex(parsed.get('warn', '#d94436'), (217, 68, 54)),
        'ok': _parse_hex(parsed.get('ok', '#2f6a4c'), (47, 106, 76)),
        'sticky': _parse_hex(parsed.get('sticky', parsed.get('yellow', '#ffe68a')), (255, 230, 138)),
        'wood': _parse_hex(parsed.get('wood', '#5a3d26'), (90, 61, 38)),
        'mint': _parse_hex(parsed.get('mint', '#cfe8dc'), (207, 232, 220)),
        'coral': _parse_hex(parsed.get('coral', '#ef7d61'), (239, 125, 97)),
    }


def builtin_ready() -> bool:
    return media_ready() and (SOURCES / 'kits' / 'v1-editorial' / 'kit.css').is_file()


def _make_background(style: str, tokens: dict[str, tuple[int, int, int]], width: int, height: int) -> Image.Image:
    bg = tokens['bg']
    ink = tokens['ink']
    accent = tokens['accent']
    accent2 = tokens['accent2']
    img = Image.new('RGB', (width, height), bg)
    draw = ImageDraw.Draw(img)
    s = width / 1920.0

    if style == 'editorial':
        # Magazine masthead rule & architectural vertical rule
        line_c = _mix(ink, bg, 0.78)
        draw.line((int(96 * s), int(112 * s), width - int(96 * s), int(112 * s)), fill=line_c, width=max(1, int(2 * s)))
        draw.rectangle((int(96 * s), int(48 * s), int(110 * s), int(92 * s)), fill=accent)
    elif style == 'signal':
        # Dark telemetry HUD grid + corner brackets
        grid_c = _mix(accent2, bg, 0.84)
        step = max(24, int(64 * s))
        for x in range(0, width, step):
            draw.line((x, 0, x, height), fill=grid_c, width=1)
        for y in range(0, height, step):
            draw.line((0, y, width, y), fill=grid_c, width=1)
        m = int(42 * s)
        arm = int(38 * s)
        bw = max(2, int(4 * s))
        for cx, cy, dx, dy in ((m, m, 1, 1), (width - m, m, -1, 1), (m, height - m, 1, -1), (width - m, height - m, -1, -1)):
            draw.line((cx, cy, cx + dx * arm, cy), fill=accent, width=bw)
            draw.line((cx, cy, cx, cy + dy * arm), fill=accent, width=bw)
    elif style == 'notebook':
        # Ruled notebook grid + red vertical margin + binder punch holes
        grid_c = _mix(ink, bg, 0.86)
        step = max(18, int(42 * s))
        for x in range(0, width, step):
            draw.line((x, 0, x, height), fill=grid_c, width=1)
        for y in range(0, height, step):
            draw.line((0, y, width, y), fill=grid_c, width=1)
        margin_x = int(132 * s)
        draw.line((margin_x, 0, margin_x, height), fill=_mix(accent, bg, 0.35), width=max(2, int(3 * s)))
        for idx in range(5):
            cy = int((140 + idx * 200) * s)
            r = max(6, int(18 * s))
            draw.ellipse((int(58 * s) - r, cy - r, int(58 * s) + r, cy + r), fill=_mix(ink, bg, 0.75))
    elif style == 'paper':
        # Kraft pop-up paper layered fold bands
        draw.polygon([(0, 0), (int(420 * s), 0), (int(260 * s), height), (0, height)], fill=_mix(tokens['surface'], bg, 0.55))
        draw.polygon([(width, height), (width - int(360 * s), height), (width - int(180 * s), 0), (width, 0)], fill=_mix(accent2, bg, 0.65))
    elif style == 'comic':
        # Halftone dot border + thick pop-art frame
        dot_c = _mix(accent, bg, 0.72)
        step = max(16, int(32 * s))
        r = max(2, int(5 * s))
        for y in range(step // 2, int(130 * s), step):
            for x in range(step // 2, width, step):
                draw.ellipse((x - r, y - r, x + r, y + r), fill=dot_c)
        pad = int(28 * s)
        draw.rectangle((pad, pad, width - pad, height - pad), outline=ink, width=max(3, int(7 * s)))
    elif style == 'cinematic':
        # Widescreen graphite cinema letterbox bars & warm ambient horizon
        bar_h = int(76 * s)
        draw.rectangle((0, 0, width, bar_h), fill=(4, 5, 7))
        draw.rectangle((0, height - bar_h, width, height), fill=(4, 5, 7))
        draw.line((0, bar_h, width, bar_h), fill=_mix(accent, bg, 0.6), width=max(1, int(2 * s)))
        draw.line((0, height - bar_h, width, height - bar_h), fill=_mix(accent, bg, 0.6), width=max(1, int(2 * s)))
    elif style == 'drafting':
        # Blueprint drafting grid + technical border + scale ticks
        minor = _mix(accent2, bg, 0.88)
        major = _mix(accent2, bg, 0.74)
        step = max(16, int(40 * s))
        for i, x in enumerate(range(0, width, step)):
            draw.line((x, 0, x, height), fill=major if i % 4 == 0 else minor, width=1)
        for i, y in enumerate(range(0, height, step)):
            draw.line((0, y, width, y), fill=major if i % 4 == 0 else minor, width=1)
        m = int(34 * s)
        draw.rectangle((m, m, width - m, height - m), outline=_mix(ink, bg, 0.5), width=max(1, int(2 * s)))
    elif style == 'chalkboard':
        # Wooden classroom frame + subtle chalk dust border
        wood = tokens['wood']
        frame = max(10, int(30 * s))
        draw.rectangle((0, 0, width, frame), fill=wood)
        draw.rectangle((0, height - frame, width, height), fill=wood)
        draw.rectangle((0, 0, frame, height), fill=wood)
        draw.rectangle((width - frame, 0, width, height), fill=wood)
        draw.rectangle((frame + int(10 * s), frame + int(10 * s), width - frame - int(10 * s), height - frame - int(10 * s)),
                       outline=_mix(ink, bg, 0.65), width=max(1, int(2 * s)))
    elif style == 'clay':
        # Soft pastel clay blobs in corners
        r1 = int(260 * s)
        draw.ellipse((-r1 // 2, -r1 // 2, r1, r1), fill=_mix(accent2, bg, 0.45))
        draw.ellipse((width - r1, height - r1, width + r1 // 2, height + r1 // 2), fill=_mix(accent, bg, 0.55))
    elif style == 'reasoning':
        # Deep ink-blue dot grid canvas
        dot_c = _mix(accent2, bg, 0.72)
        step = max(20, int(44 * s))
        r = max(1, int(2 * s))
        for y in range(step, height, step):
            for x in range(step, width, step):
                draw.ellipse((x - r, y - r, x + r, y + r), fill=dot_c)
    elif style == 'casefile':
        # Cork investigation board + pinned red yarn lines
        pin_c = _mix(tokens['ink'], bg, 0.78)
        for x in range(0, width, max(30, int(90 * s))):
            draw.line((x, 0, x, height), fill=pin_c, width=1)
        draw.line((int(120 * s), int(160 * s), width - int(140 * s), int(230 * s)), fill=accent, width=max(2, int(4 * s)))
        draw.ellipse((int(108 * s), int(148 * s), int(132 * s), int(172 * s)), fill=accent)
        draw.ellipse((width - int(152 * s), int(218 * s), width - int(128 * s), int(242 * s)), fill=accent2)
    elif style == 'sitcom':
        # Warm cream wall + mint wainscot + wood baseboard
        wainscot_y = int(height * 0.68)
        draw.rectangle((0, wainscot_y, width, height), fill=tokens['mint'])
        draw.rectangle((0, wainscot_y - int(8 * s), width, wainscot_y + int(6 * s)), fill=tokens['coral'])
        draw.rectangle((0, height - int(48 * s), width, height), fill=tokens['wood'])
    return img


def _ease_out(x: float) -> float:
    x = max(0.0, min(1.0, x))
    return 1.0 - (1.0 - x) ** 3


def _draw_card(draw: ImageDraw.ImageDraw, box, *, style: str, tokens: dict, radius: int, accent_border: bool = False):
    x0, y0, x1, y1 = box
    ink = tokens['ink']
    surf = tokens['surface']
    accent = tokens['accent']
    if style in ('comic', 'sitcom', 'paper', 'casefile'):
        off = 10 if style == 'comic' else 7
        shadow_c = ink if style == 'comic' else _mix(ink, tokens['bg'], 0.62)
        draw.rounded_rectangle((x0 + off, y0 + off, x1 + off, y1 + off), radius=radius, fill=shadow_c)
    outline = accent if accent_border else (_mix(ink, surf, 0.75) if style != 'comic' else ink)
    bw = 5 if style == 'comic' else (3 if accent_border else 2)
    draw.rounded_rectangle(box, radius=radius, fill=surf, outline=outline, width=bw)


def _render_frame(
    t: float,
    *,
    base_bg: Image.Image,
    style: str,
    style_name: str,
    tokens: dict,
    title: str,
    beats: list[dict],
    captions: list[tuple[float, float, str]],
    duration: float,
    width: int,
    height: int,
    large_captions: bool,
    fonts: dict,
    persona: dict | None = None,
    pace: str | None = None,
    emphasis_terms: list[str] | None = None,
) -> Image.Image:
    s = width / 1920.0
    canvas = base_bg.copy()
    draw = ImageDraw.Draw(canvas)
    ink = tokens['ink']
    muted = tokens['muted']
    accent = tokens['accent']
    accent2 = tokens['accent2']
    warn = tokens['warn']
    ok = tokens['ok']
    bg = tokens['bg']
    accent_text = (20, 18, 16) if _luminance(accent) > 0.58 else (255, 255, 255)

    # Active beat & normalized local progress
    active_beat = beats[-1]
    beat_idx = len(beats) - 1
    for idx, b in enumerate(beats):
        if b['start'] <= t < b['end']:
            active_beat = b
            beat_idx = idx
            break
    local_dur = max(0.25, active_beat['end'] - active_beat['start'])
    ease_span = (0.32 if pace == 'fast' else (0.78 if pace == 'slow' else 0.55))
    p = _ease_out((t - active_beat['start']) / min(ease_span, local_dur * 0.45))

    # Top-left persistent gold-bordered luminous business card (when 老板说明书 persona is loaded)
    pad_x = int(96 * s)
    top_y = int(42 * s) if style != 'cinematic' else int(88 * s)
    persona_name = display_text((persona or {}).get('name') or '')[:10]
    persona_role = display_text((persona or {}).get('role') or '')[:16]
    persona_display = display_text((persona or {}).get('display') or '')[:22]
    has_gold_card = bool(persona_name or persona_role)
    th = int(72 * s) if has_gold_card else int(46 * s)
    left_cursor = pad_x
    if has_gold_card:
        card_name = persona_name or persona_role[:10]
        card_role = persona_role if persona_name else ''
        med = int(46 * s)
        nw = int(fonts['tag'].getlength(card_name))
        rw = int(fonts['tag'].getlength(card_role)) if card_role else 0
        cw = min(int(500 * s), max(int(240 * s), med + int(42 * s) + max(nw + int(68 * s), rw) + int(28 * s)))
        cx0, cy0, cx1, cy1 = pad_x, top_y, pad_x + cw, top_y + th
        # Soft gold outer halo + luxury obsidian card + metallic gold double border
        overlay = Image.new('RGBA', canvas.size, (0, 0, 0, 0))
        od = ImageDraw.Draw(overlay)
        od.rounded_rectangle((cx0 - int(6 * s), cy0 - int(6 * s), cx1 + int(6 * s), cy1 + int(6 * s)),
                             radius=int(18 * s), fill=(255, 208, 78, 44))
        od.rounded_rectangle((cx0 - int(3 * s), cy0 - int(3 * s), cx1 + int(3 * s), cy1 + int(3 * s)),
                             radius=int(15 * s), fill=(255, 224, 128, 78))
        od.rounded_rectangle((cx0, cy0, cx1, cy1), radius=int(13 * s), fill=(18, 20, 30, 236))
        od.rounded_rectangle((cx0 + 2, cy0 + 2, cx1 - 2, cy0 + th // 2), radius=int(11 * s), fill=(255, 226, 138, 28))
        od.rounded_rectangle((cx0, cy0, cx1, cy1), radius=int(13 * s), outline=(248, 200, 76, 255), width=max(2, int(3 * s)))
        od.rounded_rectangle((cx0 + 3, cy0 + 3, cx1 - 3, cy1 - 3), radius=int(10 * s), outline=(255, 242, 188, 175), width=1)
        mx0 = cx0 + int(14 * s)
        my0 = cy0 + (th - med) // 2
        od.rounded_rectangle((mx0, my0, mx0 + med, my0 + med), radius=int(10 * s),
                             fill=(248, 200, 76, 255), outline=(255, 244, 198, 255), width=2)
        canvas = Image.alpha_composite(canvas.convert('RGBA'), overlay).convert('RGB')
        draw = ImageDraw.Draw(canvas)
        draw.text((mx0 + med // 2, my0 + med // 2), card_name[0], font=fonts['tag'], fill=(28, 20, 10), anchor='mm')
        tx = mx0 + med + int(14 * s)
        if card_role:
            draw.text((tx, cy0 + int(th * 0.34)), card_name, font=fonts['tag'], fill=(255, 228, 136), anchor='lm')
            draw.text((tx, cy0 + int(th * 0.72)), card_role, font=fonts['tag'], fill=(244, 248, 255), anchor='lm')
        else:
            draw.text((tx, cy0 + th // 2), card_name, font=fonts['meta'], fill=(255, 228, 136), anchor='lm')
        left_cursor = cx1 + int(22 * s)

    # Style / stage tag cleanly placed beside namecard (zero overlap)
    tag_text = f'{style_name} · {beat_idx + 1}/{len(beats)}'
    tag_f = fonts['tag']
    tw = int(tag_f.getlength(tag_text)) + int(34 * s)
    tag_h = int(44 * s)
    tag_y = top_y + (th - tag_h) // 2
    draw.rounded_rectangle((left_cursor, tag_y, left_cursor + tw, tag_y + tag_h), radius=int(12 * s), fill=accent)
    draw.text((left_cursor + int(17 * s), tag_y + tag_h // 2), tag_text, font=tag_f, fill=accent_text, anchor='lm')

    # Animated progress bar top-right
    bar_w = int(240 * s)
    bar_h = max(6, int(10 * s))
    bar_x = width - pad_x - bar_w
    bar_y = top_y + (th - bar_h) // 2
    draw.rounded_rectangle((bar_x, bar_y, bar_x + bar_w, bar_y + bar_h), radius=bar_h // 2, fill=_mix(ink, bg, 0.8))
    fill_w = max(bar_h, int(bar_w * max(0.02, min(1.0, t / max(0.1, duration)))))
    draw.rounded_rectangle((bar_x, bar_y, bar_x + fill_w, bar_y + bar_h), radius=bar_h // 2, fill=accent)

    chap_label = display_text(active_beat.get('label') or title)[:16]
    if left_cursor + tw + int(180 * s) < bar_x:
        draw.text((left_cursor + tw + int(20 * s), top_y + th // 2), chap_label, font=fonts['meta'], fill=muted, anchor='lm')

    # Main visual stage region
    stage_top = top_y + th + int(38 * s)
    cap_zone_h = int(170 * s) if style != 'cinematic' else int(215 * s)
    stage_bot = height - cap_zone_h
    stage_h = max(200, stage_bot - stage_top)
    slide_dy = int((1.0 - p) * 34 * s)
    kind = active_beat.get('kind', 'scene')
    layout = active_beat.get('layout') or kind
    cue = display_text(active_beat.get('headline') or active_beat.get('cue') or chap_label)[:28]
    summary = display_text(active_beat.get('subline') or active_beat.get('summary') or active_beat.get('text') or title)
    points = [display_text(pt) for pt in (active_beat.get('points') or []) if str(pt).strip()][:4]

    if layout in ('opening', 'hero'):
        # Hero title card with accent stripe & decorative motion pulse
        card = (pad_x, stage_top + int(32 * s) + slide_dy, width - pad_x, stage_bot - int(24 * s) + slide_dy)
        _draw_card(draw, card, style=style, tokens=tokens, radius=int(24 * s), accent_border=True)
        cx = card[0] + int(64 * s)
        draw.rectangle((cx, card[1] + int(56 * s), cx + int(12 * s), card[1] + int(220 * s)), fill=accent)
        t_lines = list(wrap((title,), fonts['h1'], card[2] - cx - int(96 * s)))[:3]
        for i, line in enumerate(t_lines):
            draw.text((cx + int(38 * s), card[1] + int(62 * s) + i * int(92 * s)), line, font=fonts['h1'], fill=ink, anchor='lt')
        sub_y = card[1] + int(68 * s) + len(t_lines) * int(92 * s) + int(18 * s)
        s_lines = list(wrap((summary,), fonts['body'], card[2] - cx - int(96 * s)))[:2]
        for i, line in enumerate(s_lines):
            draw.text((cx + int(38 * s), sub_y + i * int(50 * s)), line, font=fonts['body'], fill=muted, anchor='lt')
        if persona_display:
            badge_y = min(card[3] - int(94 * s), sub_y + len(s_lines) * int(50 * s) + int(24 * s))
            badge_txt = f'主讲：{persona_display}'
            badge_w = int(fonts['meta'].getlength(badge_txt)) + int(40 * s)
            draw.rounded_rectangle(
                (cx + int(38 * s), badge_y, cx + int(38 * s) + badge_w, badge_y + int(48 * s)),
                radius=int(24 * s),
                fill=_mix(accent, tokens['surface'], 0.86),
                outline=accent,
                width=2,
            )
            draw.text((cx + int(58 * s), badge_y + int(24 * s)), badge_txt, font=fonts['meta'], fill=ink, anchor='lm')
        # Subtle animated beacon bars on right
        pulse = 0.5 + 0.5 * math.sin(t * 4.5)
        for idx in range(4):
            bw = int((120 + idx * 45 + pulse * 26) * s)
            by = card[3] - int((58 + idx * 18) * s)
            draw.rounded_rectangle((card[2] - int(56 * s) - bw, by, card[2] - int(56 * s), by + int(9 * s)),
                                   radius=4, fill=accent if idx == 0 else _mix(accent2, tokens['surface'], 0.35))
    elif layout == 'bars' and isinstance(active_beat.get('bars'), list) and active_beat['bars']:
        card = (pad_x, stage_top + int(16 * s) + slide_dy, width - pad_x, stage_bot - int(16 * s) + slide_dy)
        _draw_card(draw, card, style=style, tokens=tokens, radius=int(22 * s), accent_border=True)
        draw.text((card[0] + int(48 * s), card[1] + int(40 * s)), cue, font=fonts['h2'], fill=accent, anchor='lt')
        bars = active_beat['bars'][:4]
        row_h = max(int(88 * s), (card[3] - card[1] - int(150 * s)) // max(1, len(bars)))
        label_w = int(320 * s)
        val_w = int(190 * s)
        bx0 = card[0] + int(48 * s) + label_w
        bx1 = card[2] - int(48 * s) - val_w
        bw_max = max(int(120 * s), bx1 - bx0)
        tone_map = {'accent': accent, 'warn': warn, 'ok': ok, 'default': accent2}
        for idx_b, item in enumerate(bars):
            cy = card[1] + int(146 * s) + idx_b * row_h
            grow = _ease_out((t - active_beat['start'] - idx_b * 0.14) / 0.45)
            lbl = display_text(item.get('label', ''))[:12]
            draw.text((bx0 - int(22 * s), cy), lbl, font=fonts['body'], fill=ink, anchor='rm')
            bh = int(42 * s)
            draw.rounded_rectangle((bx0, cy - bh // 2, bx1, cy + bh // 2), radius=bh // 2, fill=_mix(ink, bg, 0.85))
            ratio = max(0.05, min(1.0, float(item.get('value', 50)) / max(0.1, float(item.get('max', 100)))))
            fw = max(bh, int(bw_max * ratio * grow))
            col = tone_map.get(item.get('tone', 'default'), accent)
            if grow > 0.02:
                draw.rounded_rectangle((bx0, cy - bh // 2, bx0 + fw, cy + bh // 2), radius=bh // 2, fill=col)
                vt = display_text(item.get('value_text', str(item.get('value', ''))))[:12]
                draw.text((bx1 + int(22 * s), cy), vt, font=fonts['body'], fill=col, anchor='lm')
    elif layout == 'formula' and isinstance(active_beat.get('formula'), dict):
        card = (pad_x, stage_top + int(18 * s) + slide_dy, width - pad_x, stage_bot - int(18 * s) + slide_dy)
        _draw_card(draw, card, style=style, tokens=tokens, radius=int(22 * s), accent_border=True)
        draw.text((card[0] + int(48 * s), card[1] + int(40 * s)), cue, font=fonts['h2'], fill=accent, anchor='lt')
        parts = (active_beat['formula'].get('parts') or [])[:5]
        cy = (card[1] + card[3]) // 2 + int(22 * s)
        slot_w = (card[2] - card[0] - int(96 * s)) // max(1, len(parts))
        for idx_p, pt in enumerate(parts):
            px_c = card[0] + int(48 * s) + idx_p * slot_w + slot_w // 2
            role = pt.get('role', 'term')
            txt = display_text(pt.get('text', ''))[:10]
            if role == 'op':
                draw.text((px_c, cy), txt, font=fonts['h1'], fill=accent, anchor='mm')
            else:
                bw = min(int(300 * s), slot_w - int(18 * s))
                bh = int(146 * s)
                b_box = (px_c - bw // 2, cy - bh // 2, px_c + bw // 2, cy + bh // 2)
                _draw_card(draw, b_box, style=style, tokens=tokens, radius=int(16 * s), accent_border=(role == 'res'))
                draw.text((px_c, cy - int(12 * s)), txt, font=fonts['h2'], fill=accent if role == 'res' else ink, anchor='mm')
                if pt.get('sub'):
                    draw.text((px_c, cy + int(40 * s)), display_text(pt['sub'])[:10], font=fonts['meta'], fill=muted, anchor='mm')
    elif layout == 'receipt' and isinstance(active_beat.get('receipt'), dict):
        rc = active_beat['receipt']
        card = (pad_x + int(160 * s), stage_top + int(12 * s) + slide_dy, width - pad_x - int(160 * s), stage_bot - int(12 * s) + slide_dy)
        _draw_card(draw, card, style=style, tokens=tokens, radius=int(20 * s), accent_border=True)
        draw.text(((card[0] + card[2]) // 2, card[1] + int(46 * s)), display_text(rc.get('header') or cue)[:16], font=fonts['h2'], fill=accent, anchor='mm')
        rows = (rc.get('rows') or [])[:4]
        row_h = max(int(76 * s), (card[3] - card[1] - int(190 * s)) // max(1, len(rows)))
        for idx_r, r in enumerate(rows):
            ry = card[1] + int(128 * s) + idx_r * row_h
            draw.text((card[0] + int(48 * s), ry), display_text(r.get('k', ''))[:14], font=fonts['body'], fill=ink, anchor='lm')
            draw.text((card[2] - int(48 * s), ry), display_text(r.get('v', ''))[:12], font=fonts['body'], fill=accent, anchor='rm')
            draw.line((card[0] + int(40 * s), ry + row_h // 2, card[2] - int(40 * s), ry + row_h // 2), fill=_mix(ink, bg, 0.8), width=2)
        draw.text(((card[0] + card[2]) // 2, card[3] - int(48 * s)), '结论 · ' + display_text(rc.get('total') or cue)[:18], font=fonts['h2'], fill=accent, anchor='mm')
    elif layout == 'compare':
        # Two-column comparison split cards
        mid = width // 2
        gap = int(34 * s)
        left_box = (pad_x, stage_top + int(18 * s) + slide_dy, mid - gap // 2, stage_bot - int(18 * s) + slide_dy)
        right_box = (mid + gap // 2, stage_top + int(18 * s) + slide_dy, width - pad_x, stage_bot - int(18 * s) + slide_dy)
        _draw_card(draw, left_box, style=style, tokens=tokens, radius=int(20 * s))
        _draw_card(draw, right_box, style=style, tokens=tokens, radius=int(20 * s), accent_border=True)
        cmp = active_beat.get('compare') if isinstance(active_beat.get('compare'), dict) else {}
        l_title = display_text(cmp.get('left_title') or '对比 A')[:12]
        r_title = display_text(cmp.get('right_title') or '关键做法')[:12]
        left_txt = display_text(cmp.get('left_body') or (points[0] if len(points) >= 1 else '常见误区 / 传统做法'))
        right_txt = display_text(cmp.get('right_body') or (points[1] if len(points) >= 2 else summary))
        w_fg = (20, 18, 16) if _luminance(warn) > 0.58 else (255, 255, 255)
        ok_fg = (20, 18, 16) if _luminance(ok) > 0.58 else (255, 255, 255)
        l_bw = int(fonts['tag'].getlength(l_title)) + int(36 * s)
        r_bw = int(fonts['tag'].getlength(r_title)) + int(36 * s)
        draw.rounded_rectangle((left_box[0] + int(32 * s), left_box[1] + int(32 * s), left_box[0] + int(32 * s) + l_bw, left_box[1] + int(78 * s)),
                               radius=int(10 * s), fill=warn)
        draw.text((left_box[0] + int(32 * s) + l_bw // 2, left_box[1] + int(55 * s)), l_title, font=fonts['tag'], fill=w_fg, anchor='mm')
        for i, line in enumerate(list(wrap((left_txt,), fonts['h2'], left_box[2] - left_box[0] - int(64 * s)))[:4]):
            draw.text((left_box[0] + int(32 * s), left_box[1] + int(118 * s) + i * int(64 * s)), line, font=fonts['h2'], fill=ink, anchor='lt')
        draw.rounded_rectangle((right_box[0] + int(32 * s), right_box[1] + int(32 * s), right_box[0] + int(32 * s) + r_bw, right_box[1] + int(78 * s)),
                               radius=int(10 * s), fill=ok)
        draw.text((right_box[0] + int(32 * s) + r_bw // 2, right_box[1] + int(55 * s)), r_title, font=fonts['tag'], fill=ok_fg, anchor='mm')
        for i, line in enumerate(list(wrap((right_txt,), fonts['h2'], right_box[2] - right_box[0] - int(64 * s)))[:4]):
            draw.text((right_box[0] + int(32 * s), right_box[1] + int(118 * s) + i * int(64 * s)), line, font=fonts['h2'], fill=ink, anchor='lt')
    elif layout == 'warning':
        card = (pad_x, stage_top + int(24 * s) + slide_dy, width - pad_x, stage_bot - int(24 * s) + slide_dy)
        _draw_card(draw, card, style=style, tokens=tokens, radius=int(22 * s), accent_border=True)
        stripe_h = int(16 * s)
        draw.rectangle((card[0], card[1], card[2], card[1] + stripe_h), fill=warn)
        draw.text((card[0] + int(54 * s), card[1] + int(66 * s)), f'重点提醒 · {cue}', font=fonts['h2'], fill=warn, anchor='lt')
        callout = display_text(active_beat.get('callout') or summary)
        for i, line in enumerate(list(wrap((callout,), fonts['h1'], card[2] - card[0] - int(108 * s)))[:3]):
            draw.text((card[0] + int(54 * s), card[1] + int(154 * s) + i * int(88 * s)), line, font=fonts['h1'], fill=ink, anchor='lt')
    elif layout == 'number':
        card = (pad_x, stage_top + int(20 * s) + slide_dy, width - pad_x, stage_bot - int(20 * s) + slide_dy)
        _draw_card(draw, card, style=style, tokens=tokens, radius=int(24 * s), accent_border=True)
        metric = active_beat.get('metric') if isinstance(active_beat.get('metric'), dict) else {}
        num_match = re.search(r'[0-9]+(?:[.,][0-9]+)?[%％万元倍次天年个]?', cue + ' ' + summary)
        big_num = display_text(metric.get('display') or (num_match.group(0) if num_match else cue[:8]))
        draw.text((width // 2, card[1] + int(stage_h * 0.34)), big_num, font=fonts['display'], fill=accent, anchor='mm')
        cap_str = display_text(metric.get('caption') or summary)
        for i, line in enumerate(list(wrap((cap_str,), fonts['h2'], card[2] - card[0] - int(140 * s)))[:2]):
            draw.text((width // 2, card[1] + int(stage_h * 0.64) + i * int(64 * s)), line, font=fonts['h2'], fill=ink, anchor='mm')
    elif layout in ('steps', 'close', 'summary', 'journey'):
        # Structured step / recap cards with clean un-smeared typography and generous spacing
        card = (pad_x, stage_top + int(16 * s) + slide_dy, width - pad_x, stage_bot - int(16 * s) + slide_dy)
        _draw_card(draw, card, style=style, tokens=tokens, radius=int(22 * s), accent_border=(kind == 'close'))
        heading = '要点总结' if kind == 'close' else f'拆解步骤 · {cue}'
        draw.text((card[0] + int(48 * s), card[1] + int(38 * s)), heading, font=fonts['h2'], fill=accent if kind == 'close' else accent2, anchor='lt')
        raw_steps = active_beat.get('steps') if isinstance(active_beat.get('steps'), list) and active_beat['steps'] else None
        if raw_steps and layout == 'steps':
            step_entries = [
                (
                    int(st.get('num') or (i + 1)),
                    display_text(st.get('title') or ''),
                    display_text(st.get('detail') or st.get('title') or ''),
                    st.get('at'),
                )
                for i, st in enumerate(raw_steps[:4]) if isinstance(st, dict)
            ]
        else:
            fallback_items = points if points else list(wrap((summary,), fonts['body'], card[2] - card[0] - int(160 * s)))[:3]
            step_entries = [(i + 1, '', item, None) for i, item in enumerate(fallback_items[:4])]
        outro_text = (
            f'我是{persona_name}，{persona_role}，欢迎前来咨询。' if (persona_name and persona_role)
            else f'我是{persona_name}，欢迎前来咨询。' if persona_name
            else f'我是{persona_role}，欢迎前来咨询。' if persona_role
            else ''
        )
        show_outro = bool((kind == 'close' or layout == 'summary') and outro_text)
        # If this closing card IS the dedicated boss outro beat, render a clean centered gold-framed business outro card
        only_outro_beat = show_outro and (
            not step_entries
            or (len(step_entries) == 1 and ('欢迎前来咨询' in step_entries[0][2] or (persona_name and f'我是{persona_name}' in step_entries[0][2])))
        )
        if only_outro_beat:
            cx_card = (card[0] + card[2]) // 2
            cy_card = (card[1] + card[3]) // 2
            ow, oh = int(1120 * s), int(380 * s)
            ox0, oy0, ox1, oy1 = cx_card - ow // 2, cy_card - oh // 2, cx_card + ow // 2, cy_card + oh // 2
            olay = Image.new('RGBA', canvas.size, (0, 0, 0, 0))
            od = ImageDraw.Draw(olay)
            od.rounded_rectangle((ox0 - int(8 * s), oy0 - int(8 * s), ox1 + int(8 * s), oy1 + int(8 * s)),
                                 radius=int(26 * s), fill=(255, 210, 82, 48))
            od.rounded_rectangle((ox0, oy0, ox1, oy1), radius=int(20 * s), fill=(18, 22, 34, 242),
                                 outline=(248, 200, 76, 255), width=max(3, int(4 * s)))
            od.rounded_rectangle((ox0 + int(6 * s), oy0 + int(6 * s), ox1 - int(6 * s), oy1 - int(6 * s)),
                                 radius=int(16 * s), outline=(255, 240, 186, 175), width=1)
            canvas = Image.alpha_composite(canvas.convert('RGBA'), olay).convert('RGB')
            draw = ImageDraw.Draw(canvas)
            head_txt = f'我是{persona_name}' if persona_name else '专业咨询'
            draw.text((cx_card, oy0 + int(102 * s)), head_txt, font=fonts['h1'], fill=(255, 226, 132), anchor='mm')
            if persona_role:
                draw.text((cx_card, oy0 + int(196 * s)), persona_role, font=fonts['h2'], fill=(244, 248, 255), anchor='mm')
            pill_w, pill_h = int(280 * s), int(62 * s)
            draw.rounded_rectangle(
                (cx_card - pill_w // 2, oy0 + int(266 * s), cx_card + pill_w // 2, oy0 + int(266 * s) + pill_h),
                radius=int(14 * s), fill=(248, 200, 76), outline=(255, 244, 198), width=2,
            )
            draw.text((cx_card, oy0 + int(266 * s) + pill_h // 2), '欢迎前来咨询', font=fonts['meta'], fill=(26, 18, 10), anchor='mm')
            bottom_reserve = 0
            step_entries = []
        else:
            bottom_reserve = int(96 * s) if show_outro else int(24 * s)
        avail_h = max(int(200 * s), (card[3] - card[1] - int(118 * s) - bottom_reserve))
        row_h = min(int(138 * s), max(int(88 * s), avail_h // max(1, len(step_entries))))
        step_times = [
            max(active_beat['start'], min(active_beat['end'] - 0.12, float(at_v)))
            if isinstance(at_v, (int, float)) and math.isfinite(at_v)
            else (active_beat['start'] + i * 0.22)
            for i, (_n, _t, _d, at_v) in enumerate(step_entries)
        ]
        active_step_idx = max((i for i, st_t in enumerate(step_times) if t >= st_t), default=0)
        for idx, ((s_num, st_title, st_detail, _at_raw), st_t) in enumerate(zip(step_entries[:4], step_times)):
            reveal = _ease_out((t - st_t) / 0.35)
            if reveal <= 0.02:
                continue
            is_active = (idx == active_step_idx)
            rx0 = card[0] + int(44 * s) + int((1.0 - reveal) * 34 * s)
            ry0 = card[1] + int(110 * s) + idx * row_h
            row_box = (rx0, ry0, card[2] - int(44 * s), ry0 + row_h - int(14 * s))
            draw.rounded_rectangle(
                row_box,
                radius=int(14 * s),
                fill=_mix(tokens['surface'], bg, 0.20),
                outline=(248, 200, 76) if is_active else _mix(ink, bg, 0.78),
                width=3 if is_active else 2,
            )
            num_cy = (row_box[1] + row_box[3]) // 2
            num_x0 = rx0 + int(20 * s)
            num_sz = int(48 * s)
            draw.rounded_rectangle(
                (num_x0, num_cy - num_sz // 2, num_x0 + num_sz, num_cy + num_sz // 2),
                radius=int(12 * s),
                fill=accent if is_active else accent2,
            )
            draw.text((num_x0 + num_sz // 2, num_cy), f'{s_num:02d}' if layout == 'steps' else str(s_num), font=fonts['tag'],
                      fill=accent_text if is_active else (255, 255, 255), anchor='mm')
            tx = num_x0 + num_sz + int(22 * s)
            max_tw = max(int(240 * s), row_box[2] - tx - int(22 * s))
            show_title = bool(st_title and st_detail and st_title != st_detail and not re.match(r'^第\d+步$', st_title))
            if show_title:
                draw.text((tx, row_box[1] + int(16 * s)), st_title[:12], font=fonts['meta'],
                          fill=accent if is_active else accent2, anchor='lt')
                detail_lines = list(wrap((st_detail,), fonts['body'], max_tw))[:1]
                if detail_lines:
                    draw.text((tx, row_box[1] + int(52 * s)), detail_lines[0], font=fonts['body'], fill=ink, anchor='lt')
            else:
                detail_lines = list(wrap((st_detail or st_title,), fonts['body'], max_tw))[:2]
                if len(detail_lines) == 1:
                    draw.text((tx, num_cy), detail_lines[0], font=fonts['body'], fill=ink, anchor='lm')
                else:
                    lh_step = int(40 * s)
                    start_ty = num_cy - (len(detail_lines) - 1) * lh_step // 2
                    for li, line in enumerate(detail_lines):
                        draw.text((tx, start_ty + li * lh_step), line, font=fonts['body'], fill=ink, anchor='lm')
        if show_outro and not only_outro_beat:
            ob_y0 = card[3] - int(82 * s)
            ob_box = (card[0] + int(44 * s), ob_y0, card[2] - int(44 * s), card[3] - int(20 * s))
            draw.rounded_rectangle(ob_box, radius=int(14 * s), fill=(24, 24, 34), outline=(248, 200, 76), width=3)
            draw.text(((ob_box[0] + ob_box[2]) // 2, (ob_box[1] + ob_box[3]) // 2),
                      outro_text, font=fonts['meta'], fill=(255, 228, 136), anchor='mm')
    else:
        # Clean editorial / illustration narrative card + animated diagram strip
        left_w = int((width - 2 * pad_x) * 0.62)
        main_card = (pad_x, stage_top + int(18 * s) + slide_dy, pad_x + left_w, stage_bot - int(18 * s) + slide_dy)
        side_card = (pad_x + left_w + int(28 * s), stage_top + int(18 * s) + slide_dy, width - pad_x, stage_bot - int(18 * s) + slide_dy)
        _draw_card(draw, main_card, style=style, tokens=tokens, radius=int(22 * s), accent_border=True)
        _draw_card(draw, side_card, style=style, tokens=tokens, radius=int(22 * s))
        draw.text((main_card[0] + int(44 * s), main_card[1] + int(44 * s)), cue, font=fonts['h2'], fill=accent, anchor='lt')
        for i, line in enumerate(list(wrap((summary,), fonts['h2'], main_card[2] - main_card[0] - int(88 * s)))[:4]):
            draw.text((main_card[0] + int(44 * s), main_card[1] + int(124 * s) + i * int(68 * s)), line, font=fonts['h2'], fill=ink, anchor='lt')
        # Right diagram card: animated node/bar graphic
        sx0, sy0, sx1, sy1 = side_card
        draw.text((sx0 + int(32 * s), sy0 + int(36 * s)), '核心结构', font=fonts['meta'], fill=muted, anchor='lt')
        bar_base = sy1 - int(64 * s)
        bar_max = max(60, sy1 - sy0 - int(170 * s))
        col_w = max(24, (sx1 - sx0 - int(96 * s)) // 4)
        for bi, frac in enumerate((0.42, 0.68, 0.55, 0.92)):
            anim = frac * (0.65 + 0.35 * _ease_out((t - active_beat['start'] - bi * 0.1) / 0.5))
            bx = sx0 + int(36 * s) + bi * (col_w + int(12 * s))
            bh = int(bar_max * anim)
            color = accent if bi == 3 else _mix(accent2, tokens['surface'], 0.25)
            draw.rounded_rectangle((bx, bar_base - bh, bx + col_w, bar_base), radius=int(8 * s), fill=color)

    # Synchronized bottom caption pill
    cap_text = ''
    for c_start, c_end, text in captions:
        if c_start <= t < c_end:
            cap_text = display_text(text)
            break
    if cap_text:
        cap_font = fonts['cap_lg'] if large_captions else fonts['cap']
        cap_lines = list(wrap((cap_text,), cap_font, width - int(260 * s)))[:2]
        lh = int((56 if large_captions else 48) * s)
        box_h = len(cap_lines) * lh + int(28 * s)
        cap_y1 = height - (int(94 * s) if style == 'cinematic' else int(34 * s))
        cap_y0 = cap_y1 - box_h
        cap_box = (int(110 * s), cap_y0, width - int(110 * s), cap_y1)
        pill_bg = _mix(tokens['surface'], bg, 0.12)
        has_emph = bool(emphasis_terms and any(term in cap_text for term in emphasis_terms))
        draw.rounded_rectangle(
            cap_box,
            radius=int(18 * s),
            fill=pill_bg,
            outline=accent if has_emph else _mix(ink, bg, 0.72),
            width=4 if has_emph else 2,
        )
        for i, line in enumerate(cap_lines):
            draw.text((width // 2, cap_y0 + int(14 * s) + i * lh + lh // 2), line, font=cap_font,
                      fill=accent if (has_emph and i == 0 and len(cap_lines) == 1) else ink, anchor='mm')

    return canvas


def _build_fonts(width: int) -> dict:
    s = width / 1920.0
    return {
        'display': load_font(max(44, int(136 * s)), allow_download=True),
        'h1': load_font(max(28, int(68 * s)), allow_download=True),
        'h2': load_font(max(22, int(46 * s)), allow_download=True),
        'body': load_font(max(18, int(36 * s)), allow_download=True),
        'meta': load_font(max(15, int(28 * s)), allow_download=True),
        'tag': load_font(max(14, int(24 * s)), allow_download=True),
        'cap': load_font(max(18, int(38 * s)), allow_download=True),
        'cap_lg': load_font(max(22, int(46 * s)), allow_download=True),
    }


def render_builtin_lanshu(
    work: Path,
    spec: dict,
    storyboard: dict,
    *,
    width: int = 1920,
    height: int = 1080,
    fps: int = 30,
    out_path: Path | None = None,
    include_outro: bool = True,
) -> Path:
    style = spec.get('variant') or 'editorial'
    if style not in UPSTREAM_STYLES:
        style = 'editorial'
    style_name = LANSHU_STYLES.get(style, (style, ''))[0]
    options = render_options(spec.get('prompt') or '')
    tokens = kit_tokens(style)
    if options.get('tone') == 'warm':
        tokens['accent'] = (212, 84, 42)
        tokens['accent2'] = (196, 128, 48)
        tokens['bg'] = _mix(tokens['bg'], (250, 232, 210) if _luminance(tokens['bg']) >= 0.45 else (42, 20, 14), 0.22)
    elif options.get('tone') == 'cool':
        tokens['accent'] = (34, 144, 186)
        tokens['accent2'] = (64, 184, 168)
        tokens['bg'] = _mix(tokens['bg'], (218, 236, 248) if _luminance(tokens['bg']) >= 0.45 else (10, 26, 44), 0.22)

    title = display_text(spec.get('title') or '图解说明')
    wav_path = work / 'narration.wav'
    narration_dur = float(storyboard.get('duration') or 3.0)
    if wav_path.is_file():
        try:
            import wave as _wave
            with _wave.open(str(wav_path), 'rb') as _wf:
                if _wf.getframerate() > 0 and _wf.getnframes() > 0:
                    narration_dur = _wf.getnframes() / _wf.getframerate()
        except Exception:
            pass
    total_dur = narration_dur + (OUTRO_TAIL_SECONDS if include_outro else 0.0)
    frames = max(1, math.ceil(total_dur * fps))
    beats = list(storyboard.get('beats') or [{'kind': 'opening', 'label': title, 'cue': title, 'summary': spec.get('body', ''), 'start': 0.0, 'end': total_dur}])
    if include_outro:
        beats = [*beats, {
            'kind': 'close',
            'label': '内容回顾',
            'cue': '要点回顾',
            'summary': title,
            'points': [display_text(b.get('label') or b.get('cue') or '') for b in beats[:3] if (b.get('label') or b.get('cue'))],
            'start': narration_dur,
            'end': total_dur + 0.1,
        }]
    cue_file = work / 'captions.json'
    captions = read_caption_rows(cue_file, narration_dur) if cue_file.is_file() else []
    base_bg = _make_background(style, tokens, width, height)
    fonts = _build_fonts(width)
    large_captions = bool(options.get('large_captions'))

    # Read narration WAV + mix pleasant style-matched music/SFX bed
    sr = 44100
    target_samples = max(1, int(round(total_dur * sr)))
    audio_f = np.zeros((target_samples, 2), dtype=np.float32)
    if wav_path.is_file():
        voice = read_wav_stereo_float(wav_path, target_sr=sr)
        n = min(len(voice), target_samples)
        audio_f[:n] = voice[:n]
    try:
        try:
            from .lanshu_runtime import sound_bed
        except ImportError:
            from lanshu_runtime import sound_bed  # type: ignore
        sfx_wav = work / 'builtin-sfx.wav'
        pseudo_story = {
            'duration': total_dur,
            'lines': [{'start': b['start'], 'end': b['end'], 'visual': b} for b in beats],
            'chapters': [{'start': b['start']} for b in beats[::2]],
        }
        sound_bed(sfx_wav, pseudo_story, options, style=style)
        bed = read_wav_stereo_float(sfx_wav, target_sr=sr)
        m = min(len(bed), target_samples)
        audio_f[:m] = np.clip(audio_f[:m] + bed[:m] * 0.85, -0.98, 0.98)
    except Exception:
        pass
    pcm = np.clip(audio_f * 32767.0, -32768, 32767).astype(np.int16)

    (work / 'lanshu-render.json').write_text(json.dumps({
        'lanshu_engine': 'builtin_pillow',
        'beats_source': 'builtin_fallback',
        'timing': 'measured_narration_segments',
        'storyboard_source': storyboard.get('source', 'rule_storyboard'),
        'style': style,
    }, ensure_ascii=False), encoding='utf-8')

    persona = spec.get('owner_persona') or (storyboard.get('persona') if isinstance(storyboard, dict) else None)
    pace_opt = options.get('pace')
    emph_terms = list(options.get('emphasis_terms') or [])
    def frame_iter():
        last_pct = 15
        for idx in range(frames):
            t = idx / fps
            yield _render_frame(
                t,
                base_bg=base_bg,
                style=style,
                style_name=style_name,
                tokens=tokens,
                title=title,
                beats=beats,
                captions=captions,
                duration=total_dur,
                width=width,
                height=height,
                large_captions=large_captions,
                fonts=fonts,
                persona=persona,
                pace=pace_opt,
                emphasis_terms=emph_terms,
            )
            pct = 15 + int((idx + 1) * 78 / frames)
            if pct >= last_pct + 5:
                print(f'PROGRESS {pct}', file=sys.stderr, flush=True)
                last_pct = pct

    target = out_path or (work / 'video.mp4')
    encode_video_pyav(
        frame_iter(), width, height, fps, target,
        pcm_audio=pcm, audio_rate=sr, audio_layout='stereo',
        crf=21, preset='veryfast', audio_bitrate=160000,
    )
    return target
