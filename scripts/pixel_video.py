"""Render an official-grade Pixel Explainer video (16:9 native 480x270 or 9:16 portrait)
harnessing pixkit.py's full visual primitives: SideScroll levels, multi-card comparisons,
animated pixel bar charts, blackboard chalk flows, formulas, itemized receipts,
two-character dialogues, achievement cards, and Whisper word-level alignment.
"""
from __future__ import annotations

import argparse
from difflib import SequenceMatcher
import importlib.util
import json
import math
import os
from pathlib import Path
import random
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import wave

from PIL import Image, ImageDraw

if __package__:
    from .jaycen_bridge import (
        apply_jaycen_hi,
        jaycen_ready,
        preflight_pixel_storyboard,
        render_jaycen_frame,
        render_jaycen_scene_lo,
        run_jaycen_qa_check,
        run_official_jaycen_preflight,
    )
    from .video_schemes import normalize_aspect_ratio, render_options, split_emphasis_terms
    from .video_story import _enrich_beat, prepare_storyboard
    from .video_validation import verify_render
else:
    from jaycen_bridge import (
        apply_jaycen_hi,
        jaycen_ready,
        preflight_pixel_storyboard,
        render_jaycen_frame,
        render_jaycen_scene_lo,
        run_jaycen_qa_check,
        run_official_jaycen_preflight,
    )
    from video_schemes import normalize_aspect_ratio, render_options, split_emphasis_terms
    from video_story import _enrich_beat, prepare_storyboard
    from video_validation import verify_render


PORTRAIT_COVER = (900, 1200)
LANDSCAPE_COVER = (1200, 900)
PALETTES = (
    ((12, 15, 41), (39, 35, 74), (30, 25, 48), (255, 174, 63)),
    ((10, 28, 36), (34, 68, 68), (14, 42, 49), (112, 236, 198)),
    ((38, 18, 22), (78, 46, 48), (48, 30, 38), (255, 172, 92)),
)
CONTROL_BREAKS = re.compile(r'[\n\r\t]+')
PROP_NAMES = {
    'home': 'house', 'document': 'scroll', 'money': 'coin', 'health': 'check',
    'shield': 'shield', 'clock': 'clock', 'people': 'house', 'map': 'pin', 'light': 'star',
}
SCENE_SOUNDS = {
    'opening': 'chord', 'compare': 'whoosh', 'steps': 'ding',
    'warning': 'buzz', 'number': 'coin', 'close': 'achieve', 'scene': 'item',
}
LAYOUT_SOUNDS = {
    'hero': 'chord', 'compare': 'whoosh', 'bars': 'coin', 'number': 'coin',
    'formula': 'ding', 'steps': 'ding', 'receipt': 'item', 'warning': 'buzz',
    'chalk': 'pop', 'journey': 'jump', 'dialogue': 'pop', 'summary': 'achieve',
}
LANDMARK_KINDS = ('house', 'shop', 'board', 'school', 'tower')
COVER_THEMES = (
    ('gear', r'自动化|工作流|自动处理|触发器?|机械|齿轮|批处理'),
    ('scroll', r'合同|保单|条款|免责|责任范围|签字|协议|等待期'),
    ('shield', r'守护|安全|风险|保障|防护|隐私|保险|预防'),
    ('coin', r'预算|保费|收入|支出|省钱|价格|费用|成本|赔付|利息'),
    ('chest', r'宝箱|寻宝|宝藏|装备|解锁|收藏品'),
    ('chart', r'销量|增速|指标|趋势|增长|同比|环比|统计|数据分析'),
    ('clock', r'日历|倒计时|时间管理|截止|排期|定时|倒数'),
    ('phone', r'手机|聊天记录|聊天工具|短信|微信|小程序'),
    ('pin', r'路线|地图|出发|地点|目的地|出行|景点'),
    ('house', r'家庭|房屋|社区|买房|住所|装修'),
    ('book', r'阅读|学习|课程|教材|书籍|书单|读书|图书'),
)
COVER_INK = (51, 30, 24)
COVER_GOLD = (244, 173, 53)
COVER_LIGHT = (255, 228, 139)
COVER_SHADE = (163, 81, 34)
COVER_COLORS = (
    ((255, 242, 216), (249, 221, 180), (246, 204, 150), (255, 185, 77), (238, 184, 110)),
    ((216, 238, 221), (196, 221, 203), (170, 204, 191), (97, 180, 144), (148, 191, 162)),
    ((243, 224, 195), (235, 206, 167), (205, 173, 128), (242, 157, 83), (207, 153, 104)),
)


def load_engine(skill_dir, *, aspect_ratio='9:16'):
    engine = Path(skill_dir).resolve() / 'scripts' / 'pixkit.py'
    if not engine.is_file():
        raise ValueError('找不到已安装的像素视频技能脚本')
    spec = importlib.util.spec_from_file_location('pixkit', engine)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if aspect_ratio == '16:9':
        module.LW, module.LH = 480, 270
        module.S = 4
        module.W, module.H, module.FPS = 1920, 1080, 30
    else:
        module.LW, module.LH = 180, 320
        module.S = 4
        module.W, module.H, module.FPS = 720, 1280, 24
    return module


def display_text(text):
    return CONTROL_BREAKS.sub(' ', str(text or '')).strip().replace('{', '｛').replace('}', '｝')


def wrap(lines, font, width):
    for line in lines:
        content = ''
        for char in line:
            if content and font.getlength(content + char) > width:
                yield content.rstrip()
                content = char.lstrip()
            else:
                content += char
        if content.strip():
            yield content.rstrip()


def title_block(px, canvas, text, cx, cy, width, size, *, color=(255, 255, 255), stroke=4, max_rows=3):
    font_size = size
    rows = [text]
    for font_size in range(size, 18, -2):
        rows = list(wrap((text,), px.font(font_size), width))
        if len(rows) <= max_rows:
            break
    if len(rows) > max_rows:
        rows = rows[:max_rows]
        tail = rows[-1]
        while tail and px.font(font_size).getlength(tail + '…') > width:
            tail = tail[:-1]
        rows[-1] = tail + '…'
    step = font_size * 1.28
    for index, line in enumerate(rows):
        px.put(canvas, px.txt(line, font_size, color, stroke=stroke), cx, cy + (index - (len(rows) - 1) / 2) * step)


def highlight(text, cues):
    """Highlight up to 2 distinct non-overlapping spoken keywords in gold braces."""
    marked = text
    applied = 0
    for cue in cues:
        clean = display_text(cue)
        if not (1 < len(clean) <= 14) or clean not in marked:
            continue
        idx = marked.find(clean)
        before = marked[:idx]
        if before.count('{') > before.count('}'):
            continue
        marked = marked[:idx] + '{' + clean + '}' + marked[idx + len(clean):]
        applied += 1
        if applied >= 2:
            break
    return marked


def read_caption_rows(path, duration):
    rows = json.loads(path.read_text(encoding='utf-8'))
    captions = []
    for start, end, text in rows:
        if not isinstance(text, str) or not math.isfinite(start) or not math.isfinite(end):
            raise ValueError('配音字幕数据无效')
        clean = display_text(text)
        start, end = max(0.0, start), min(duration, end)
        if clean and end > start:
            captions.append((start, end, clean))
    if not captions:
        raise ValueError('没有可用的配音字幕')
    return sorted(captions)


def cover_motifs(body, title):
    passages = re.split(r'[。！？!?；;\n]+', body)
    scores = []
    for motif, pattern in COVER_THEMES:
        hits = [set(re.findall(pattern, passage)) for passage in passages]
        count = sum(map(bool, hits))
        score = count * 2 + len(set().union(*hits))
        if score:
            scores.append((score, motif))
    if not scores:
        return [next((motif for motif, pattern in COVER_THEMES if re.search(pattern, title)), 'check')]
    scores.sort(key=lambda item: -item[0])
    return [motif for _, motif in scores[:2]]


def cover_sprite(px, motif):
    if motif in px.ICONS and motif != 'check':
        icon = px.ICONS[motif]
        sprite = Image.new('RGBA', (96, 96))
        icon = icon.resize((84, 84), Image.Resampling.NEAREST)
        sprite.alpha_composite(icon, (6, 6))
        return sprite

    sprite = Image.new('RGBA', (96, 96))
    draw = ImageDraw.Draw(sprite)
    if motif in ('gear', 'clock'):
        if motif == 'gear':
            points = []
            for tooth in range(12):
                for fraction, radius in ((0, 36), (.15, 45), (.65, 45), (.82, 36)):
                    angle = (tooth + fraction) * math.tau / 12
                    points.append((round(48 + math.cos(angle) * radius), round(48 + math.sin(angle) * radius)))
            draw.polygon(points, fill=COVER_SHADE, outline=COVER_INK, width=3)
        draw.ellipse((14, 14, 82, 82), fill=COVER_GOLD, outline=COVER_INK, width=4)
        draw.ellipse((25, 25, 71, 71), fill=COVER_LIGHT, outline=COVER_INK, width=3)
        if motif == 'clock':
            draw.line(((48, 33), (48, 48), (58, 55)), fill=COVER_INK, width=5)
        else:
            draw.regular_polygon((48, 48, 15), 6, fill=COVER_SHADE, outline=COVER_INK)
            draw.regular_polygon((48, 48, 8), 6, fill=COVER_INK)
    elif motif == 'shield':
        draw.polygon(((48, 5), (84, 20), (84, 52), (74, 72), (48, 91), (22, 72), (12, 52), (12, 20)),
                     fill=COVER_GOLD, outline=COVER_INK, width=4)
        draw.polygon(((48, 17), (72, 28), (72, 51), (64, 66), (48, 78), (32, 66), (24, 51), (24, 28)),
                     fill=COVER_LIGHT)
        draw.line(((32, 45), (44, 59), (63, 35)), fill=COVER_INK, width=7, joint='curve')
    elif motif == 'chest':
        draw.polygon(((9, 38), (20, 19), (69, 14), (85, 31), (85, 74), (71, 83), (10, 76)),
                     fill=COVER_SHADE, outline=COVER_INK, width=4)
        draw.polygon(((10, 41), (70, 40), (83, 31), (83, 43), (71, 53), (10, 52)), fill=COVER_GOLD)
        draw.line(((70, 42), (70, 81)), fill=COVER_GOLD, width=5)
        draw.rectangle((34, 42, 48, 61), fill=COVER_LIGHT, outline=COVER_INK, width=2)
        draw.rectangle((39, 48, 43, 55), fill=COVER_INK)
    else:
        draw.polygon(((16, 7), (76, 7), (86, 17), (86, 80), (76, 91), (16, 91), (7, 81), (7, 17)),
                     fill=COVER_LIGHT, outline=COVER_INK, width=4)
        if motif == 'chart':
            for x, height in ((24, 16), (40, 29), (56, 43)):
                draw.rectangle((x, 70 - height, x + 12, 70), fill=COVER_GOLD, outline=COVER_INK, width=2)
            draw.line(((21, 71), (73, 71)), fill=COVER_INK, width=3)
        else:
            for y in (28, 47, 66):
                draw.line(((21, y), (27, y + 5), (35, y - 4)), fill=COVER_SHADE, width=3)
                draw.rectangle((44, y, 69, y + 2), fill=COVER_INK)
    return sprite


def _sticker_text_block(px, canvas, text, cx, cy, width, preferred_size, *, max_rows=2, fill=(52, 46, 42)):
    """Render thick white-sticker-outlined bold dark text matching the reference notebook-grid cover style."""
    size = preferred_size
    rows = [text]
    for size in range(preferred_size, 32, -2):
        rows = list(wrap((text,), px.font(size), width))
        if len(rows) <= max_rows:
            break
    if len(rows) > max_rows:
        rows = rows[:max_rows]
        while rows[-1] and px.font(size).getlength(rows[-1] + '…') > width:
            rows[-1] = rows[-1][:-1]
        rows[-1] += '…'
    step = size * 1.18
    font = px.font(size)
    draw = ImageDraw.Draw(canvas)
    outline_w = max(8, round(size * 0.14))
    shadow_off = max(4, round(size * 0.06))
    for index, row in enumerate(rows):
        y = cy + (index - (len(rows) - 1) / 2) * step
        # Soft dark drop shadow behind white sticker border
        draw.text((cx + shadow_off, y + shadow_off), row, font=font, fill=(138, 122, 102, 165),
                  stroke_width=outline_w, stroke_fill=(138, 122, 102, 165), anchor='mm')
        # Outer thin dark ink contour + crisp thick white sticker ring + dark charcoal fill
        draw.text((cx, y), row, font=font, fill=(255, 255, 255, 255),
                  stroke_width=outline_w + 3, stroke_fill=(68, 56, 48, 255), anchor='mm')
        draw.text((cx, y), row, font=font, fill=(255, 255, 255, 255),
                  stroke_width=outline_w, stroke_fill=(255, 255, 255, 255), anchor='mm')
        draw.text((cx, y), row, font=font, fill=fill + (255,),
                  stroke_width=max(2, round(size * 0.03)), stroke_fill=(38, 34, 30, 255), anchor='mm')


