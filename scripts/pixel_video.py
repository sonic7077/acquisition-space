"""Render a narrated portrait short with the installed pixel-explainer-video skill."""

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
    from .video_schemes import render_options
    from .video_story import prepare_storyboard
    from .video_validation import verify_render
else:
    from video_schemes import render_options
    from video_story import prepare_storyboard
    from video_validation import verify_render


PORTRAIT_COVER = (900, 1200)
LANDSCAPE_COVER = (1200, 900)
PALETTES = (
    ((12, 15, 41), (39, 35, 74), (30, 25, 48), (255, 174, 63)),
    ((12, 28, 35), (38, 68, 67), (18, 44, 49), (140, 220, 157)),
    ((35, 15, 27), (73, 45, 57), (46, 30, 47), (255, 163, 93)),
)
CONTROL_BREAKS = re.compile(r'[\n\r\t]+')
NUMBER_TERM = re.compile(r'[+＋−-]?[0-9]+(?:[.,][0-9]+)*'
                         r'(?:\s*(?:至|到|[-–~～])\s*[+＋−-]?[0-9]+(?:[.,][0-9]+)*)?'
                         r'\s*(?:%|％|万元|万|元|年|天|步|项|件|个)?'
                         r'|[零〇一二两三四五六七八九十百千万亿点]+(?:天|月|岁|年|人|元|倍|次|件|项|步|个)')
STEP = re.compile(r'(?:首先|其次|之后|然后|最后|先|再|接着|第[一二三四五六七八九十]+[步项条])'
                  r'[，：,:]?[^，。！？；、]{0,15}')
PROP_NAMES = {'home': 'house', 'document': 'scroll', 'money': 'coin', 'health': 'check',
              'shield': 'shield', 'clock': 'clock', 'people': 'house', 'map': 'pin', 'light': 'star'}
SCENE_SOUNDS = {'opening': 'chord', 'compare': 'whoosh', 'steps': 'ding',
                'warning': 'buzz', 'number': 'coin', 'close': 'achieve', 'scene': 'item'}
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


def load_engine(skill_dir):
    engine = skill_dir.resolve() / 'scripts' / 'pixkit.py'
    if not engine.is_file():
        raise ValueError('找不到已安装的像素视频技能脚本')
    spec = importlib.util.spec_from_file_location('pixkit', engine)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.LW, module.LH = 180, 320
    module.W, module.H, module.FPS = 720, 1280, 24
    return module


def display_text(text):
    # The skill interprets ASCII braces as its internal highlight delimiters.
    return CONTROL_BREAKS.sub(' ', text).strip().replace('{', '｛').replace('}', '｝')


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


def title_block(px, canvas, text, cx, cy, width, size):
    for font_size in range(size, 23, -2):
        rows = list(wrap((text,), px.font(font_size), width))
        if len(rows) <= 3:
            break
    if len(rows) > 3:
        rows = rows[:3]
        tail = rows[-1]
        while tail and px.font(font_size).getlength(tail + '…') > width:
            tail = tail[:-1]
        rows[-1] = tail + '…'
    step = font_size * 1.3
    for index, line in enumerate(rows):
        px.put(canvas, px.txt(line, font_size), cx, cy + (index - (len(rows) - 1) / 2) * step)


def highlight(text, cues):
    keyword = next((cue for cue in cues if 1 < len(cue) <= 14 and cue in text), '')
    return text.replace(keyword, '{' + keyword + '}', 1) if keyword else text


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
    """Rank themes across the script, giving each passage and each distinct signal a vote."""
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


def cover_title(px, canvas, title, cx, cy, width, preferred_size):
    for size in range(preferred_size, 33, -2):
        rows = list(wrap((title,), px.font(size), width))
        if len(rows) <= 3:
            break
    if len(rows) > 3:
        rows = rows[:3]
        while px.font(size).getlength(rows[-1] + '…') > width:
            rows[-1] = rows[-1][:-1]
        rows[-1] += '…'
    step = size * 1.11
    for index, row in enumerate(rows):
        y = cy + (index - (len(rows) - 1) / 2) * step
        px.put(canvas, px.txt(row, size, COVER_GOLD, stroke=12), cx + 2, y + 5)
        px.put(canvas, px.txt(row, size, (255, 246, 220), stroke=9), cx, y)


