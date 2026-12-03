"""Render a narrated portrait short with the installed pixel-explainer-video skill."""

import argparse
from bisect import bisect_right
import importlib.util
import json
import math
from pathlib import Path
import random
import re
import wave

from PIL import Image, ImageDraw

if __package__:
    from .video_schemes import render_options
else:
    from video_schemes import render_options


PORTRAIT_COVER = (900, 1200)
LANDSCAPE_COVER = (1200, 900)
PALETTES = (
    ((12, 15, 41), (39, 35, 74), (30, 25, 48), (255, 174, 63)),
    ((12, 28, 35), (38, 68, 67), (18, 44, 49), (140, 220, 157)),
    ((35, 15, 27), (73, 45, 57), (46, 30, 47), (255, 163, 93)),
)
CONTROL_BREAKS = re.compile(r'[\n\r\t]+')
PHRASE_END = re.compile(r'[。！？!?；;，、,：:]')
NUMBER_TERM = re.compile(r'[0-9]+(?:\.[0-9]+)?(?:%|％|万|年|天|步|项)?')
SCENE_MOTIFS = (
    (re.compile(r'预算|费用|保费|成本|价格|赔付|支出'), 'coin'),
    (re.compile(r'合同|保单|手册|文件|规则|法律|条款'), 'scroll'),
    (re.compile(r'地点|出发|路线|坐标|目的地'), 'pin'),
    (re.compile(r'资料|学习|读书|出版|书籍'), 'book'),
    (re.compile(r'核对|验证|检查|测试|确认'), 'check'),
    (re.compile(r'家庭|住所|居民|社区'), 'house'),
)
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


def highlight(text, title):
    terms = sorted(PHRASE_END.split(title), key=len, reverse=True)
    keyword = next((term for term in terms if 2 <= len(term) <= 8 and term in text), '')
    if not keyword:
        number = NUMBER_TERM.search(text)
        keyword = number.group() if number else next((part[-min(4, len(part)):] for part in reversed(PHRASE_END.split(text))
                                                       if len(part.strip()) >= 2), '')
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