def _extract_cover_pair_labels(body: str, title: str) -> tuple[str, str]:
    """Extract two short real concept/product labels from body/title for comparison plaques."""
    text = f'{title} {body}'
    m_vs = re.search(
        r'([\u4e00-\u9fffA-Za-z0-9]{2,10}?)\s*(?:对比|还是|和|与|vs|VS)\s*'
        r'([\u4e00-\u9fffA-Za-z0-9]{2,10}?)(?=[，。！？；：、,\s]|怎么|如何|哪个|哪款|区别|谁更|值不值|能不能|$)',
        text,
    )
    if m_vs:
        left = re.sub(r'^(?:在|把|将|给|买|选|看)', '', m_vs.group(1)).strip()[:9]
        right = re.sub(r'(?:怎么|如何|哪个|哪款|区别).*$', '', m_vs.group(2)).strip()[:9]
        if len(left) >= 2 and len(right) >= 2:
            return left, right
    clauses = [c.strip() for c in re.split(r'[，。！？；：、,\n]+', body or '') if 2 <= len(c.strip()) <= 8]
    if len(clauses) >= 2:
        return clauses[0][:8], clauses[1][:8]
    return '核心要点', '关键做法'


def _extract_cover_bottom_hook(title: str, reference_title: str, body: str) -> str:
    for cand in (reference_title, title):
        txt = display_text(cand)
        if '？' in txt or '?' in txt:
            seg = re.split(r'[？?]', txt)[0].strip() + '？'
            if 4 <= len(seg) <= 16:
                return seg
    parts = [p.strip() for p in re.split(r'[。！？!?\n]+', body or '') if len(p.strip()) >= 4]
    if parts:
        first = re.split(r'[，,；;]', parts[0])[0].strip()
        if first:
            return first[:14]
    return display_text(reference_title or title)[:14]


def cover_title(px, canvas, title, cx, cy, width, preferred_size):
    _sticker_text_block(px, canvas, title, cx, cy, width, preferred_size, max_rows=2)


def _pixel_title_block(px, canvas, text, cx, cy, width, preferred_size, *,
                       fill=(255, 224, 118), outline=(22, 18, 28), shadow=(10, 12, 20), max_rows=2):
    """Crisp pixel-styled high-contrast title block matching dark pixel stages."""
    text = display_text(text)
    if not text:
        return
    size = preferred_size
    rows = [text]
    for size in range(preferred_size, 32, -2):
        rows = list(wrap((text,), px.font(size), width))
        if len(rows) <= max_rows:
            break
    if len(rows) > max_rows:
        rows = rows[:max_rows]
        while rows[-1] and px.font(size).getlength(rows[-1] + '…') > width:
            rows[-1] = rows[-1][:-1]
        rows[-1] += '…'
    step = size * 1.18
    font = px.font(size)
    draw = ImageDraw.Draw(canvas)
    outline_w = max(5, round(size * 0.09))
    shadow_off = max(5, round(size * 0.07))
    for index, row in enumerate(rows):
        y = cy + (index - (len(rows) - 1) / 2) * step
        draw.text((cx + shadow_off, y + shadow_off), row, font=font, fill=shadow + (220,),
                  stroke_width=outline_w, stroke_fill=shadow + (220,), anchor='mm')
        draw.text((cx, y), row, font=font, fill=fill + (255,),
                  stroke_width=outline_w, stroke_fill=outline + (255,), anchor='mm')