def cover_image(px, path, size, title, sprites, character, colors):
    width, height = size
    portrait = height > width
    base, thin, thick, light, ground = colors
    low = Image.new('RGBA', (width // px.S, height // px.S), base)
    w, h = low.size
    draw = ImageDraw.Draw(low)
    for x in range(0, w, 7):
        draw.line((x, 0, x, h), fill=thin if x % 28 else thick)
    for y in range(0, h, 7):
        draw.line((0, y, w, y), fill=thin if y % 28 else thick)
    cx, cy = (w * .54, h * .61) if portrait else (w * .735, h * .50)
    radius = int(min(w, h) * .27)
    px.glow(low, cx, cy, radius * 1.33, light, 65, ry=radius * 1.13)
    draw.ellipse((cx - radius, cy + radius * .88, cx + radius, cy + radius * 1.12), fill=ground)
    rng = random.Random(18)
    for _ in range(13):
        angle = rng.uniform(0, math.tau)
        rad = radius * rng.uniform(.86, 1.35)
        x, y = cx + math.cos(angle) * rad, cy + math.sin(angle) * rad
        draw.rectangle((x - 1, y - 4, x + 1, y + 4), fill=COVER_GOLD)
        draw.rectangle((x - 4, y - 1, x + 4, y + 1), fill=COVER_GOLD)
    positions = ((.04, -.06, 1.80), (.64, .50, 1.00))
    for brush, (dx, dy, scale) in zip(sprites, positions):
        image_size = round(radius * scale)
        px.put(low, brush.resize((image_size, image_size), Image.Resampling.NEAREST),
               cx + dx * radius, cy + dy * radius)
    px.draw_char(low, character, cx - radius * .72, cy + radius * 1.09, 0, scale=2)
    canvas = low.resize(size, Image.Resampling.NEAREST)
    if portrait:
        cover_title(px, canvas, title, width * .5, height * .202, width * .82, 106)
    else:
        cover_title(px, canvas, title, width * .275, height * .49, width * .43, 102)
    canvas.convert('RGB').save(path, 'PNG')


def render_covers(px, directory, title, body, *, palette=0):
    sprites = [cover_sprite(px, motif) for motif in cover_motifs(body, title)]
    colors = COVER_COLORS[palette]
    jacket = px.mix(PALETTES[palette][3], (110, 64, 57), .55)
    character = px.make_character(hair='bob', glasses='round', mouth='smile', top_color=jacket)
    cover_image(px, directory / 'cover-portrait.png', PORTRAIT_COVER, title, sprites, character, colors)
    cover_image(px, directory / 'cover-landscape.png', LANDSCAPE_COVER, title, sprites, character, colors)


def offline_timeline(px, skill_dir, voice, body, duration):
    """Reuse the installed skill's local word aligner when its model is already cached."""
    transcribe = skill_dir.resolve() / 'scripts' / 'transcribe.py'
    if not transcribe.is_file() or importlib.util.find_spec('faster_whisper') is None:
        return None
    cache = Path(os.environ.get('HF_HOME') or Path.home() / '.cache/huggingface') / 'hub'
    model = next((path for size in ('small', 'base')
                  for path in sorted(cache.glob(f'models--Systran--faster-whisper-{size}/snapshots/*'))
                  if (path / 'model.bin').is_file() and (path / 'config.json').is_file()), None)
    if model is None:
        return None
    try:
        with TemporaryDirectory(prefix='pixel-word-timing-', dir=voice.parent) as temp:
            subprocess.run([sys.executable, str(transcribe), str(voice), temp, '--model', str(model)],
                           env={**os.environ, 'HF_HUB_OFFLINE': '1', 'HF_HUB_DISABLE_TELEMETRY': '1'},
                           check=True, capture_output=True, timeout=max(120, min(300, duration * 3)))
            timeline = px.Timeline(Path(temp) / 'words.json')
        approved = ''.join(char for char in body if char.isalnum())
        heard = ''.join(char for char in timeline.text if char.isalnum())
        if not heard or SequenceMatcher(None, approved, heard, autojunk=False).ratio() < .7:
            return None
        timeline.align_script(body)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return timeline


def aligned_time(timeline, phrase, start, end, fallback):
    if timeline:
        try:
            position = timeline.cue(phrase, after=start)
        except ValueError:
            return fallback
        if start - .05 <= position < end:
            return max(start, position)
    return fallback


def cue_time(beat, captions, timeline=None):
    """Approximate the word position within a measured synthesized caption."""
    cue = display_text(beat['cue'])
    for start, end, text in captions:
        if start >= beat['end'] or end <= beat['start']:
            continue
        offset = text.find(cue) if cue else -1
        if offset >= 0:
            units = sum(char.isalnum() for char in text)
            preceding = sum(char.isalnum() for char in text[:offset])
            estimated = start + (end - start) * preceding / max(1, units)
            position = aligned_time(timeline, cue, start, end, estimated)
            return max(beat['start'], position)
    return beat.get('cue_at', beat['start'])


def beat_backgrounds(px, variant, palette):
    """Build genuinely distinct portrait stage backgrounds per variant using pixkit's full background library."""
    width, height = px.LW, px.LH
    px.LW, px.LH = 480, 270
    try:
        if variant == 'console':
            cal = px.bg_calendar()
            px.fill_calendar(cal, 14)
            designs = {
                'opening': (px.bg_live_room(), 290),
                'scene': (px.bg_classroom(), 240),
                'compare': (px.bg_chalk_room(), 250),
                'steps': (cal, 250),
                'warning': (px.bg_live_room(), 180),
                'number': (cal, 310),
                'close': (px.bg_hall(), 240),
            }
            tint_color, tint_alpha = (8, 36, 42), .28
        elif variant == 'quest':
            street, _ = px.bg_street(width=480, seed=19)
            study = px.bg_study()
            px.desk(study)
            designs = {
                'opening': (px.bg_dusk_sky(), 300),
                'scene': (px.bg_land(), 240),
                'compare': (px.bg_chasm(), 240),
                'steps': (px.bg_garage(), 240),
                'warning': (study, 170),
                'number': (px.bg_land(), 160),
                'close': (street, 240),
            }
            tint_color, tint_alpha = (54, 24, 18), .24
        else:  # arcade
            street, _ = px.bg_street(width=480, seed=6)
            designs = {
                'opening': (px.bg_city_night(seed=5), 325),
                'scene': (px.bg_stage(), 240),
                'compare': (px.bg_chasm(), 240),
                'steps': (street, 220),
                'warning': (px.bg_chalk_room(), 310),
                'number': (px.bg_hall(), 240),
                'close': (px.bg_stage(), 240),
            }
            tint_color, tint_alpha = PALETTES[palette][0], .14
    finally:
        px.LW, px.LH = width, height
    backgrounds = {}
    for kind, (image, center) in designs.items():
        crop_width = 250 if kind == 'compare' else round(image.height * width / height)
        left = max(0, min(image.width - crop_width, center - crop_width // 2))
        cropped = image.crop((left, 0, left + crop_width, image.height))
        tint = Image.new('RGBA', cropped.size, tint_color + (255,))
        cropped = Image.blend(cropped, tint, tint_alpha)
        if variant == 'console':
            d = ImageDraw.Draw(cropped)
            for sy in range(0, cropped.height, 4):
                d.line([(0, sy), (cropped.width, sy)], fill=(0, 18, 22, 42))
        backgrounds[kind] = cropped.resize((width, height), Image.Resampling.NEAREST)
    return backgrounds


def variant_characters(px, variant, accent):
    """Distinct protagonist & supporting characters per style."""
    if variant == 'console':
        host = px.make_character(hair='slick', glasses='square', top='suit', mouth='normal',
                                 top_color=(36, 98, 114))
        other = px.make_character(hair='bob', glasses='round', top='suit', mouth='normal',
                                  top_color=(56, 148, 132))
    elif variant == 'quest':
        host = px.make_character(hair='bob', glasses='round', top='tee', mouth='smile',
                                 top_color=(196, 92, 54))
        other = px.make_character(hair='spiky', top='suit', mouth='smile',
                                  top_color=(148, 112, 64))
    else:
        host = px.make_character(hair='spiky', glasses=None, top='suit', mouth='smile',
                                 top_color=px.mix(accent, (124, 42, 118), .52))
        other = px.make_character(hair='bob', top='tee', mouth='smile',
                                  top_color=(84, 174, 118))
    return host, other


def stage_action(px, scene, variant, kind, t, elapsed, trigger, prop, host, other, accent, steps, npcs):
    """Draw rich variant-specific pixel animations harnessing pixkit's full visual primitives."""
    local = max(0.0, t - trigger)
    travel = px.ease_out(px.clamp(local / .9))
    floating_y = 148 + 3 * math.sin(elapsed * 3.0)
    draw = ImageDraw.Draw(scene)

    # Variant atmospheric low-res effects
    if variant == 'arcade' and kind in ('opening', 'scene', 'close'):
        px.stars(scene, elapsed)
    elif variant == 'console':
        px.cone(scene, (90, 0), (24, 245), (156, 245), (70, 235, 200), a=32, steps=3)
    elif variant == 'quest':
        if kind == 'opening':
            px.draw_landmark(draw, 'school', 124, elapsed, g=222)
        elif kind == 'scene':
            px.draw_landmark(draw, 'house', 132, elapsed, g=222)
            for idx, npc in enumerate(npcs[:2]):
                px.draw_char(scene, npc, 118 + idx * 32, 224, elapsed, scale=2, flip=True, ph=idx * 1.4)
        elif kind == 'steps':
            car_x = int(52 + 78 * travel)
            px.draw_car(draw, car_x, 226, body=(204, 108, 52))
        elif kind == 'close':
            px.draw_landmark(draw, 'tower', 134, elapsed, g=222)

    if kind == 'compare':
        deck_y = 178
        character_x = max(36, 44 + 86 * travel)
        if variant == 'quest':
            for step in range(round(10 * travel)):
                x = 20 + step * 15
                draw.rectangle((x, deck_y, x + 12, deck_y + 8), fill=(138, 86, 46))
                draw.rectangle((x, deck_y, x + 12, deck_y + 2), fill=(244, 198, 112))
        elif variant == 'console':
            draw.line((20, deck_y + 3, 20 + int(140 * travel), deck_y + 3), fill=(96, 240, 210), width=4)
            for step in range(round(8 * travel)):
                x = 24 + step * 18
                draw.rectangle((x, deck_y, x + 6, deck_y + 6), fill=(180, 255, 236))
        else:
            for step in range(round(10 * travel)):
                x = 22 + step * 15
                draw.rectangle((x, deck_y, x + 11, deck_y + 7), fill=(117, 83, 56))
                draw.rectangle((x, deck_y, x + 11, deck_y + 2), fill=(255, 204, 88))
        px.draw_char(scene, other, 144, deck_y, elapsed, scale=2, flip=True)
        px.draw_char(scene, host, character_x, deck_y, elapsed, scale=2, walking=0 < local < .9)
    elif kind in ('steps', 'warning'):
        mark = px.ICONS['cross' if kind == 'warning' else 'check']
        mark = mark.resize((16, 16), Image.Resampling.NEAREST)
        for index, step_at in enumerate(steps):
            y = 117 + index * 32
            box_fill = (16, 42, 46) if variant == 'console' else (52, 32, 24) if variant == 'quest' else (28, 22, 46)
            draw.rectangle((13, y - 8, 31, y + 9), fill=box_fill, outline=accent)
            if t >= step_at:
                px.put(scene, mark, 22, y, alpha=px.clamp((t - step_at) / .15))
        px.draw_char(scene, host, 138, 224, elapsed, scale=3)
    elif kind == 'number':
        if variant == 'quest':
            for bar_i, bh in enumerate((42, 68, 96)):
                px.gold_bar(scene, 78 + bar_i * 28, int(bh * travel), w=20)
        elif variant == 'console':
            for bar_i, bh in enumerate((38, 72, 102)):
                bx = 78 + bar_i * 28
                top_y = 212 - int(bh * travel)
                draw.rectangle((bx, top_y, bx + 18, 212), fill=(48, 198, 178), outline=(170, 255, 240))
        else:
            px.pedestal(scene, 114, lit=travel)
            for ci in range(3):
                px.draw_coin(draw, 92 + ci * 22, int(152 - 14 * travel + 4 * math.sin(elapsed * 5 + ci)), elapsed * 4 + ci)
        if t >= trigger:
            px.put(scene, prop, 114, floating_y - 10 + (1 - travel) * 14, alpha=travel, scale=.65 + .35 * travel)
        px.draw_char(scene, host, 44, 228, elapsed, scale=3)
    else:
        cx = 126 if kind == 'scene' else 100
        if kind != 'scene':
            if variant == 'arcade':
                px.pedestal(scene, cx, lit=travel)
            elif variant == 'console':
                draw.rectangle((cx - 32, 168, cx + 32, 188), fill=(16, 46, 54), outline=(96, 240, 210))
                draw.line((cx - 30, 172, cx + 30, 172), fill=(180, 255, 240), width=2)
            else:
                draw.ellipse((cx - 30, 181, cx + 30, 190), fill=(42, 24, 18))
                draw.rectangle((cx - 28, 166, cx + 28, 185), fill=(116, 72, 42), outline=(238, 182, 94))
        if t >= trigger:
            px.glow(scene, cx, floating_y, 32, accent, int(68 * travel))
            px.put(scene, prop, cx, floating_y + (1 - travel) * 16, alpha=travel, scale=.62 + .38 * travel)
        host_x = 38 + 18 * travel if kind == 'scene' else 44
        px.draw_char(scene, host, host_x, 231, elapsed, scale=3, walking=kind == 'scene' and 0 < local < .9)

    if t >= trigger:
        if variant == 'arcade':
            px.level_up_beam(scene, 48, t, trigger, ground=232)
            px.sparks(scene, t, trigger, 114, 140, n=18, seed=17)
        elif variant == 'quest':
            px.sparks(scene, t, trigger, 108, 146, n=12, seed=29)
        else:
            px.sparks(scene, t, trigger, 96, 138, n=10, seed=41)


def draw_variant(px, canvas, variant, accent, part, parts, t, beat_start, trigger, focus, head_img):
    """Render unmistakably distinct UI chrome, HUD, and framing per style."""
    draw = ImageDraw.Draw(canvas)
    progress = (part + 1) / max(1, parts)

    if variant == 'console':
        # Cyber-terminal top telemetry strip + CRT scanline bars + arrow pointer
        top_bar = Image.new('RGBA', (px.W - 48, 76), (8, 28, 34, 224))
        td = ImageDraw.Draw(top_bar)
        td.rectangle([0, 0, top_bar.width - 1, top_bar.height - 1], outline=(84, 232, 206, 255), width=3)
        td.rectangle([14, 16, 26, 28], fill=(110, 250, 210, 255) if int(t * 3) % 2 == 0 else (30, 90, 90, 255))
        px.put(top_bar, px.txt(f'SYS://ANALYZE · NODE {part + 1:02d}/{parts:02d}', 26, (130, 245, 220)), 38, 23, anchor='l')
        pbar = px.progress_bar(top_bar.width - 48, 14, progress, fg=(96, 240, 205), bg=(18, 52, 58))
        px.put(top_bar, pbar, 24, 54, anchor='l')
        px.put(canvas, top_bar, px.W // 2, 104)
        # Animated left/right terminal scanlines
        y = 372 + int(t * 145) % 520
        for x in (20, px.W - 20):
            draw.line((x, 340, x, 940), fill=(44, 140, 134, 220), width=3)
            draw.rectangle((x - 8, y - 16, x + 8, y + 16), fill=(120, 255, 225, 255))
        if t >= trigger:
            px.arrow(canvas, t, trigger, px.W // 2, 332, px.W // 2, 468, color=(110, 245, 215), width=8)
        # Bottom cyber readout footer
        footer = px.progress_bar(px.W - 120, 12, progress, fg=(96, 240, 205), bg=(16, 44, 48))
        px.put(canvas, footer, px.W // 2, 1118)

    elif variant == 'quest':
        # RPG Adventure Quest Header Banner + Dialogue Bubble + Milestone Route Trail
        banner = px.panel(px.W - 72, 82, (238, 174, 86), (54, 28, 22)).copy()
        px.put(banner, px.ICONS['scroll'].resize((44, 44), Image.Resampling.NEAREST), 42, 41)
        px.put(banner, px.txt(f'冒险图鉴 · 第 {part + 1}/{parts} 站', 28, (255, 214, 128)), 82, 26, anchor='l')
        px.put(banner, px.txt(focus[:16], 22, (242, 224, 198)), 82, 56, anchor='l')
        px.put(canvas, banner, px.W // 2, 106)
        if t >= trigger + 0.15:
            px.bubble(canvas, t, trigger + 0.15, 268, 760, focus[:10], size=28, sfx=None)
        # Adventure map trail with station nodes and bouncing pin
        draw.line((68, 1104, px.W - 68, 1104), fill=(142, 94, 56, 255), width=6)
        for st in range(parts):
            sx = 68 + int((px.W - 136) * (0.5 if parts == 1 else st / (parts - 1)))
            fill = (255, 196, 78, 255) if st <= part else (82, 54, 42, 255)
            draw.ellipse((sx - 10, 1094, sx + 10, 1114), fill=fill, outline=(255, 236, 172, 255), width=2)
        travel = 1.0 if parts == 1 else part / (parts - 1)
        x = 68 + int((px.W - 136) * travel)
        px.put(canvas, px.ICONS['pin'], x, 1076 + 5 * math.sin(t * 4.2))

    else:
        # Classic Arcade Game HUD (player_hud / badge / stage energy bar + pixel frame corners)
        if part == 0:
            px.badge(canvas, t, beat_start, '街机闯关', head_img=head_img, sub=f'STAGE 1/{parts}', color=accent)
        else:
            px.player_hud(canvas, t, beat_start, head_img, '主讲玩家', part + 1, focus[:7] or '闯关解析')
        # Corner arcade cabinet brackets
        for cx, cy, dx, dy in ((24, 68, 26, 26), (px.W - 24, 68, -26, 26),
                               (24, 1140, 26, -26), (px.W - 24, 1140, -26, -26)):
            draw.line((cx, cy, cx + dx, cy), fill=accent + (255,), width=5)
            draw.line((cx, cy, cx, cy + dy), fill=accent + (255,), width=5)
        # 12-cell arcade energy/stage meter
        count = 12
        done = max(1, math.ceil((part + 1) * count / parts))
        for index in range(count):
            x = 104 + 44 * index
            draw.rectangle((x, 1112, x + 32, 1126),
                           fill=(accent if index < done else (42, 36, 66)) + (255,),
                           outline=(255, 232, 160, 180) if index < done else None)


def game_scenes(px, beats, captions, duration, title, variant, palette, emphasis, timeline):
    backgrounds = beat_backgrounds(px, variant, palette)
    accent = PALETTES[palette][3]
    host, other = variant_characters(px, variant, accent)
    npcs = px.random_npcs(3, seed=21)
    idle = host['idle']
    head_img = idle.crop((0, 0, idle.width, min(16, idle.height))).resize((64, 52), Image.Resampling.NEAREST)
    vig = px.vignette() if variant == 'console' else None
    panel_fill = (10, 30, 36) if variant == 'console' else (48, 24, 18) if variant == 'quest' else (22, 15, 34)
    panel_border = (96, 240, 210) if variant == 'console' else (244, 174, 84) if variant == 'quest' else accent
    progress = 20

    def scene(index, beat):
        start, end = beat['start'], min(beat['end'], duration)
        kind = beat['kind']
        background = backgrounds[kind]
        focus = display_text(beat['label'])
        spoken_text = display_text(beat['text'])
        term = emphasis if emphasis and emphasis in spoken_text else beat['cue']
        spoken_at = cue_time({**beat, 'cue': term}, captions, timeline)
        trigger = min(end - min(.08, (end - start) / 3), spoken_at)
        sound = SCENE_SOUNDS[kind]
        motif = PROP_NAMES[beat['motif']]
        sprite = cover_sprite(px, motif)
        prop = sprite.resize((37, 37), Image.Resampling.NEAREST)
        icon = sprite.resize((68, 68), Image.Resampling.NEAREST)
        panel = px.panel(px.W - 120, 152, panel_border, panel_fill).copy()
        px.put(panel, icon, 57, panel.height // 2)
        title_block(px, panel, focus, (panel.width + 100) // 2, panel.height // 2, panel.width - 146, 38)
        step_texts = ([match.group() for match in STEP.finditer(spoken_text)][:3]
                      if kind == 'steps' else [])
        step_cues = [(cue_time({**beat, 'cue': step}, captions, timeline), step) for step in step_texts]
        if kind in ('steps', 'warning') and not step_cues:
            step_cues = [(trigger, focus)]
        checks = [at for at, _ in step_cues]
        recap = [display_text(item['cue'])[:12] for item in beats[max(0, index - 3):index]]
        num_match = NUMBER_TERM.search(spoken_text) if kind == 'number' else None
        num_digits = int(re.sub(r'[^0-9]', '', num_match.group())) if num_match and re.search(r'[0-9]', num_match.group()) else None

        def low(t):
            nonlocal progress
            next_progress = int((20 + 68 * t / duration) // 5) * 5
            if next_progress > progress:
                progress = next_progress
                print(f'PROGRESS {progress}', flush=True)
            image = background.copy()
            stage_action(px, image, variant, kind, t, t - start, trigger, prop, host, other, accent, checks, npcs)
            return image

        def high(canvas, t):
            if vig is not None:
                canvas.alpha_composite(vig)
            center = px.W // 2
            if index == 0:
                title_block(px, canvas, title, center, 266, px.W - 140, 46)
            px.ring(canvas, t, trigger, center if kind != 'scene' else 500, 571, 86, color=panel_border, width=4)
            if t >= trigger:
                px.sfx_at(trigger, sound)
                alpha, scale = px.pop_k(t, trigger)
                px.put(canvas, panel, center, 412 if index == 0 else 284, alpha, scale)
            if kind == 'number' and num_match:
                num_text = (
                    px.counter(t, trigger, 0.55, num_digits, done=num_match.group().strip())
                    if (num_digits and 0 < num_digits <= 10_000_000)
                    else num_match.group().strip()
                )
                px.label(canvas, t, trigger, center, 446, num_text, 74, px.GOLD, stroke=6)
            for step, (at, phrase) in enumerate(step_cues):
                px.label(canvas, t, at, 158, (117 + step * 32) * px.S,
                         phrase[:12], 26, px.CHALK, stroke=3, sfx='ding' if step else None, anchor='l')
            if kind == 'close':
                for item, phrase in enumerate(dict.fromkeys(recap)):
                    px.label(canvas, t, trigger + item * .21, center, 810 + item * 59,
                             phrase, 34, px.CHALK, stroke=4)
            draw_variant(px, canvas, variant, accent, index, len(beats), t, start, trigger, focus, head_img)

        return start, end, low, high

    return [scene(index, beat) for index, beat in enumerate(beats)]


def pixel_chapters(beats):
    # The original pixkit chapter navigator needs room for each short label on portrait.
    count = min(5, len(beats))
    return [(beats[index]['start'], display_text(beats[index]['label'])[:5])
            for index in (round(position * (len(beats) - 1) / max(1, count - 1)) for position in range(count))]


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
        pieces = list(wrap((clause,), font, width))
        rows.extend(pieces[:-1])
        current = pieces[-1]
    if current:
        rows.append(current)
    if len(rows) > 1 and len(rows[-1]) <= 3 and len(rows[-2]) > 6:
        trailing = rows[-2] + rows[-1]
        pivot = len(trailing) // 2
        if max(font.getlength(trailing[:pivot]), font.getlength(trailing[pivot:])) <= width:
            rows[-2:] = [trailing[:pivot], trailing[pivot:]]
    return rows


def subtitle_track(px, captions, cues, *, size=50, timeline=None):
    tracks = []
    for start, end, text in captions:
        rows = subtitle_rows(text, px.font(size), px.W - 110)
        seconds_per_char = (end - start) / sum(map(len, rows))
        positions = [start]
        estimated = start
        for previous, row in zip(rows, rows[1:]):
            estimated += len(previous) * seconds_per_char
            position = aligned_time(timeline, row, positions[-1], end, estimated)
            margin = min(.05, (end - positions[-1]) / 3)
            positions.append(max(positions[-1] + margin, min(end - margin, position)))
        tracks.extend((at, stop, highlight(row, cues))
                      for at, stop, row in zip(positions, [*positions[1:], end], rows))
    return tracks


def render(manifest, skill_dir):
    directory = manifest.resolve().parent
    spec = json.loads(manifest.read_text(encoding='utf-8'))
    title = display_text(spec['title'])
    body = spec['body']
    options = render_options(spec.get('prompt', ''))
    cover = display_text(options.get('cover') or spec.get('cover') or title) or title
    variant = spec.get('variant', 'arcade')
    palette = {'console': 1, 'quest': 2}.get(variant, 0)
    palette = {'warm': 2, 'cool': 1}.get(options.get('tone'), palette)
    voice = directory / 'narration.wav'
    with wave.open(str(voice), 'rb') as wav:
        duration = wav.getnframes() / wav.getframerate()
    captions = read_caption_rows(directory / 'captions.json', duration)
    story = prepare_storyboard(directory, spec)
    px = load_engine(skill_dir)
    timeline = offline_timeline(px, skill_dir, voice, body, duration)
    timing = 'offline_word_alignment' if timeline else 'measured_narration_segments'
    frames = math.ceil(duration * px.FPS)
    render_duration = frames / px.FPS
    beats = [*story['beats'][:-1], {**story['beats'][-1], 'end': render_duration}]
    print('PROGRESS 20', flush=True)
    external_covers = spec.get('external_covers', False)
    if not external_covers:
        render_covers(px, directory, cover, body, palette=palette)
    emphasis = display_text(options.get('emphasis', ''))
    scenes = game_scenes(px, beats, captions, render_duration, title, variant, palette, emphasis, timeline)
    if options.get('large_captions'):
        draw_caption = px.draw_caption

        def draw_large_caption(frame, time, captions):
            draw_caption(frame, time, captions, size=58)

        px.draw_caption = draw_large_caption
    cues = [emphasis, *(display_text(beat['cue']) for beat in beats)]
    subtitles = subtitle_track(px, captions, cues, size=58 if options.get('large_captions') else 50,
                               timeline=timeline)
    cuts = [beat['start'] for previous, beat in zip(beats, beats[1:]) if previous['kind'] != beat['kind']]
    video = px.Video(
        scenes, render_duration, subtitles, str(voice), str(directory / 'video.mp4'),
        chapters=pixel_chapters(beats), cuts=cuts, bgm=options.get('music', True), bgm_vol=.42,
    )
    video.render(log_every=120)
    verify_render(directory, 'pixel', render_duration, covers=not external_covers)
    (directory / 'pixel-render.json').write_text(json.dumps({'timing': timing}), encoding='utf-8')
    print('PROGRESS 100', flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--manifest', type=Path, required=True)
    parser.add_argument('--skill-dir', type=Path, required=True)
    args = parser.parse_args()
    render(args.manifest, args.skill_dir)


if __name__ == '__main__':
    main()