def create_backdrop(px, index, width, height):
    top, middle, floor, accent = PALETTES[index % len(PALETTES)]
    result = Image.new('RGBA', (width, height))
    draw = ImageDraw.Draw(result)
    ground = int(height * 0.77)
    px.bands(draw, 0, ground, top, middle, 9, x1=width)
    rng = random.Random(41 + index)
    for _ in range(38):
        xx, yy = rng.randrange(width), rng.randrange(ground)
        color = px.mix(middle, accent, rng.uniform(.23, .54))
        draw.rectangle((xx, yy, xx + 1, yy + 1), fill=color)
    span = max(8, width // 13)
    for x in range(-span, width, span):
        rise = rng.randint(max(2, ground // 20), max(3, ground // 6))
        draw.rectangle((x, ground - rise, x + span - 2, ground), fill=px.mix(middle, floor, .65))
        for win_y in range(ground - rise + 3, ground - 2, 6):
            if rng.random() < .72:
                draw.rectangle((x + 3, win_y, x + 4, win_y + 2), fill=px.mix(middle, accent, .40))
    draw.rectangle((0, ground, width, height), fill=floor)
    draw.line((0, ground, width, ground), fill=px.mix(floor, accent, .42), width=2)
    for x in range(-width // 2, width * 2, span * 2):
        draw.line((width // 2 + (x - width // 2) // 3, ground, x, height), fill=px.mix(floor, middle, .55))
    for offset in (5, 10, 16, 24, 35, 48):
        draw.line((0, ground + offset, width, ground + offset), fill=px.mix(floor, middle, .55))
    return result


def pixel_icon(px, text, default='star'):
    name = next((name for pattern, name in SCENE_MOTIFS if pattern.search(text)), default)
    image = px.ICONS[name]
    return image.resize((72, 72), Image.Resampling.NEAREST)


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


def cover_image(px, path, size, title, sprites, character):
    width, height = size
    portrait = height > width
    low = Image.new('RGBA', (width // px.S, height // px.S), (255, 242, 216))
    w, h = low.size
    draw = ImageDraw.Draw(low)
    for x in range(0, w, 7):
        draw.line((x, 0, x, h), fill=(249, 221, 180) if x % 28 else (246, 204, 150))
    for y in range(0, h, 7):
        draw.line((0, y, w, y), fill=(249, 221, 180) if y % 28 else (246, 204, 150))
    cx, cy = (w * .54, h * .61) if portrait else (w * .735, h * .50)
    radius = int(min(w, h) * .27)
    px.glow(low, cx, cy, radius * 1.33, (255, 185, 77), 65, ry=radius * 1.13)
    draw.ellipse((cx - radius, cy + radius * .88, cx + radius, cy + radius * 1.12), fill=(238, 184, 110))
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


def render_covers(px, directory, title, body):
    sprites = [cover_sprite(px, motif) for motif in cover_motifs(body, title)]
    character = px.make_character(hair='bob', glasses='round', mouth='smile', top_color=(179, 93, 53))
    cover_image(px, directory / 'cover-portrait.png', PORTRAIT_COVER, title, sprites, character)
    cover_image(px, directory / 'cover-landscape.png', LANDSCAPE_COVER, title, sprites, character)


def scene_starts(captions, body):
    """Begin new scenes at paragraph boundaries or caption-aligned review points."""
    starts = [0.0]
    paragraph_openings = [display_text(line)[:12] for line in body.splitlines() if line.strip()][1:]
    opening_index = 0
    for start, _, text in captions[1:]:
        at_paragraph = opening_index < len(paragraph_openings) and text.startswith(paragraph_openings[opening_index][:6])
        if at_paragraph:
            opening_index += 1
        if at_paragraph or start - starts[-1] >= 5:
            if start > starts[-1]:
                starts.append(start)
    return starts


def chapter_scenes(px, starts, duration, captions, title, character, *, palette=None):
    starts = [start for start in starts if start < duration]
    captions_start = [row[0] for row in captions]
    backgrounds = [create_backdrop(px, index, px.LW, px.LH) for index in range(len(PALETTES))]
    scenes = []
    progress = 20

    def scene(index, start, end):
        palette_index = index % len(PALETTES) if palette is None else palette
        accent = PALETTES[palette_index][-1]
        background = backgrounds[palette_index]
        event_at = start + min(.15, (end - start) / 5)
        active_text = captions[min(bisect_right(captions_start, start + .15), len(captions)) - 1][2]
        if start == 0:
            active_text = captions[0][2]
        topic = title if index == 0 else next((part.strip() for part in PHRASE_END.split(active_text)
                                               if part.strip()), active_text)
        caption_panel = px.panel(px.W - 128, 200, accent).copy()
        px.put(caption_panel, pixel_icon(px, topic), 62, caption_panel.height // 2)
        title_block(px, caption_panel, topic, (caption_panel.width + 112) // 2,
                    caption_panel.height // 2, caption_panel.width - 168, 46)
        progress_bars = min(len(starts), 7)
        marker = min(progress_bars - 1, index * progress_bars // len(starts))

        def low(t):
            nonlocal progress
            next_progress = int((20 + 68 * t / duration) // 5) * 5
            if next_progress > progress:
                progress = next_progress
                print(f'PROGRESS {progress}', flush=True)
            image = background.copy()
            local = t - start
            character_x = 90 + 10 * math.sin(local * 1.3 + index)
            px.draw_char(image, character, character_x, int(px.LH * .78) + 4, local, scale=3,
                         walking=.18 < local < .75 and index > 0)
            px.sparks(image, t, event_at, int(character_x + 35), int(px.LH * .61), n=10, seed=index + 5)
            return image

        def high(image, t):
            cx = px.W // 2
            px.put(image, px.panel(px.W - 100, 62, accent), cx, 126)
            px.put(image, px.txt('像素知识解说', 27, px.GOLD), cx, 126)
            x0, gap = 50, 6
            width = (px.W - 2 * x0 - gap * (progress_bars - 1)) // progress_bars
            draw = ImageDraw.Draw(image)
            for j in range(progress_bars):
                left = x0 + j * (width + gap)
                draw.rectangle((left, 177, left + width - 1, 183),
                               fill=accent if j <= marker else (76, 70, 106))
            if t >= event_at:
                px.sfx_at(event_at, 'chord' if index == 0 else 'item')
                alpha, scale = px.pop_k(t, event_at)
                px.put(image, caption_panel, cx, 365, alpha, scale)

        return start, end, low, high

    for index, (start, end) in enumerate(zip(starts, [*starts[1:], duration])):
        scenes.append(scene(index, start, end))
    return scenes


def subtitle_track(px, captions, title, *, size=50):
    tracks = []
    for start, end, text in captions:
        rows = list(wrap((text,), px.font(size), px.W - 110))
        seconds_per_char = (end - start) / sum(map(len, rows))
        position = start
        for row in rows:
            next_position = position + seconds_per_char * len(row)
            tracks.append((position, next_position, highlight(row, title)))
            position = next_position
    return tracks


def render(manifest, skill_dir):
    directory = manifest.resolve().parent
    spec = json.loads(manifest.read_text(encoding='utf-8'))
    title = display_text(spec['title'])
    body = spec['body']
    options = render_options(spec.get('prompt', ''))
    cover = display_text(options.get('cover') or spec.get('cover') or title) or title
    palette = {'console': 1, 'quest': 2}.get(spec.get('variant'))
    palette = {'warm': 2, 'cool': 1}.get(options.get('tone'), palette)
    voice = directory / 'narration.wav'
    with wave.open(str(voice), 'rb') as wav:
        duration = wav.getnframes() / wav.getframerate()
    if not 0.25 <= duration <= 600:
        raise ValueError('配音时长必须在 0.25 秒至 10 分钟之间')
    captions = read_caption_rows(directory / 'captions.json', duration)
    px = load_engine(skill_dir)
    render_duration = math.ceil(duration * px.FPS) / px.FPS
    character = px.make_character(hair='bob', glasses='round', mouth='smile', top_color=(133, 102, 186))
    print('PROGRESS 20', flush=True)
    render_covers(px, directory, cover, body)
    starts = scene_starts(captions, body)
    scenes = chapter_scenes(px, starts, render_duration, captions, title, character, palette=palette)
    if options.get('large_captions'):
        draw_caption = px.draw_caption

        def draw_large_caption(frame, time, captions):
            draw_caption(frame, time, captions, size=58)

        px.draw_caption = draw_large_caption
    subtitles = subtitle_track(px, captions, options.get('emphasis') or title,
                               size=58 if options.get('large_captions') else 50)
    video = px.Video(
        scenes, render_duration, subtitles, str(voice), str(directory / 'video.mp4'),
        chapters=(), bgm=options.get('music', True), bgm_vol=.42,
    )
    video.render(log_every=120)
    print('PROGRESS 100', flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--manifest', type=Path, required=True)
    parser.add_argument('--skill-dir', type=Path, required=True)
    args = parser.parse_args()
    render(args.manifest, args.skill_dir)


if __name__ == '__main__':
    main()