def cover_image(px, path, size, title, sprites, character, colors, *, body='', reference_title='', variant='arcade'):
    width, height = size
    portrait = height > width
    vkey = (variant or 'arcade').strip().lower()
    if vkey == 'console':
        bg_top, bg_bot = (12, 30, 38), (22, 54, 62)
        grid_line = (38, 92, 98, 120)
        title_fill, title_outline = (242, 250, 252), (10, 24, 30)
        arrow_fill, arrow_outline = (74, 214, 188, 255), (12, 28, 34, 255)
        plaque_fill, plaque_border, plaque_text = (16, 44, 52, 245), (74, 214, 188, 255), (242, 250, 252, 255)
        star_colors = ((74, 214, 188, 220), (245, 194, 73, 210))
    elif vkey == 'quest':
        bg_top, bg_bot = (36, 26, 21), (62, 42, 30)
        grid_line = (104, 72, 48, 95)
        title_fill, title_outline = (255, 216, 108), (34, 20, 14)
        arrow_fill, arrow_outline = (242, 157, 83, 255), (38, 24, 16, 255)
        plaque_fill, plaque_border, plaque_text = (78, 46, 30, 245), (242, 192, 104, 255), (255, 244, 218, 255)
        star_colors = ((255, 212, 102, 230), (242, 157, 83, 210))
    else:
        # arcade: Jaycen v5 dark dusk-city pixel stage
        bg_top, bg_bot = (18, 27, 50), (48, 44, 76)
        grid_line = (72, 82, 124, 90)
        title_fill, title_outline = (255, 218, 108), (20, 16, 30)
        arrow_fill, arrow_outline = (255, 196, 78, 255), (26, 20, 34, 255)
        plaque_fill, plaque_border, plaque_text = (108, 44, 34, 245), (248, 198, 96, 255), (255, 246, 226, 255)
        star_colors = ((255, 236, 168, 230), (168, 208, 255, 200))

    canvas = Image.new('RGBA', (width, height), bg_top + (255,))
    draw = ImageDraw.Draw(canvas)
    # Stepped pixel gradient backdrop (authentic 16-bit band aesthetic)
    band_h = 18
    for y in range(0, height, band_h):
        ratio = y / max(1, height - 1)
        c = tuple(int(round(bg_top[i] + (bg_bot[i] - bg_top[i]) * ratio)) for i in range(3))
        draw.rectangle((0, y, width, min(height, y + band_h)), fill=c + (255,))
    if vkey == 'console':
        step = 48
        for x in range(0, width, step):
            draw.line((x, 0, x, height), fill=grid_line, width=2)
        for y in range(0, height, step):
            draw.line((0, y, width, y), fill=grid_line, width=2)
    else:
        # Pixel city skyline silhouette along lower horizon
        rng = random.Random(2026 if vkey == 'arcade' else 2027)
        skyline_base = int(height * 0.88)
        bx = 0
        while bx < width:
            bw = rng.choice((64, 80, 96, 112))
            bh = rng.randint(int(height * 0.14), int(height * 0.30))
            b_color = (14, 20, 38, 230) if vkey == 'arcade' else (30, 20, 16, 225)
            draw.rectangle((bx, skyline_base - bh, bx + bw - 6, height), fill=b_color)
            win_c = (255, 212, 118, 210) if vkey == 'arcade' else (248, 174, 86, 210)
            for wy in range(skyline_base - bh + 18, skyline_base - 18, 26):
                for wx in range(bx + 12, bx + bw - 22, 22):
                    if rng.random() < 0.42:
                        draw.rectangle((wx, wy, wx + 10, wy + 12), fill=win_c)
            bx += bw
        for _ in range(28):
            sx = rng.randint(16, width - 16)
            sy = rng.randint(16, int(height * 0.46))
            sz = rng.choice((4, 6))
            draw.rectangle((sx, sy, sx + sz, sy + sz), fill=rng.choice(star_colors))

    # Outer pixel frame border
    pad = 18
    draw.rectangle((pad, pad, width - pad, height - pad), outline=plaque_border, width=4)

    # 1) Top pixel-styled bold headline (strictly follows draft title verbatim)
    top_y = int(height * (0.155 if portrait else 0.175))
    clean_title_txt = display_text(title)
    manual_parts = [p.strip() for p in re.split(r'[｜|]', clean_title_txt) if p.strip()]
    top_txt = manual_parts[0][:20] if len(manual_parts) >= 2 else clean_title_txt[:24]
    _pixel_title_block(px, canvas, top_txt, width // 2, top_y,
                       int(width * 0.86), 94 if portrait else 88,
                       fill=title_fill, outline=title_outline, max_rows=2)

    # 2) Middle paired pixel props + bidirectional pixel arrow + dark pixel signboard plaques
    mid_y = int(height * (0.52 if portrait else 0.50))
    spread = int(width * (0.25 if portrait else 0.22))
    prop_sz = int(min(width, height) * (0.27 if portrait else 0.26))
    left_sprite = sprites[0] if sprites else cover_sprite(px, 'shield')
    right_sprite = sprites[1] if len(sprites) > 1 else cover_sprite(px, 'coin')
    px.put(canvas, left_sprite.resize((prop_sz, prop_sz), Image.Resampling.NEAREST), width // 2 - spread, mid_y)
    px.put(canvas, right_sprite.resize((prop_sz, prop_sz), Image.Resampling.NEAREST), width // 2 + spread, mid_y)

    ay = mid_y + int(prop_sz * 0.18)
    ax = width // 2
    aw = int(width * 0.048)
    ah = 14
    arrow_pts = [
        (ax - aw, ay), (ax - aw + 22, ay - ah - 8), (ax - aw + 22, ay - ah // 2),
        (ax + aw - 22, ay - ah // 2), (ax + aw - 22, ay - ah - 8), (ax + aw, ay),
        (ax + aw - 22, ay + ah + 8), (ax + aw - 22, ay + ah // 2),
        (ax - aw + 22, ay + ah // 2), (ax - aw + 22, ay + ah + 8),
    ]
    draw.polygon(arrow_pts, fill=arrow_fill, outline=arrow_outline)

    lbl_l, lbl_r = _extract_cover_pair_labels(body, f'{reference_title} {title}')
    plaque_y = mid_y + prop_sz // 2 + (54 if portrait else 44)
    plaque_w = int(width * (0.37 if portrait else 0.30))
    plaque_h = 68 if portrait else 62
    plaque_font = px.font(34 if portrait else 32)
    for pcx, lbl in ((width // 2 - spread, lbl_l), (width // 2 + spread, lbl_r)):
        box = (pcx - plaque_w // 2, plaque_y - plaque_h // 2, pcx + plaque_w // 2, plaque_y + plaque_h // 2)
        draw.rectangle((box[0] + 6, box[1] + 6, box[2] + 6, box[3] + 6), fill=(10, 10, 16, 180))
        draw.rectangle(box, fill=plaque_fill, outline=plaque_border, width=4)
        draw.text((pcx, plaque_y), display_text(lbl)[:9], font=plaque_font, fill=plaque_text, anchor='mm')

    # 3) Optional bottom subtitle ONLY when title explicitly uses a two-part `｜` split
    if len(manual_parts) >= 2:
        bot_y = int(height * (0.87 if portrait else 0.875))
        _pixel_title_block(px, canvas, manual_parts[1][:20], width // 2, bot_y,
                           int(width * 0.78), 62 if portrait else 54,
                           fill=(255, 248, 232), outline=title_outline, max_rows=2)

    canvas.convert('RGB').save(path, 'PNG')


def render_covers(px, directory, title, body, *, palette=0, variant='arcade', reference_title=''):
    motif_title = f'{reference_title} {title}'.strip() if reference_title else title
    sprites = [cover_sprite(px, motif) for motif in cover_motifs(body, motif_title)]
    variant_palettes = {
        'console': ((18, 42, 48), (26, 60, 66), (42, 92, 98), (74, 214, 188), (12, 28, 34)),
        'quest': ((243, 224, 195), (235, 206, 167), (205, 173, 128), (242, 157, 83), (207, 153, 104)),
    }
    colors = variant_palettes.get(variant, COVER_COLORS[palette % len(COVER_COLORS)])
    accent = PALETTES[palette % len(PALETTES)][3]
    character, _ = variant_characters(px, variant, accent)
    cover_image(px, directory / 'cover-portrait.png', PORTRAIT_COVER, title, sprites, character, colors,
                body=body, reference_title=reference_title, variant=variant)
    cover_image(px, directory / 'cover-landscape.png', LANDSCAPE_COVER, title, sprites, character, colors,
                body=body, reference_title=reference_title, variant=variant)


def find_transcribe_script(skill_dir: Path) -> Path | None:
    for cand in (
        Path(skill_dir).resolve() / 'scripts' / 'transcribe.py',
        Path(__file__).resolve().parent / 'transcribe.py',
        Path.home() / '.codex' / 'skills' / 'pixel-explainer-video' / 'scripts' / 'transcribe.py',
    ):
        if cand.is_file():
            return cand
    return None


def cached_whisper_model() -> Path | None:
    cache_dirs: list[Path] = []
    if os.environ.get('HF_HOME'):
        cache_dirs.append(Path(os.environ['HF_HOME']).expanduser() / 'hub')
    runtime_dir = os.environ.get('ACQUISITION_VIDEO_RUNTIME_DIR', '').strip()
    if not runtime_dir and os.environ.get('ACQUISITION_DATA_DIR', '').strip():
        runtime_dir = str(Path(os.environ['ACQUISITION_DATA_DIR']).expanduser().resolve() / 'video-runtime')
    if runtime_dir:
        cache_dirs.append(Path(runtime_dir).expanduser() / 'hf-cache' / 'hub')
    cache_dirs.append(Path.home() / '.cache/huggingface/hub')
    return next(
        (path for cache in cache_dirs
         if cache.is_dir()
         for size in ('small', 'base', 'medium')
         for path in sorted(cache.glob(f'models--Systran--faster-whisper-{size}/snapshots/*'))
         if (path / 'model.bin').is_file() and (path / 'config.json').is_file()),
        None,
    )


def word_align_ready(skill_dir: Path) -> bool:
    return bool(
        find_transcribe_script(skill_dir)
        and importlib.util.find_spec('faster_whisper') is not None
        and cached_whisper_model() is not None
    )


JAYCEN_FRAME_STATS = {'jaycen': 0, 'fallback': 0, 'sidescroll': 0}


def _write_jaycen_coverage(directory: Path) -> None:
    """Persist real Jaycen v5 frame coverage into pixel-render.json so admins can audit full-version usage."""
    meta_path = directory / 'pixel-render.json'
    try:
        meta = json.loads(meta_path.read_text(encoding='utf-8')) if meta_path.is_file() else {}
    except (OSError, ValueError):
        meta = {}
    total = sum(JAYCEN_FRAME_STATS.values())
    meta['jaycen_frames'] = dict(JAYCEN_FRAME_STATS)
    meta['jaycen_coverage'] = round(JAYCEN_FRAME_STATS['jaycen'] / total, 4) if total else 0.0
    if JAYCEN_FRAME_STATS['jaycen'] == 0:
        meta['pixel_engine'] = 'pixkit'
    meta_path.write_text(json.dumps(meta, ensure_ascii=False), encoding='utf-8')


def offline_timeline(px, skill_dir, voice, body, duration):
    """Run local faster-whisper word alignment via scripts/transcribe.py when cached."""
    transcribe = find_transcribe_script(skill_dir)
    if not transcribe or importlib.util.find_spec('faster_whisper') is None:
        return None
    model = cached_whisper_model()
    if model is None:
        return None
    try:
        with TemporaryDirectory(prefix='pixel-word-timing-', dir=voice.parent) as temp:
            subprocess.run(
                [sys.executable, str(transcribe), str(voice), temp, '--model', str(model)],
                env={**os.environ, 'HF_HUB_OFFLINE': '1', 'HF_HUB_DISABLE_TELEMETRY': '1'},
                check=True,
                capture_output=True,
                timeout=max(180, min(360, duration * 3)),
            )
            timeline = px.Timeline(Path(temp) / 'words.json')
        approved = ''.join(char for char in body if char.isalnum())
        heard = ''.join(char for char in timeline.text if char.isalnum())
        if not heard or SequenceMatcher(None, approved, heard, autojunk=False).ratio() < .65:
            return None
        timeline.align_script(body)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return timeline


def aligned_time(timeline, phrase, start, end, fallback):
    if timeline and phrase:
        try:
            position = timeline.cue(phrase, after=start)
        except ValueError:
            return fallback
        if start - .05 <= position < end:
            return max(start, position)
    return fallback


def cue_time(beat, captions, timeline=None):
    cue = display_text(beat.get('cue') or '')
    for start, end, text in captions:
        if start >= beat['end'] or end <= beat['start']:
            continue
        if cue and cue in text:
            fraction = min(.86, (text.index(cue) + len(cue) / 2) / max(1, len(text)))
            fallback = start + (end - start) * fraction
            return aligned_time(timeline, cue, start, end, fallback)
    default = beat['start'] + min(.6, (beat['end'] - beat['start']) * .3)
    return aligned_time(timeline, cue, beat['start'], beat['end'], default)


def _tint_and_fit_bg(px, raw_bg, variant: str, palette: int, *, tone: str | None = None) -> Image.Image:
    """Adapt an official pixkit background to current (LW, LH) without destructive sliver cropping."""
    if isinstance(raw_bg, tuple):
        raw_bg = raw_bg[0]
    landscape = px.LW >= px.LH
    bg = raw_bg.convert('RGBA')
    if landscape:
        if bg.size != (px.LW, px.LH):
            bg = bg.resize((px.LW, px.LH), Image.Resampling.NEAREST)
    else:
        top_col = PALETTES[palette][0]
        bot_col = PALETTES[palette][2]
        composed = Image.new('RGBA', (px.LW, px.LH), top_col + (255,))
        draw = ImageDraw.Draw(composed)
        for y in range(px.LH):
            k = y / max(1, px.LH - 1)
            c = px.mix(top_col, bot_col, k)
            draw.line((0, y, px.LW, y), fill=c + (255,))
        crop_w = int(bg.width * 0.68)
        left = (bg.width - crop_w) // 2
        cropped = bg.crop((left, 0, left + crop_w, bg.height))
        target_h = int(px.LW * cropped.height / max(1, cropped.width))
        scaled = cropped.resize((px.LW, min(px.LH - 46, max(150, target_h))), Image.Resampling.NEAREST)
        paste_y = px.LH - scaled.height - 34
        composed.alpha_composite(scaled, (0, max(36, paste_y)))
        floor_y = px.LH - 36
        draw.rectangle((0, floor_y, px.LW, px.LH), fill=px.mix(bot_col, (8, 8, 16), 0.45) + (255,))
        draw.line((0, floor_y, px.LW, floor_y), fill=PALETTES[palette][3] + (140,))
        bg = composed

    # Distinct atmospheric grading per variant + explicit user warm/cool tone directive
    if tone == 'warm':
        tint_color, tint_alpha = (118, 44, 18), 0.36
    elif tone == 'cool':
        tint_color, tint_alpha = (8, 56, 86), 0.36
    elif variant == 'console':
        tint_color, tint_alpha = (10, 58, 66), 0.28
    elif variant == 'quest':
        tint_color, tint_alpha = (96, 46, 18), 0.34
    else:
        tint_color, tint_alpha = (22, 12, 54), 0.22
    overlay = Image.new('RGBA', bg.size, tint_color + (int(255 * tint_alpha),))
    bg.alpha_composite(overlay)
    if variant == 'quest':
        draw = ImageDraw.Draw(bg)
        draw.rectangle((2, 2, bg.width - 3, bg.height - 3), outline=(244, 182, 92, 140))
    return bg


def build_stage_backgrounds(px, variant: str, palette: int, *, tone: str | None = None) -> dict[str, Image.Image]:
    """Generate full library of official pixkit backgrounds tuned for variant & aspect ratio."""
    orig = (px.LW, px.LH)
    px.LW, px.LH = 480, 270
    try:
        factories = {
            'city': lambda: px.bg_city_night(),
            'study': lambda: px.bg_study(),
            'chalk': lambda: px.bg_chalk_room(),
            'classroom': lambda: px.bg_classroom(),
            'stage': lambda: px.bg_stage(),
            'street': lambda: px.bg_street(),
            'live': lambda: px.bg_live_room(),
            'hall': lambda: px.bg_hall(),
            'chasm': lambda: px.bg_chasm(),
            'land': lambda: px.bg_land(),
            'calendar': lambda: px.bg_calendar(),
        }
        raw = {name: fn() for name, fn in factories.items()}
    finally:
        px.LW, px.LH = orig
    # Variant-distinct default hero backdrops so arcade/console/quest feel worlds apart
    if variant == 'console':
        raw['city'] = raw['classroom']
    elif variant == 'quest':
        raw['city'] = raw['land']
    return {name: _tint_and_fit_bg(px, img, variant, palette, tone=tone) for name, img in raw.items()}


def variant_characters(px, variant, accent):
    if variant == 'console':
        host = px.make_character(hair='slick', top='tee', top_color=(28, 142, 134), bottom_color=(22, 34, 46))
        other = px.make_character(hair='spiky', top='suit', top_color=(56, 178, 152), bottom_color=(32, 46, 58))
    elif variant == 'quest':
        host = px.make_character(hair='bob', top='suit', top_color=(204, 98, 44), bottom_color=(68, 44, 32))
        other = px.make_character(hair='slick', top='tee', top_color=(228, 168, 64), bottom_color=(78, 52, 38))
    else:
        host = px.make_character(hair='bob', glasses='round', mouth='smile',
                                 top_color=px.mix(accent, (148, 54, 94), .55), bottom_color=(34, 30, 62))
        other = px.make_character(hair='slick', top='suit', top_color=(72, 134, 214), bottom_color=(42, 44, 72))
    return host, other


def _draw_pill_badge(px, canvas, cx, cy, text, bg, fg, *, font_size=22, anchor='c', max_chars=24):
    """Draw a high-contrast pill badge with crisp stroke-free text (no black-on-black ink smear)."""
    label = display_text(text)[:max_chars]
    bw = max(92, int(px.font(font_size).getlength(label)) + 34)
    bh = max(44, font_size + 22)
    box = px.panel(bw, bh, fg, bg)
    draw_cx = cx + bw // 2 if anchor == 'l' else cx
    px.put(canvas, box, draw_cx, cy)
    # Crisp stroke=0 inside solid pill prevents faux-bold muddying on CJK characters
    px.put(canvas, px.txt(label, font_size, fg, stroke=0), draw_cx, cy)
    return bw


def _draw_left_wrapped(px, canvas, text, x, cy, width, size, *, color=(244, 248, 255), stroke=1, max_rows=2, alpha=1.0):
    """Left-aligned clean wrapped text with minimal stroke for razor-sharp CJK legibility."""
    font_size = size
    rows = [text]
    for font_size in range(size, 18, -2):
        rows = list(wrap((text,), px.font(font_size), width))
        if len(rows) <= max_rows:
            break
    if len(rows) > max_rows:
        rows = rows[:max_rows]
        tail = rows[-1]
        while tail and px.font(font_size).getlength(tail + '…') > width:
            tail = tail[:-1]
        rows[-1] = tail + '…'
    step = font_size * 1.26
    for idx, line in enumerate(rows):
        y = cy + (idx - (len(rows) - 1) / 2) * step
        px.put(canvas, px.txt(line, font_size, color, stroke=stroke), x, y, alpha, anchor='l')


def _draw_structured_card(px, canvas, cx, cy, w, h, heading, body_text, *, border, fill, title_color, alpha=1.0, scale=1.0):
    box = px.panel(w, h, border, fill).copy()
    draw = ImageDraw.Draw(box)
    draw.rectangle((6, 6, w - 6, 62), fill=px.mix(border, fill, 0.58) + (255,))
    px.put(box, px.txt(display_text(heading)[:12], 26, title_color, stroke=3), w // 2, 34)
    title_block(px, box, display_text(body_text)[:34], w // 2, (h + 56) // 2, w - 56, 30 if w >= 480 else 25,
                color=(246, 248, 255), stroke=3, max_rows=4)
    px.put(canvas, box, cx, cy, alpha, scale)


def _draw_pixel_bars(px, canvas, bars, t, trigger, rect, panel_fill, panel_border, accent):
    """Draw animated crisp pixel-art data bar chart inside a framed pixel HUD."""
    x0, y0, x1, y1 = rect
    w, h = x1 - x0, y1 - y0
    panel = px.panel(w, h, panel_border, panel_fill)
    px.put(canvas, panel, (x0 + x1) // 2, (y0 + y1) // 2)
    draw = ImageDraw.Draw(canvas)
    rows = bars[:4]
    if not rows:
        return
    pad_x = int(w * 0.06)
    pad_y = int(h * 0.14)
    row_h = max(44, (h - 2 * pad_y) // len(rows))
    label_w = int(w * 0.28)
    val_w = int(w * 0.18)
    bar_x0 = x0 + pad_x + label_w + 14
    bar_max_w = max(80, w - 2 * pad_x - label_w - val_w - 28)
    tone_colors = {
        'accent': accent,
        'warn': (236, 92, 82),
        'ok': (92, 218, 146),
        'default': (112, 186, 246),
    }
    for idx, item in enumerate(rows):
        cy = y0 + pad_y + idx * row_h + row_h // 2
        local_t = trigger + idx * 0.16
        grow = px.ease_out(px.clamp((t - local_t) / 0.45))
        lbl = display_text(item.get('label', ''))[:10]
        px.put(canvas, px.txt(lbl, 26 if w >= 720 else 22, (238, 242, 250), stroke=3),
               x0 + pad_x + label_w // 2, cy)
        bh = min(32, max(20, row_h - 18))
        by0 = cy - bh // 2
        draw.rectangle((bar_x0, by0, bar_x0 + bar_max_w, by0 + bh),
                       fill=(16, 20, 32, 220), outline=(92, 108, 134, 200), width=2)
        ratio = max(0.06, min(1.0, float(item.get('value', 50)) / max(0.1, float(item.get('max', 100)))))
        fw = max(6, int(bar_max_w * ratio * grow))
        col = tone_colors.get(item.get('tone', 'default'), accent)
        if grow > 0.02:
            draw.rectangle((bar_x0 + 2, by0 + 2, bar_x0 + fw, by0 + bh - 2), fill=col + (255,))
            hi_col = px.mix(col, (255, 255, 255), 0.35)
            draw.rectangle((bar_x0 + 2, by0 + 2, bar_x0 + fw, by0 + 6), fill=hi_col + (255,))
            vt = display_text(item.get('value_text', ''))[:10]
            px.put(canvas, px.txt(vt, 26 if w >= 720 else 22, col, stroke=3),
                   bar_x0 + bar_max_w + val_w // 2 + 10, cy)


def _draw_formula_tiles(px, canvas, parts, t, trigger, cx, cy, max_w, panel_fill, accent):
    items = parts[:5]
    if not items:
        return
    n = len(items)
    slot_w = min(260, max(108, max_w // max(1, n)))
    total_w = slot_w * n
    start_x = cx - total_w // 2 + slot_w // 2
    for idx, part in enumerate(items):
        at = trigger + idx * 0.18
        if t < at:
            continue
        alpha, scale = px.pop_k(t, at)
        role = part.get('role', 'term')
        text = display_text(part.get('text', ''))[:9]
        sub = display_text(part.get('sub', ''))[:8]
        tx = start_x + idx * slot_w
        if role == 'op':
            px.put(canvas, px.txt(text, 52 if max_w >= 1100 else 38, px.GOLD, stroke=5), tx, cy, alpha, scale)
        else:
            border = px.GOLD if role == 'res' else accent
            fill = px.mix(panel_fill, border, 0.22) if role == 'res' else panel_fill
            box = px.panel(slot_w - 16, 114 if max_w >= 1100 else 92, border, fill)
            px.put(canvas, box, tx, cy, alpha, scale)
            title_block(px, canvas, text, tx, cy - (10 if sub else 0), slot_w - 36,
                        32 if max_w >= 1100 else 24, color=px.GOLD if role == 'res' else (250, 250, 255), max_rows=2)
            if sub:
                px.put(canvas, px.txt(sub, 20 if max_w >= 1100 else 17, (196, 206, 224), stroke=2),
                       tx, cy + (34 if max_w >= 1100 else 28), alpha)


def _draw_receipt_card(px, canvas, receipt, t, trigger, cx, cy, width, height, panel_fill, panel_border, accent):
    card = px.panel(width, height, panel_border, panel_fill)
    px.put(canvas, card, cx, cy)
    x0, y0 = cx - width // 2, cy - height // 2
    draw = ImageDraw.Draw(canvas)
    header = display_text(receipt.get('header', '核对清单'))[:14]
    draw.rectangle((x0 + 6, y0 + 6, x0 + width - 6, y0 + 60), fill=px.mix(panel_border, panel_fill, 0.65) + (255,))
    px.put(canvas, px.txt(header, 28, px.GOLD, stroke=3), cx, y0 + 34)
    rows = receipt.get('rows') or []
    row_y = y0 + 96
    row_step = max(48, (height - 170) // max(1, len(rows)))
    for idx, row in enumerate(rows[:4]):
        at = trigger + idx * 0.18
        if t < at:
            continue
        alpha, _ = px.pop_k(t, at)
        ry = row_y + idx * row_step
        k_txt = display_text(row.get('k', ''))[:13]
        v_txt = display_text(row.get('v', ''))[:10]
        px.put(canvas, px.txt('▪ ' + k_txt, 25 if width >= 620 else 21, (242, 246, 252), stroke=1),
               x0 + 28, ry, alpha, anchor='l')
        px.put(canvas, px.txt(v_txt, 25 if width >= 620 else 21, accent, stroke=1),
               x0 + width - 28, ry, alpha, anchor='r')
        draw.line((x0 + 24, ry + row_step // 2, x0 + width - 24, ry + row_step // 2),
                  fill=(140, 152, 178, 80), width=1)
    total_at = trigger + len(rows) * 0.18 + 0.12
    if t >= total_at:
        alpha, scale = px.pop_k(t, total_at)
        tot = display_text(receipt.get('total', ''))[:16]
        px.put(canvas, px.txt('结论 · ' + tot, 28 if width >= 620 else 23, px.GOLD, stroke=4),
               cx, y0 + height - 42, alpha, scale)


def _draw_stamp_badge(px, canvas, text, x, y, color, t, trigger):
    if not text or t < trigger:
        return
    alpha, scale = px.pop_k(t, trigger)
    badge_w = max(124, len(text) * 28 + 38)
    box = px.panel(badge_w, 48, color, px.mix(color, (18, 14, 24), 0.72))
    px.put(canvas, box, x, y, alpha, scale)
    px.put(canvas, px.txt(display_text(text)[:8], 24, color, stroke=3), x, y, alpha, scale)


def _build_outro_line(persona: dict | None) -> str:
    if not isinstance(persona, dict):
        return ''
    name = display_text(persona.get('name') or '')[:12]
    role = display_text(persona.get('role') or '')[:18]
    if name and role:
        return f'我是{name}，{role}。'
    if name:
        return f'我是{name}。'
    if role:
        return f'我是{role}。'
    return ''


def _draw_gold_namecard(px, canvas, persona: dict | None, t: float) -> int:
    """Render a persistent luminous gold-bordered business-card badge pinned at top-left.

    Returns the right-edge X coordinate of the drawn namecard (or 0 if no persona).
    """
    if not isinstance(persona, dict):
        return 0
    name = display_text(persona.get('name') or '')[:12]
    role = display_text(persona.get('industry') or persona.get('role') or '')[:16]
    if not name and not role:
        return 0
    if not name:
        name, role = role[:12], ''

    landscape = px.W > px.H
    x0 = 42 if landscape else 24
    y0 = 72 if landscape else 68
    card_h = 74 if landscape else 64
    name_size = 24 if landscape else 21
    role_size = 17 if landscape else 15
    tag_size = 13 if landscape else 12
    medallion = 46 if landscape else 40

    name_w = int(px.font(name_size).getlength(name))
    tag_txt = '主理人'
    show_tag = bool(role and '主理人' not in role)
    tag_w = int(px.font(tag_size).getlength(tag_txt)) + 16 if show_tag else 0
    role_w = int(px.font(role_size).getlength(role)) if role else 0
    text_block_w = max(name_w + (tag_w + 10 if tag_w else 0), role_w)
    card_w = min(500 if landscape else 440, max(240 if landscape else 210, medallion + 34 + text_block_w + 26))
    x1, y1 = x0 + card_w, y0 + card_h

    layer = Image.new('RGBA', canvas.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    # Soft outer dark drop shadow + warm golden luminous halo (keeps high contrast even on light cream/kraft paper!)
    d.rounded_rectangle((x0 - 7, y0 - 7, x1 + 7, y1 + 7), radius=19, fill=(10, 14, 24, 118))
    d.rounded_rectangle((x0 - 4, y0 - 4, x1 + 4, y1 + 4), radius=16, fill=(255, 214, 96, 92))
    # Opaque luxury obsidian card body (never use semi-transparent draw over the same RGBA layer which overwrites alpha!)
    d.rounded_rectangle((x0, y0, x1, y1), radius=13, fill=(14, 18, 28, 248))
    # Subtle pre-blended top specular gold tint (keeps alpha=248 opaque so light paper NEVER bleeds through!)
    d.rounded_rectangle((x0 + 2, y0 + 2, x1 - 2, y0 + card_h // 2), radius=11, fill=(32, 34, 44, 248))
    # Bright metallic gold outer border + warm champagne inner highlight line
    d.rounded_rectangle((x0, y0, x1, y1), radius=13, outline=(248, 200, 76, 255), width=3)
    d.rounded_rectangle((x0 + 3, y0 + 3, x1 - 3, y1 - 3), radius=10, outline=(255, 242, 188, 195), width=1)
    # Left gold vertical bar + monogram medallion
    mx0 = x0 + 14
    my0 = y0 + (card_h - medallion) // 2
    d.rounded_rectangle((mx0, my0, mx0 + medallion, my0 + medallion), radius=10,
                        fill=(248, 200, 76, 255), outline=(255, 244, 198, 255), width=2)
    # Subtle animated corner sparkle on top-right gold rim
    pulse = 0.55 + 0.45 * math.sin(t * 3.2)
    d.ellipse((x1 - 16, y0 + 8, x1 - 8, y0 + 16), fill=(255, 246, 196, int(150 + 100 * pulse)))
    canvas.alpha_composite(layer)

    # Monogram initial + crisp executive business card text (stroke=0 for zero muddying)
    initial = name[0]
    px.put(canvas, px.txt(initial, 24 if landscape else 20, (28, 20, 10), stroke=0),
           mx0 + medallion // 2, my0 + medallion // 2)
    tx = mx0 + medallion + 14
    if role:
        name_cy = y0 + int(card_h * 0.34)
        role_cy = y0 + int(card_h * 0.72)
        px.put(canvas, px.txt(name, name_size, (255, 228, 136), stroke=0), tx, name_cy, anchor='l')
        # Small subtle gold pill tag beside boss name (omit if role already contains 主理人)
        tag_x0 = tx + name_w + 10
        if show_tag and tag_x0 + tag_w < x1 - 14:
            tl = Image.new('RGBA', canvas.size, (0, 0, 0, 0))
            td = ImageDraw.Draw(tl)
            td.rounded_rectangle((tag_x0, name_cy - 11, tag_x0 + tag_w, name_cy + 11), radius=6,
                                 fill=(248, 200, 76, 48), outline=(248, 200, 76, 190), width=1)
            canvas.alpha_composite(tl)
            px.put(canvas, px.txt(tag_txt, tag_size, (255, 234, 158), stroke=0),
                   tag_x0 + tag_w // 2, name_cy)
        px.put(canvas, px.txt(role, role_size, (244, 248, 255), stroke=0), tx, role_cy, anchor='l')
    else:
        px.put(canvas, px.txt(name, name_size + 2, (255, 228, 136), stroke=0), tx, y0 + card_h // 2, anchor='l')
    return x1


def draw_variant_chrome(px, canvas, variant, accent, part, parts, t, beat_start, trigger, focus, head_img, persona=None, *, jaycen_v5=False):
    """Draw clean variant-distinct HUD chrome + persistent top-left gold boss namecard (zero scanlines, zero overlap)."""
    draw = ImageDraw.Draw(canvas)
    landscape = px.W > px.H
    namecard_right = _draw_gold_namecard(px, canvas, persona, t)
    has_card = namecard_right > 0

    # Jaycen v5 16:9 rule: NO forbidden top-right STAGE/SCORE/LV badges or intrusive full-width top bars!
    # Keep only the persistent top-left gold boss namecard (and collapsing chapter chip drawn by Video.frame).
    if landscape and jaycen_v5:
        return

    if variant == 'console':
        if landscape:
            bar_x0 = (namecard_right + 22) if has_card else 48
            bar_y0, bar_y1 = 86, 132
            bar_cy = (bar_y0 + bar_y1) // 2
            draw.rectangle((bar_x0, bar_y0, px.W - 42, bar_y1), fill=(8, 34, 40, 212), outline=(80, 232, 208, 220), width=2)
            px.put(canvas, px.txt(f'STAGE {part + 1:02d}/{parts:02d}', 20, (118, 246, 220), stroke=0),
                   bar_x0 + 18, bar_cy, anchor='l')
            focus_x = bar_x0 + 188
            max_focus_chars = max(8, min(18, (px.W - 310 - focus_x) // 22))
            if focus_x < px.W - 320:
                px.put(canvas, px.txt(f'> {focus[:max_focus_chars]}', 20, (226, 255, 246), stroke=0),
                       focus_x, bar_cy, anchor='l')
            bar_img = px.progress_bar(210, 14, (part + 1) / max(1, parts), fg=(92, 246, 204), bg=(18, 56, 60))
            px.put(canvas, bar_img, px.W - 168, bar_cy)
        else:
            if has_card:
                _draw_pill_badge(px, canvas, px.W - 92, 100, f'{part + 1:02d}/{parts:02d}', (8, 36, 42), (128, 248, 220), font_size=18)
            else:
                draw.rectangle((28, 74, px.W - 28, 114), fill=(8, 34, 40, 212), outline=(80, 232, 208, 220), width=2)
                px.put(canvas, px.txt(f'STAGE {part + 1:02d}/{parts:02d} > {focus[:12]}', 19, (132, 248, 218), stroke=0),
                       44, 94, anchor='l')
            bar_img = px.progress_bar(px.W - 76, 12, (part + 1) / max(1, parts), fg=(82, 244, 206), bg=(16, 46, 50))
            px.put(canvas, bar_img, px.W // 2, 1104)
    elif variant == 'quest':
        if landscape:
            if has_card:
                _draw_pill_badge(px, canvas, px.W - 156, 108, f'LV.{part + 1} · 第{part + 1}/{parts}站', (92, 50, 24), (255, 224, 148), font_size=20)
            else:
                px.player_hud(canvas, t, beat_start, head_img, '主讲顾问', part + 1, focus[:10])
        else:
            if has_card:
                _draw_pill_badge(px, canvas, px.W - 96, 100, f'第{part + 1}/{parts}站', (92, 50, 24), (255, 214, 130), font_size=18)
            else:
                _draw_pill_badge(px, canvas, 134, 92, f'LV.{part + 1} 冒险图鉴', (112, 62, 28), (255, 238, 196))
                _draw_pill_badge(px, canvas, px.W - 118, 92, f'第 {part + 1}/{parts} 站', (92, 50, 24), (255, 214, 130))
            bar_img = px.progress_bar(px.W - 76, 12, (part + 1) / max(1, parts), fg=(244, 174, 84), bg=(66, 36, 24))
            px.put(canvas, bar_img, px.W // 2, 1104)
    else:
        score = (part + 1) * 1000 + (250 if t >= trigger else 0)
        if landscape:
            if has_card:
                _draw_pill_badge(px, canvas, px.W - 356, 108, f'STAGE {part + 1}/{parts}', (62, 28, 92), (255, 236, 146), font_size=20)
                _draw_pill_badge(px, canvas, px.W - 148, 108, f'SCORE {score:05d}', (136, 46, 86), (255, 244, 198), font_size=20)
            else:
                _draw_pill_badge(px, canvas, 144, 104, f'STAGE {part + 1}/{parts}', (62, 28, 92), (255, 236, 146))
                _draw_pill_badge(px, canvas, px.W - 148, 104, f'SCORE {score:05d}', (136, 46, 86), (255, 244, 198))
            for bx, by, sx, sy in ((26, 70, 1, 1), (px.W - 26, 70, -1, 1), (26, px.H - 26, 1, -1), (px.W - 26, px.H - 26, -1, -1)):
                if has_card and bx < 100 and by < 100:
                    continue
                draw.line(((bx, by), (bx + sx * 36, by)), fill=accent + (230,), width=4)
                draw.line(((bx, by), (bx, by + sy * 36)), fill=accent + (230,), width=4)
        else:
            if has_card:
                _draw_pill_badge(px, canvas, px.W - 96, 100, f'S{part + 1}/{parts}', (62, 28, 92), (255, 236, 146), font_size=18)
            else:
                _draw_pill_badge(px, canvas, 128, 92, f'STAGE {part + 1}/{parts}', (62, 28, 92), (255, 236, 146))
                _draw_pill_badge(px, canvas, px.W - 130, 92, f'SCORE {score:05d}', (136, 46, 86), (255, 244, 198))
            done = max(1, round(12 * (part + 1) / max(1, parts)))
            for idx in range(12):
                x = 104 + 44 * idx
                draw.rectangle((x, 1112, x + 32, 1126),
                               fill=(accent if idx < done else (42, 36, 66)) + (255,),
                               outline=(255, 232, 160, 180) if idx < done else None)


def game_scenes(px, beats, captions, duration, title, variant, palette, emphasis, timeline, persona=None, *, tone=None, pace=None, outro_line='', progress_ctrl=None):
    """Build official-grade pixel scenes supporting both 16:9 native and 9:16 portrait."""
    landscape = px.W > px.H
    backgrounds = build_stage_backgrounds(px, variant, palette, tone=tone)
    accent = PALETTES[palette][3]
    host, other = variant_characters(px, variant, accent)
    idle = host['idle']
    head_img = idle.crop((0, 0, idle.width, min(16, idle.height))).resize((64, 52), Image.Resampling.NEAREST)
    if tone == 'warm':
        panel_fill, panel_border = (56, 26, 18), (255, 174, 86)
    elif tone == 'cool':
        panel_fill, panel_border = (10, 30, 44), (96, 224, 248)
    else:
        panel_fill = (12, 36, 44) if variant == 'console' else (56, 28, 18) if variant == 'quest' else (22, 15, 34)
        panel_border = (96, 240, 210) if variant == 'console' else (244, 174, 84) if variant == 'quest' else accent
    emphasis_terms = split_emphasis_terms(emphasis)
    persona_name = display_text((persona or {}).get('name') or '')[:10]
    persona_role = display_text((persona or {}).get('role') or '')[:18]
    effective_outro = display_text(outro_line or _build_outro_line(persona))
    progress = 20

    enriched_beats = []
    prev_layout = ''
    for idx, raw_beat in enumerate(beats):
        if 'layout' in raw_beat and 'headline' in raw_beat:
            enriched_beats.append(raw_beat)
            prev_layout = raw_beat['layout']
        else:
            item = _enrich_beat(raw_beat, idx, len(beats), title, prev_layout)
            enriched_beats.append(item)
            prev_layout = item['layout']

    def build_scene(index, beat):
        start, end = float(beat['start']), min(float(beat['end']), duration)
        kind = beat.get('kind', 'scene')
        layout = beat.get('layout', 'chalk')
        scene_bg = beat.get('scene_bg', 'city')
        background = backgrounds.get(scene_bg) or backgrounds['city']
        focus = display_text(beat.get('headline') or beat.get('label') or title)
        subline = display_text(beat.get('subline') or '')
        stamp_text = display_text(beat.get('stamp') or '')
        spoken_text = display_text(beat.get('text') or '')
        matched_emph = next((kw for kw in emphasis_terms if kw in spoken_text), '')
        term = matched_emph or (beat.get('cue') or '')
        spoken_at = cue_time({**beat, 'cue': term}, captions, timeline)
        trigger = min(end - min(.10, (end - start) / 3), spoken_at)
        reveal_ratio = .07 if pace == 'fast' else (.18 if pace == 'slow' else .12)
        reveal_t = start + min(reveal_ratio, (end - start) * reveal_ratio)
        sound = LAYOUT_SOUNDS.get(layout) or SCENE_SOUNDS.get(kind, 'item')
        motif = PROP_NAMES.get(beat.get('motif', 'light'), 'star')
        sprite = cover_sprite(px, motif)
        prop_lo = sprite.resize((36, 36), Image.Resampling.NEAREST)
        icon_hi = sprite.resize((72, 72), Image.Resampling.NEAREST)

        # Official pixkit.SideScroll for journey beats only when Jaycen v5 full version is unavailable
        sidescroll = None
        if layout == 'journey' and not (landscape and jaycen_ready()):
            orig_dims = (px.LW, px.LH)
            px.LW, px.LH = 480, 270
            try:
                lm_list = beat.get('landmarks') or ['起点', focus[:8], '达成']
                span = max(0.8, end - start)
                lm_tuples = [
                    (start + span * (i + 0.5) / max(1, len(lm_list)),
                     LANDMARK_KINDS[(index + i) % len(LANDMARK_KINDS)],
                     display_text(text)[:8])
                    for i, text in enumerate(lm_list[:4])
                ]
                scroll_v = 108 if pace == 'fast' else (62 if pace == 'slow' else 82)
                sidescroll = px.SideScroll(start, lm_tuples, host, v=scroll_v, hero_x=130, ground=222)
            finally:
                px.LW, px.LH = orig_dims

        last_jc = [None]

        def low(t):
            nonlocal progress
            if progress_ctrl is None or progress_ctrl.get('enabled', True):
                next_progress = int((20 + 68 * t / max(0.1, duration)) // 5) * 5
                if next_progress > progress:
                    progress = next_progress
                    print(f'PROGRESS {progress}', flush=True)

            # Journey uses real official SideScroll scrolling world when Jaycen v5 is unavailable
            if sidescroll is not None:
                orig_dims = (px.LW, px.LH)
                px.LW, px.LH = 480, 270
                try:
                    raw_frame = sidescroll.lo(t, walking=True)
                    JAYCEN_FRAME_STATS['sidescroll'] += 1
                    if beat.get('level_up') and t >= trigger:
                        px.level_up_beam(raw_frame, 130, t, trigger, ground=222)
                finally:
                    px.LW, px.LH = orig_dims
                return _tint_and_fit_bg(px, raw_frame, variant, palette)

            # True Jaycen v5 2-pass path for 16:9 (STRICT NO-DOWNGRADE: never silently fall back to legacy PPT cards!)
            if landscape:
                if not jaycen_ready():
                    raise RuntimeError('Jaycen v5 像素渲染底座未就绪，已禁止降级为旧版 PPT 渲染')
                bundle = render_jaycen_frame(
                    variant, layout, scene_bg, t, start, end, trigger, beat, accent,
                    part=index, parts=len(enriched_beats),
                    title=title, persona=persona, outro_line=effective_outro,
                )
                if bundle is None:
                    JAYCEN_FRAME_STATS['fallback'] += 1
                    raise RuntimeError(f'Jaycen v5 渲染异常（{variant}/{layout} @ {t:.2f}s），已禁止降级为旧版渲染')
                JAYCEN_FRAME_STATS['jaycen'] += 1
                last_jc[0] = (t, bundle)
                return bundle['lo']
            last_jc[0] = None

            image = background.copy()
            draw_lo = ImageDraw.Draw(image)
            if landscape:
                if layout == 'hero':
                    px.stars(image, t)
                    px.cone(image, (118, 46), (56, 236), (180, 236), accent, a=52)
                    px.draw_char(image, host, 118, 234, t, scale=2, walking=(t < start + 0.6))
                    px.put(image, prop_lo, 412, 188 - round(math.sin(t * 4) * 5))
                elif layout == 'dialogue':
                    px.draw_char(image, other, 112, 232, t, scale=2, walking=False, flip=False)
                    px.draw_char(image, host, 368, 232, t, scale=2, walking=False, flip=True)
                elif layout == 'warning':
                    px.draw_bridge(image, px.clamp((t - start) / 0.7))
                    px.cone(image, (240, 20), (150, 224), (330, 224), (240, 82, 72), a=60)
                    px.draw_char(image, host, 88, 214, t, scale=2, walking=False)
                elif layout == 'number':
                    px.pedestal(image, 102, lit=px.clamp((t - trigger) / 0.4))
                    bar_h = int(28 + 38 * px.ease_out(px.clamp((t - trigger) / 0.5)))
                    px.gold_bar(image, 102, bar_h, w=32)
                    px.draw_char(image, host, 404, 234, t, scale=2)
                    px.sparks(image, t, trigger, 240, 120)
                elif layout == 'summary':
                    px.cone(image, (240, 16), (120, 240), (360, 240), accent, a=62)
                    px.draw_char(image, host, 90, 234, t, scale=2, walking=(t >= trigger))
                    px.draw_char(image, other, 390, 234, t, scale=2, flip=True)
                    px.sparks(image, t, trigger, 240, 100)
                elif layout in ('chalk', 'formula'):
                    px.draw_char(image, host, 72, 236, t, scale=2)
                else:
                    px.draw_char(image, host, 72, 234, t, scale=2)
                    if variant == 'quest':
                        px.draw_landmark(draw_lo, 'house', 420, t, g=232)
                    elif variant == 'arcade':
                        px.draw_coin(draw_lo, 424, 182 - round(math.sin(t * 5) * 4), t * 6)
            else:
                floor_y = 266
                if layout == 'dialogue':
                    px.draw_char(image, other, 52, floor_y, t, scale=2)
                    px.draw_char(image, host, 128, floor_y, t, scale=2, flip=True)
                elif layout == 'warning':
                    px.cone(image, (90, 44), (32, floor_y), (148, floor_y), (238, 82, 74), a=60)
                    px.draw_char(image, host, 90, floor_y, t, scale=2)
                elif layout == 'number':
                    px.pedestal(image, 126, lit=px.clamp((t - trigger) / 0.4))
                    px.gold_bar(image, 126, int(24 + 28 * px.ease_out(px.clamp((t - trigger) / 0.5))), w=24)
                    px.draw_char(image, host, 56, floor_y, t, scale=2)
                    px.sparks(image, t, trigger, 90, 110)
                elif layout == 'summary':
                    px.cone(image, (90, 36), (26, floor_y), (154, floor_y), accent, a=62)
                    px.draw_char(image, host, 90, floor_y, t, scale=2, walking=(t >= trigger))
                    px.sparks(image, t, trigger, 90, 96)
                else:
                    px.draw_char(image, host, 54, floor_y, t, scale=2)
                    px.put(image, prop_lo, 134, floor_y - 34 - round(math.sin(t * 4) * 4))
            return image

        def high(canvas, t):
            cx = px.W // 2
            if t >= trigger:
                px.sfx_at(trigger, sound)

            # True Jaycen v5 16:9 high pass (STRICT NO-DOWNGRADE: ZERO legacy black PPT boxes & ZERO STAGE/SCORE badges!)
            if landscape:
                if not jaycen_ready():
                    raise RuntimeError('Jaycen v5 像素渲染底座未就绪，已禁止降级为旧版 PPT 渲染')
                cached = last_jc[0]
                bundle = cached[1] if (cached is not None and abs(cached[0] - t) < 1e-4) else None
                if bundle is None:
                    bundle = render_jaycen_frame(
                        variant, layout, scene_bg, t, start, end, trigger, beat, accent,
                        part=index, parts=len(enriched_beats),
                        title=title, persona=persona, outro_line=effective_outro,
                    )
                if bundle is None:
                    raise RuntimeError(f'Jaycen v5 叠加渲染异常（{variant}/{layout} @ {t:.2f}s），已禁止降级')
                apply_jaycen_hi(canvas, bundle, t)
                draw_variant_chrome(
                    px, canvas, variant, accent, index, len(enriched_beats),
                    t, start, trigger, focus, head_img, persona=persona, jaycen_v5=True,
                )
                return

            if landscape:
                if layout == 'hero':
                    title_block(px, canvas, title, cx + 80, 268, 1240, 68, color=px.GOLD, stroke=7, max_rows=2)
                    box = px.panel(1060, 186, panel_border, panel_fill)
                    alpha, scale = px.pop_k(t, start + 0.12)
                    px.put(canvas, box, cx + 80, 482, alpha, scale)
                    px.put(canvas, icon_hi, cx - 380, 482, alpha, scale)
                    title_block(px, canvas, focus, cx + 110, 456, 860, 44, max_rows=2)
                    if subline:
                        px.put(canvas, px.txt(subline[:26], 28, (206, 218, 236), stroke=1), cx + 110, 526, alpha)
                    _draw_stamp_badge(px, canvas, stamp_text, cx + 480, 386, accent, t, trigger)

                elif layout == 'compare':
                    cmp = beat.get('compare') or {}
                    title_block(px, canvas, focus, cx, 198, 1360, 48, color=px.GOLD, stroke=5, max_rows=1)
                    a1, s1 = px.pop_k(t, start + 0.12)
                    a2, s2 = px.pop_k(t, trigger)
                    _draw_structured_card(
                        px, canvas, cx - 356, 466, 580, 340,
                        cmp.get('left_title', '常规做法'), cmp.get('left_body', ''),
                        border=(236, 98, 86), fill=(46, 18, 24), title_color=(255, 224, 216), alpha=a1, scale=s1,
                    )
                    _draw_structured_card(
                        px, canvas, cx + 356, 466, 580, 340,
                        cmp.get('right_title', '关键做法'), cmp.get('right_body', ''),
                        border=(88, 224, 152), fill=(14, 42, 34), title_color=(220, 255, 236), alpha=a2, scale=s2,
                    )
                    px.put(canvas, px.txt('VS', 62, px.GOLD, stroke=7), cx, 466, a2, s2)
                    if cmp.get('verdict') and t >= trigger + 0.25:
                        _draw_stamp_badge(px, canvas, cmp['verdict'][:10], cx, 706, accent, t, trigger + 0.25)

                elif layout == 'bars':
                    title_block(px, canvas, focus, cx + 60, 196, 1280, 48, color=px.GOLD, stroke=5, max_rows=1)
                    _draw_pixel_bars(px, canvas, beat.get('bars') or [], t, reveal_t,
                                     (320, 260, 1740, 720), panel_fill, panel_border, accent)
                    _draw_stamp_badge(px, canvas, stamp_text, 1620, 244, accent, t, trigger)

                elif layout == 'number':
                    metric = beat.get('metric') or {}
                    val = metric.get('value', 0)
                    disp = display_text(metric.get('display') or str(val))
                    cap = display_text(metric.get('caption') or focus)
                    title_block(px, canvas, focus, cx, 210, 1340, 44, color=(234, 240, 250), stroke=4, max_rows=1)
                    px.ring(canvas, t, trigger, cx, 440, 170, color=px.GOLD, width=6)
                    if isinstance(val, (int, float)) and 0 < val <= 10_000_000 and float(val).is_integer():
                        num_str = px.counter(t, trigger, 0.58, int(val), done=disp)
                    else:
                        num_str = disp
                    px.label(canvas, t, trigger, cx, 438, num_str, 132, px.GOLD, stroke=10)
                    if subline or cap:
                        box = px.panel(940, 96, panel_border, panel_fill)
                        a, s = px.pop_k(t, trigger + 0.2)
                        px.put(canvas, box, cx, 628, a, s)
                        title_block(px, canvas, cap or subline, cx, 628, 880, 34, max_rows=1)

                elif layout == 'formula':
                    title_block(px, canvas, focus, cx + 60, 206, 1320, 48, color=px.CHALK, stroke=4, max_rows=1)
                    parts = (beat.get('formula') or {}).get('parts') or []
                    _draw_formula_tiles(px, canvas, parts, t, reveal_t, cx + 60, 456, 1380, panel_fill, accent)
                    if subline:
                        px.label(canvas, t, reveal_t + 0.55, cx + 60, 646, subline[:26], 30, px.CHALK, stroke=3)

                elif layout == 'receipt':
                    _draw_receipt_card(px, canvas, beat.get('receipt') or {}, t, reveal_t,
                                       cx + 80, 466, 980, 490, panel_fill, panel_border, accent)
                    _draw_stamp_badge(px, canvas, stamp_text, cx + 520, 232, accent, t, trigger)

                elif layout == 'steps':
                    title_block(px, canvas, focus, cx + 60, 198, 1300, 44, color=px.GOLD, stroke=3, max_rows=1)
                    steps = (beat.get('steps') or [])[:4]
                    board_w, board_h = 1240, 486
                    board_cx, board_cy = cx + 60, 486
                    board = px.panel(board_w, board_h, panel_border, panel_fill)
                    px.put(canvas, board, board_cx, board_cy)
                    bx0 = board_cx - board_w // 2
                    by0 = board_cy - board_h // 2
                    n_steps = max(1, len(steps))
                    step_h = max(92, (board_h - 40) // n_steps)
                    step_span = max(0.6, end - start)
                    step_usable = max(0.35, step_span - 0.65)
                    step_times = []
                    for idx_s, st in enumerate(steps):
                        raw_at = st.get('at')
                        if isinstance(raw_at, (int, float)) and math.isfinite(raw_at):
                            st_at = max(start, min(end - 0.15, float(raw_at)))
                        else:
                            st_at = min(end - 0.15, reveal_t + step_usable * idx_s / n_steps)
                        step_times.append(st_at)
                    active_idx = max((i for i, at in enumerate(step_times) if t >= at), default=0)
                    draw_hi = ImageDraw.Draw(canvas)
                    for idx_s, (st, at) in enumerate(zip(steps, step_times)):
                        if t < at:
                            continue
                        a, _ = px.pop_k(t, at)
                        is_active = (idx_s == active_idx)
                        sy = by0 + 24 + idx_s * step_h + step_h // 2
                        row_fill = px.mix(panel_fill, px.GOLD if is_active else panel_border, 0.22 if is_active else 0.12)
                        row_outline = px.GOLD if is_active else panel_border
                        draw_hi.rectangle(
                            (bx0 + 24, sy - step_h // 2 + 6, bx0 + board_w - 24, sy + step_h // 2 - 6),
                            fill=row_fill + (int(228 * a),),
                            outline=row_outline + (int((225 if is_active else 115) * a),),
                            width=3 if is_active else 2,
                        )
                        s_num = int(st.get('num') or (idx_s + 1))
                        st_title = display_text(st.get('title') or f'第{s_num}步')[:6]
                        pill_label = f'{s_num:02d} {st_title}'
                        pill_x = bx0 + 42
                        pill_w = _draw_pill_badge(
                            px, canvas, pill_x, sy, pill_label,
                            px.GOLD if is_active else px.mix(accent, panel_fill, 0.30),
                            (22, 18, 28) if is_active else (240, 248, 255), font_size=24, anchor='l',
                        )
                        detail_x = pill_x + pill_w + 24
                        detail_max_w = max(260, (bx0 + board_w - 40) - detail_x)
                        _draw_left_wrapped(
                            px, canvas, display_text(st.get('detail') or st.get('title') or ''),
                            detail_x, sy, detail_max_w, 30,
                            color=(255, 252, 240) if is_active else (232, 240, 250), stroke=1, max_rows=2, alpha=a,
                        )

                elif layout == 'warning':
                    box = px.panel(1180, 340, (242, 86, 76), (52, 16, 22))
                    a, s = px.pop_k(t, start + 0.08)
                    px.put(canvas, box, cx, 434, a, s)
                    _draw_stamp_badge(px, canvas, stamp_text or '避坑提醒', cx, 272, (246, 102, 92), t, trigger)
                    title_block(px, canvas, focus, cx, 396, 1060, 52, color=(255, 224, 150), stroke=6, max_rows=2)
                    callout = display_text(beat.get('callout') or subline)
                    if callout:
                        title_block(px, canvas, callout, cx, 524, 1060, 32, color=(255, 244, 240), stroke=3, max_rows=2)
                    px.ring(canvas, t, trigger, cx, 434, 220, color=(246, 98, 86), width=5)

                elif layout == 'chalk':
                    title_block(px, canvas, focus, cx + 60, 206, 1320, 50, color=px.CHALK, stroke=4, max_rows=1)
                    flow = beat.get('flow') or [focus, subline]
                    n_f = len(flow[:3])
                    slot_w = 390
                    start_x = cx + 60 - ((n_f - 1) * (slot_w + 64)) // 2
                    for idx_f, item in enumerate(flow[:3]):
                        at = reveal_t + idx_f * 0.22
                        if t < at:
                            continue
                        fx = start_x + idx_f * (slot_w + 64)
                        a, s = px.pop_k(t, at)
                        card = px.panel(slot_w, 220, px.GOLD if idx_f == n_f - 1 else px.CHALK, (24, 46, 38))
                        px.put(canvas, card, fx, 466, a, s)
                        px.put(canvas, px.txt(f'0{idx_f + 1}', 28, px.GOLD, stroke=1), fx, 390, a)
                        title_block(px, canvas, display_text(item), fx, 484, slot_w - 48, 30, color=px.CHALK, stroke=1, max_rows=3)
                        if idx_f < n_f - 1:
                            px.arrow(canvas, t, at + 0.08, fx + slot_w // 2 + 8, 466, fx + slot_w // 2 + 56, 466, px.GOLD, width=6)

                elif layout == 'journey':
                    title_block(px, canvas, focus, cx, 198, 1340, 48, color=px.GOLD, stroke=5, max_rows=1)
                    if sidescroll is not None:
                        sidescroll.labels(canvas, t)
                    if beat.get('level_up') and t >= trigger:
                        px.label(canvas, t, trigger, cx, 356, 'LEVEL UP!', 66, px.GOLD, stroke=7)

                elif layout == 'dialogue':
                    title_block(px, canvas, focus, cx, 190, 1320, 44, color=px.GOLD, stroke=4, max_rows=1)
                    dlg = beat.get('dialogue') or []
                    if len(dlg) >= 1:
                        px.bubble(canvas, t, start + 0.1, 610, 420, display_text(dlg[0].get('text', ''))[:16], size=34)
                    if len(dlg) >= 2:
                        host_reply = display_text(dlg[1].get('text', ''))[:16]
                        if persona_name:
                            host_reply = f'{persona_name}：{host_reply[:13]}'
                        px.card(canvas, t, trigger, 1300, 520, host_reply, size=32,
                                border=px.GOLD, fill=(255, 228, 134), color=(28, 20, 16), sfx='pop')

                else:  # summary
                    if effective_outro:
                        a, s = px.pop_k(t, start + 0.08)
                        card_w, card_h = 1120, 340
                        cx0, cy0 = cx - card_w // 2, 468 - card_h // 2
                        cx1, cy1 = cx0 + card_w, cy0 + card_h
                        olay = Image.new('RGBA', canvas.size, (0, 0, 0, 0))
                        od = ImageDraw.Draw(olay)
                        od.rounded_rectangle((cx0 - 8, cy0 - 8, cx1 + 8, cy1 + 8), radius=26, fill=(255, 210, 82, int(48 * a)))
                        od.rounded_rectangle((cx0, cy0, cx1, cy1), radius=20, fill=(18, 22, 34, int(242 * a)),
                                             outline=(248, 200, 76, int(255 * a)), width=4)
                        od.rounded_rectangle((cx0 + 6, cy0 + 6, cx1 - 6, cy1 - 6), radius=16,
                                             outline=(255, 240, 186, int(170 * a)), width=1)
                        canvas.alpha_composite(olay)
                        heading_txt = f'我是{persona_name}' if persona_name else f'我是{persona_role}'
                        if persona_name and persona_role:
                            px.put(canvas, px.txt(heading_txt, 56, (255, 226, 132), stroke=2), cx, cy0 + 124, a, s)
                            px.put(canvas, px.txt(persona_role, 36, (244, 248, 255), stroke=1), cx, cy0 + 226, a)
                        else:
                            px.put(canvas, px.txt(heading_txt, 56, (255, 226, 132), stroke=2), cx, cy0 + card_h // 2, a, s)
                    else:
                        trophy = px.ICONS.get('trophy') or icon_hi
                        px.card(canvas, t, start + 0.1, cx, 324, f'成就解锁 · {focus[:12]}', size=40, w=960, h=180,
                                border=px.GOLD, fill=panel_fill, color=px.GOLD, img=trophy, sfx='achieve')
                        takeaways = beat.get('takeaways') or [subline or focus]
                        for idx_t, tk in enumerate(takeaways[:3]):
                            px.label(canvas, t, trigger + idx_t * 0.22, cx, 504 + idx_t * 74,
                                     f'★ {display_text(tk)[:22]}', 32, px.CHALK, stroke=2)

            else:
                if layout == 'hero':
                    title_block(px, canvas, title, cx, 244, px.W - 100, 48, color=px.GOLD, stroke=6, max_rows=2)
                    box = px.panel(px.W - 92, 168, panel_border, panel_fill)
                    a, s = px.pop_k(t, start + 0.1)
                    px.put(canvas, box, cx, 424, a, s)
                    px.put(canvas, icon_hi, 108, 424, a, s)
                    title_block(px, canvas, focus, cx + 36, 404, px.W - 220, 34, max_rows=2)
                    if subline:
                        px.put(canvas, px.txt(subline[:18], 22, (206, 218, 236), stroke=1), cx + 36, 468, a)
                    _draw_stamp_badge(px, canvas, stamp_text, cx, 558, accent, t, trigger)

                elif layout == 'compare':
                    cmp = beat.get('compare') or {}
                    title_block(px, canvas, focus, cx, 186, px.W - 96, 36, color=px.GOLD, stroke=4, max_rows=1)
                    a1, s1 = px.pop_k(t, start + 0.1)
                    a2, s2 = px.pop_k(t, trigger)
                    _draw_structured_card(
                        px, canvas, cx, 356, px.W - 108, 214,
                        cmp.get('left_title', '对比项 A'), cmp.get('left_body', ''),
                        border=(236, 98, 86), fill=(46, 18, 24), title_color=(255, 224, 216), alpha=a1, scale=s1,
                    )
                    px.put(canvas, px.txt('VS', 42, px.GOLD, stroke=5), cx, 496, a2, s2)
                    _draw_structured_card(
                        px, canvas, cx, 636, px.W - 108, 214,
                        cmp.get('right_title', '关键做法'), cmp.get('right_body', ''),
                        border=(88, 224, 152), fill=(14, 42, 34), title_color=(220, 255, 236), alpha=a2, scale=s2,
                    )

                elif layout == 'bars':
                    title_block(px, canvas, focus, cx, 192, px.W - 96, 36, color=px.GOLD, stroke=4, max_rows=2)
                    _draw_pixel_bars(px, canvas, beat.get('bars') or [], t, reveal_t,
                                     (44, 254, px.W - 44, 676), panel_fill, panel_border, accent)

                elif layout == 'number':
                    metric = beat.get('metric') or {}
                    val = metric.get('value', 0)
                    disp = display_text(metric.get('display') or str(val))
                    title_block(px, canvas, focus, cx, 206, px.W - 96, 36, color=(234, 242, 252), stroke=4, max_rows=2)
                    px.ring(canvas, t, trigger, cx, 420, 128, color=px.GOLD, width=5)
                    num_str = (
                        px.counter(t, trigger, 0.55, int(val), done=disp)
                        if isinstance(val, (int, float)) and 0 < val <= 10_000_000 and float(val).is_integer()
                        else disp
                    )
                    px.label(canvas, t, trigger, cx, 418, num_str, 88, px.GOLD, stroke=7)
                    if subline:
                        box = px.panel(px.W - 110, 96, panel_border, panel_fill)
                        a, s = px.pop_k(t, trigger + 0.18)
                        px.put(canvas, box, cx, 594, a, s)
                        title_block(px, canvas, subline, cx, 594, px.W - 150, 26, max_rows=2)

                elif layout == 'formula':
                    title_block(px, canvas, focus, cx, 196, px.W - 96, 36, color=px.CHALK, stroke=4, max_rows=2)
                    parts = (beat.get('formula') or {}).get('parts') or []
                    _draw_formula_tiles(px, canvas, parts, t, reveal_t, cx, 416, px.W - 60, panel_fill, accent)
                    if subline:
                        px.label(canvas, t, reveal_t + 0.45, cx, 596, subline[:18], 26, px.CHALK, stroke=3)

                elif layout == 'receipt':
                    _draw_receipt_card(px, canvas, beat.get('receipt') or {}, t, reveal_t,
                                       cx, 444, px.W - 84, 464, panel_fill, panel_border, accent)

                elif layout == 'steps':
                    title_block(px, canvas, focus, cx, 192, px.W - 96, 36, color=px.GOLD, stroke=2, max_rows=2)
                    steps = (beat.get('steps') or [])[:4]
                    board_w, board_h = px.W - 80, 456
                    board_cy = 482
                    board = px.panel(board_w, board_h, panel_border, panel_fill)
                    px.put(canvas, board, cx, board_cy)
                    bx0 = cx - board_w // 2
                    by0 = board_cy - board_h // 2
                    n_steps = max(1, len(steps))
                    step_h = max(92, (board_h - 32) // n_steps)
                    step_span = max(0.6, end - start)
                    step_usable = max(0.35, step_span - 0.65)
                    step_times = []
                    for idx_s, st in enumerate(steps):
                        raw_at = st.get('at')
                        if isinstance(raw_at, (int, float)) and math.isfinite(raw_at):
                            st_at = max(start, min(end - 0.15, float(raw_at)))
                        else:
                            st_at = min(end - 0.15, reveal_t + step_usable * idx_s / n_steps)
                        step_times.append(st_at)
                    active_idx = max((i for i, at in enumerate(step_times) if t >= at), default=0)
                    draw_hi = ImageDraw.Draw(canvas)
                    for idx_s, (st, at) in enumerate(zip(steps, step_times)):
                        if t < at:
                            continue
                        a, _ = px.pop_k(t, at)
                        is_active = (idx_s == active_idx)
                        sy = by0 + 18 + idx_s * step_h + step_h // 2
                        row_fill = px.mix(panel_fill, px.GOLD if is_active else panel_border, 0.22 if is_active else 0.12)
                        row_outline = px.GOLD if is_active else panel_border
                        draw_hi.rectangle(
                            (bx0 + 18, sy - step_h // 2 + 5, bx0 + board_w - 18, sy + step_h // 2 - 5),
                            fill=row_fill + (int(228 * a),),
                            outline=row_outline + (int((225 if is_active else 115) * a),),
                            width=3 if is_active else 2,
                        )
                        s_num = int(st.get('num') or (idx_s + 1))
                        pill_x = bx0 + 28
                        pill_w = _draw_pill_badge(
                            px, canvas, pill_x, sy, f'{s_num:02d}',
                            px.GOLD if is_active else px.mix(accent, panel_fill, 0.30),
                            (22, 18, 28) if is_active else (240, 248, 255), font_size=21, anchor='l',
                        )
                        detail_x = pill_x + pill_w + 16
                        detail_max_w = max(200, (bx0 + board_w - 28) - detail_x)
                        _draw_left_wrapped(
                            px, canvas, display_text(st.get('detail') or st.get('title') or ''),
                            detail_x, sy, detail_max_w, 24,
                            color=(255, 252, 240) if is_active else (232, 240, 250), stroke=1, max_rows=2, alpha=a,
                        )

                elif layout == 'warning':
                    box = px.panel(px.W - 88, 326, (242, 86, 76), (52, 16, 22))
                    a, s = px.pop_k(t, start + 0.08)
                    px.put(canvas, box, cx, 434, a, s)
                    _draw_stamp_badge(px, canvas, stamp_text or '避坑提醒', cx, 266, (246, 102, 92), t, trigger)
                    title_block(px, canvas, focus, cx, 396, px.W - 140, 38, color=(255, 224, 150), stroke=5, max_rows=2)
                    callout = display_text(beat.get('callout') or subline)
                    if callout:
                        title_block(px, canvas, callout, cx, 520, px.W - 140, 26, color=(255, 244, 240), stroke=3, max_rows=2)

                elif layout == 'chalk':
                    title_block(px, canvas, focus, cx, 190, px.W - 96, 36, color=px.CHALK, stroke=4, max_rows=2)
                    flow = beat.get('flow') or [focus, subline]
                    for idx_f, item in enumerate(flow[:3]):
                        at = reveal_t + idx_f * 0.22
                        if t < at:
                            continue
                        fy = 310 + idx_f * 154
                        a, s = px.pop_k(t, at)
                        box = px.panel(px.W - 110, 108, px.GOLD if idx_f == len(flow[:3]) - 1 else px.CHALK, (24, 46, 38))
                        px.put(canvas, box, cx, fy, a, s)
                        title_block(px, canvas, f'0{idx_f + 1} · {display_text(item)}', cx, fy, px.W - 160, 25,
                                    color=px.CHALK, stroke=1, max_rows=2)
                        if idx_f < len(flow[:3]) - 1:
                            px.arrow(canvas, t, at + 0.08, cx, fy + 58, cx, fy + 94, px.GOLD, width=5)

                elif layout == 'journey':
                    title_block(px, canvas, focus, cx, 198, px.W - 96, 36, color=px.GOLD, stroke=4, max_rows=2)
                    landmarks = beat.get('landmarks') or ['起点', focus[:8], '达成']
                    draw = ImageDraw.Draw(canvas)
                    y_bar = 342
                    draw.line(((100, y_bar), (px.W - 100, y_bar)), fill=px.GOLD + (220,), width=5)
                    for idx_l, lm in enumerate(landmarks[:3]):
                        lx = 120 + int(idx_l * (px.W - 240) / max(1, len(landmarks[:3]) - 1))
                        reached = t >= start + (end - start) * (idx_l / max(1, len(landmarks[:3])))
                        col = px.GOLD if reached else (142, 154, 176)
                        draw.ellipse((lx - 14, y_bar - 14, lx + 14, y_bar + 14), fill=col + (255,))
                        px.put(canvas, px.txt(display_text(lm)[:8], 22, col, stroke=3), lx, y_bar + 42)
                    if beat.get('level_up') and t >= trigger:
                        px.label(canvas, t, trigger, cx, 476, 'LEVEL UP!', 52, px.GOLD, stroke=6)

                elif layout == 'dialogue':
                    title_block(px, canvas, focus, cx, 186, px.W - 96, 34, color=px.GOLD, stroke=4, max_rows=1)
                    dlg = beat.get('dialogue') or []
                    if len(dlg) >= 1:
                        px.bubble(canvas, t, start + 0.1, cx - 26, 354, display_text(dlg[0].get('text', ''))[:14], size=28)
                    if len(dlg) >= 2:
                        host_reply = display_text(dlg[1].get('text', ''))[:14]
                        if persona_name:
                            host_reply = f'{persona_name}：{host_reply[:11]}'
                        px.card(canvas, t, trigger, cx + 26, 540, host_reply, size=26,
                                border=px.GOLD, fill=(255, 228, 134), color=(28, 20, 16), sfx='pop')

                else:  # summary
                    if effective_outro:
                        a, s = px.pop_k(t, start + 0.08)
                        card_w, card_h = px.W - 80, 310
                        cx0, cy0 = cx - card_w // 2, 466 - card_h // 2
                        cx1, cy1 = cx0 + card_w, cy0 + card_h
                        olay = Image.new('RGBA', canvas.size, (0, 0, 0, 0))
                        od = ImageDraw.Draw(olay)
                        od.rounded_rectangle((cx0 - 6, cy0 - 6, cx1 + 6, cy1 + 6), radius=22, fill=(255, 210, 82, int(48 * a)))
                        od.rounded_rectangle((cx0, cy0, cx1, cy1), radius=18, fill=(18, 22, 34, int(242 * a)),
                                             outline=(248, 200, 76, int(255 * a)), width=4)
                        od.rounded_rectangle((cx0 + 5, cy0 + 5, cx1 - 5, cy1 - 5), radius=14,
                                             outline=(255, 240, 186, int(170 * a)), width=1)
                        canvas.alpha_composite(olay)
                        heading_txt = f'我是{persona_name}' if persona_name else f'我是{persona_role}'
                        if persona_name and persona_role:
                            px.put(canvas, px.txt(heading_txt, 42, (255, 226, 132), stroke=2), cx, cy0 + 106, a, s)
                            title_block(px, canvas, persona_role, cx, cy0 + 206, card_w - 72, 28,
                                        color=(244, 248, 255), stroke=1, max_rows=2)
                        else:
                            px.put(canvas, px.txt(heading_txt, 42, (255, 226, 132), stroke=2), cx, cy0 + card_h // 2, a, s)
                    else:
                        trophy = px.ICONS.get('trophy') or icon_hi
                        px.card(canvas, t, start + 0.1, cx, 326, f'成就解锁 · {focus[:10]}', size=30, w=px.W - 92, h=154,
                                border=px.GOLD, fill=panel_fill, color=px.GOLD, img=trophy, sfx='achieve')
                        takeaways = beat.get('takeaways') or [subline or focus]
                        for idx_t, tk in enumerate(takeaways[:3]):
                            px.label(canvas, t, trigger + idx_t * 0.2, cx, 502 + idx_t * 70,
                                     f'★ {display_text(tk)[:16]}', 26, px.CHALK, stroke=2)

            draw_variant_chrome(px, canvas, variant, accent, index, len(enriched_beats), t, start, trigger, focus, head_img, persona=persona)

        return start, end, low, high

    return [build_scene(index, beat) for index, beat in enumerate(enriched_beats)]


def _trim_chapter_label(text: str, max_len: int) -> str:
    clean = display_text(text)
    if len(clean) <= max_len:
        return clean
    trimmed = clean[:max_len]
    trimmed = re.sub(r'(?:的|了|和|与|在|把|被|对|先|再|就|都|还|也|而|并|或|且|是|不|如)+$', '', trimmed).strip('· ')
    return trimmed if len(trimmed) >= 2 else clean[:max_len]


def pixel_chapters(beats, story_chapters=None, *, landscape=False):
    max_len = 10 if landscape else 5
    if story_chapters:
        items = [(float(ch['start']), _trim_chapter_label(ch['title'], max_len))
                 for ch in story_chapters[:5] if ch.get('title')]
        if items:
            return items
    count = min(5, len(beats))
    return [
        (beats[index]['start'], _trim_chapter_label(beats[index].get('headline') or beats[index]['label'], max_len))
        for index in (round(position * (len(beats) - 1) / max(1, count - 1)) for position in range(count))
    ]


def subtitle_rows(text, font, width):
    rows = []
    current = ''
    for clause in re.split(r'(?<=[，。！？、；：,!?;:])', text):
        if not clause:
            continue
        if font.getlength(current + clause) <= width:
            current += clause
            continue
        if current:
            rows.append(current)
            current = ''
        for char in clause:
            if current and font.getlength(current + char) > width:
                rows.append(current)
                current = char
            else:
                current += char
    if current:
        rows.append(current)
    return rows


def timed_subtitles(px, captions, beats, emphasis, size):
    sub_width = px.W - (260 if px.W > px.H else 88)
    font = px.font(size)
    timed = []
    for start, end, text in captions:
        beat = next((item for item in beats if item['start'] < end and item['end'] > start), None)
        cues = []
        if emphasis:
            cues.extend(split_emphasis_terms(emphasis))
        if beat:
            cues.extend(beat.get('keywords') or [])
            if beat.get('cue'):
                cues.append(beat['cue'])
        rows = subtitle_rows(text, font, sub_width)
        total = sum(len(row) for row in rows) or 1
        cursor = start
        for row in rows:
            span = (end - start) * len(row) / total
            timed.append((cursor, cursor + span, highlight(row, cues)))
            cursor += span
    return timed


def render(manifest_path: Path, skill_dir: Path):
    directory = manifest_path.parent
    spec = json.loads(manifest_path.read_text(encoding='utf-8'))
    options = render_options(spec.get('prompt', ''))
    aspect_ratio = normalize_aspect_ratio('pixel', spec.get('aspect_ratio') or options.get('aspect_ratio'))
    landscape = aspect_ratio == '16:9'
    if landscape and not jaycen_ready():
        raise RuntimeError('Jaycen v5 完整渲染底座（hongguo_kit/film_kit/scene_kit/character_kit/Zpix/BGM）未就绪，严禁降级渲染')

    px = load_engine(skill_dir, aspect_ratio=aspect_ratio)
    voice = directory / 'narration.wav'
    with wave.open(str(voice), 'rb') as audio:
        duration = audio.getnframes() / audio.getframerate()
    generic_title = display_text(spec.get('generic_title') or spec['title'])
    title = display_text(options.get('cover') or spec.get('title') or generic_title or spec.get('cover') or '')
    body = spec['body']
    variant = spec.get('variant', 'arcade')
    palette = {'warm': 2, 'cool': 1}.get(options.get('tone'), {'arcade': 0, 'console': 1, 'quest': 2}.get(variant, 0))
    captions = read_caption_rows(directory / 'captions.json', duration)
    story = prepare_storyboard(directory, spec, pixel_v5=landscape)
    if landscape and not spec.get('strict_ai_director'):
        story = preflight_pixel_storyboard(
            story, captions, duration, variant=variant, title=title, body=body, prompt=spec.get('prompt', ''),
        )
        (directory / 'storyboard.json').write_text(json.dumps(story, ensure_ascii=False), encoding='utf-8')
    persona = spec.get('owner_persona') or story.get('persona')
    beats = story['beats']
    timeline = offline_timeline(px, skill_dir, voice, body, duration)
    (directory / 'pixel-render.json').write_text(json.dumps({
        'timing': 'offline_word_alignment' if timeline else 'measured_narration_segments',
        'pixel_engine': 'jaycen-v5-acting-full' if landscape else 'pixkit',
        'aspect_ratio': aspect_ratio,
        'storyboard_source': story.get('source', 'rule_storyboard'),
        'preflight': story.get('preflight'),
        'resolution': f'{px.W}x{px.H}',
        'fps': px.FPS,
    }, ensure_ascii=False), encoding='utf-8')
    if not spec.get('external_covers'):
        render_covers(px, directory, title, body, palette=palette, variant=variant, reference_title=generic_title)
    print('PROGRESS 20', flush=True)
    progress_ctrl = {'enabled': False}
    scenes = game_scenes(
        px, beats, captions, duration, title, variant, palette,
        options.get('emphasis', ''), timeline, persona=persona,
        tone=options.get('tone'), pace=options.get('pace'),
        outro_line=spec.get('outro_line', ''),
        progress_ctrl=progress_ctrl,
    )
    cuts = [beat['start'] for beat in beats[1:]]
    jc_active = landscape and jaycen_ready()
    sub_size = (60 if options.get('large_captions') else 50) if jc_active else ((46 if options.get('large_captions') else 38) if landscape else (40 if options.get('large_captions') else 34))
    sub_y = (px.H - 70) if landscape else 1188
    sub_max_w = px.W - (220 if landscape else 72)
    output = directory / 'video.mp4'
    timed_subs = timed_subtitles(px, captions, beats, options.get('emphasis', ''), sub_size)
    chaps = pixel_chapters(beats, story.get('chapters'), landscape=landscape)
    official_pf = None
    if jc_active:
        official_pf = run_official_jaycen_preflight(
            beats,
            cuts,
            chaps,
            timed_subs,
            duration,
            variant=variant,
            scenes=scenes,
        )
        if official_pf.get('errors'):
            raise RuntimeError('Jaycen v5 官方预检未通过：' + '；'.join(official_pf['errors'][:4]))
    progress_ctrl['enabled'] = True
    video = px.Video(
        scenes,
        duration,
        timed_subs,
        str(voice),
        str(output),
        chapters=chaps,
        cuts=cuts,
        bgm=options.get('music', True),
        bgm_vol=.40,
        use_vignette=False,
        jaycen_v5_chrome=jc_active,
        hard_cut=(jc_active and variant == 'arcade'),
        sfx_beats=beats if jc_active else None,
        sfx_variant=variant,
        chapter_accent=PALETTES[palette][3],
    )
    video.sub_y, video.sub_size, video.sub_max_w = sub_y, sub_size, sub_max_w
    for _k in JAYCEN_FRAME_STATS:
        JAYCEN_FRAME_STATS[_k] = 0
    video.render()
    _write_jaycen_coverage(directory)
    if jc_active:
        qa_report = run_jaycen_qa_check(
            output,
            duration,
            ffmpeg_bin=px.find_ffmpeg(),
            jaycen_stats=JAYCEN_FRAME_STATS,
            storyboard=story,
            timed_subs=timed_subs,
            chapters=chaps,
            persona=persona,
            voice_path=voice,
        )
        meta_path = directory / 'pixel-render.json'
        if meta_path.is_file():
            try:
                meta = json.loads(meta_path.read_text(encoding='utf-8'))
            except Exception:
                meta = {}
            meta['qa'] = qa_report
            meta['preflight'] = story.get('preflight')
            meta['official_preflight'] = official_pf
            meta['pixel_engine'] = 'jaycen-v5-acting-full'
            meta_path.write_text(json.dumps(meta, ensure_ascii=False), encoding='utf-8')
        if qa_report.get('fatal_errors'):
            raise RuntimeError('Jaycen v5 官方成片 QA 未通过：' + '；'.join(qa_report['fatal_errors'][:4]))
    print('PROGRESS 95', flush=True)
    verify_render(directory, 'pixel', duration, covers=not spec.get('external_covers'), aspect_ratio=aspect_ratio)
    print('PROGRESS 100', flush=True)


def main():
    parser = argparse.ArgumentParser(description='Render official-grade pixel video and covers.')
    parser.add_argument('--manifest', required=True, type=Path)
    parser.add_argument('--skill-dir', required=True, type=Path)
    args = parser.parse_args()
    render(args.manifest, args.skill_dir)


if __name__ == '__main__':
    main()
