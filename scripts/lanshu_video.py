"""Render locally adapted Lanshu explainers against the approved narration.

Style catalog adapted from https://github.com/cclank/lanshu-create-ai-presenter-video (MIT).
"""
import argparse
from bisect import bisect_right
import json
import math
from pathlib import Path
import subprocess
import wave

from PIL import Image, ImageDraw

if __package__:
    from .pixel_video import display_text, load_engine, read_caption_rows, wrap
    from .video_schemes import LANSHU_STYLES, render_options
else:
    from pixel_video import display_text, load_engine, read_caption_rows, wrap
    from video_schemes import LANSHU_STYLES, render_options

FPS = 24
SIZE = (1280, 720)
PALETTES = {
    # background, paper, ink, accent
    'editorial': ('#eee8db', '#fffaf0', '#282421', '#a73529'),
    'signal': ('#101f28', '#19333d', '#edf9f2', '#c6ff6c'),
    'notebook': ('#dcdfd0', '#fbf9ec', '#292f34', '#3457ac'),
    'paper': ('#cfad91', '#fff1d8', '#39291d', '#a54b27'),
    'comic': ('#f6cd55', '#fff4d2', '#20182a', '#b52e59'),
    'cinematic': ('#141625', '#252943', '#eef0ff', '#8bd6f1'),
    'drafting': ('#142532', '#193645', '#edf8fe', '#89d7f8'),
    'chalkboard': ('#352b29', '#233b34', '#f6f2df', '#ffd877'),
    'clay': ('#d6dfda', '#f5eee2', '#233c36', '#2e7369'),
    'reasoning': ('#162941', '#233c5a', '#f1f7ff', '#94e5fc'),
    'casefile': ('#b58a62', '#f9ecd8', '#34271f', '#9b3328'),
    'sitcom': ('#dad2ed', '#fff3ea', '#29223d', '#9e3564'),
}


def draw_lines(draw, font, value, at, width, color, limit=3):
    x, y = at
    for line in list(wrap((value,), font, width))[:limit]:
        draw.text((x, y), line, font=font, fill=color, anchor='lt')
        y += round(font.size * 1.34)
    return y


def hero_text(text):
    # Keep excerpts verbatim. The approved script remains the audio and subtitle source.
    phrase = text[:29]
    for mark in ('，', '。', '；', '！', '？'):
        before, sep, _ = phrase.partition(mark)
        if sep and 7 <= len(before) < len(phrase):
            phrase = before
    return phrase + ('…' if len(phrase) == 29 and len(text) > 29 else '')


def decoration(draw, style, ink, accent, paper, width, height, active):
    x = width * .70
    y = height * .34
    if style in ('signal', 'drafting', 'reasoning'):
        for row in range(3):
            a, b = x + 72 * (row % 2), y + row * 48
            draw.ellipse((a, b, a+27, b+27), outline=accent, width=3)
            if row:
                draw.line((x + 20, b-21, a + 12, b), fill=accent, width=2)
            if row <= active:
                draw.ellipse((a+7, b+7, a+20, b+20), fill=accent)
        return
    if style == 'casefile':
        draw.line((x + 15, y+36, x+152, y+80, x+52, y+138), fill=accent, width=4)
        for index, (dx, dy) in enumerate(((0, 0), (124, 54), (25, 112))):
            draw.rectangle((x+dx, y+dy, x+dx+85, y+dy+56), fill=paper, outline=ink, width=2)
            draw.ellipse((x+dx+36, y+dy-4, x+dx+47, y+dy+7), fill=accent)
            if index <= active:
                draw.line((x+dx+12, y+dy+34, x+dx+66, y+dy+34), fill=ink, width=3)
        return
    if style in ('comic', 'sitcom'):
        draw.rounded_rectangle((x, y, x+194, y+100), radius=30, outline=ink, fill=paper, width=3)
        draw.polygon([(x+25, y+90), (x+19, y+127), (x+61, y+92)], fill=paper)
        for index in range(3):
            xx = x + 48 + 41 * index
            draw.ellipse((xx, y+43, xx+16, y+59), fill=accent if index <= active else ink)
        return
    if style == 'clay':
        for index in range(3):
            xx, yy = x + 51 * index, y + (2-index) * 20
            draw.ellipse((xx, yy+105, xx+108, yy+132), fill='#a3b5aa')
            draw.rounded_rectangle((xx+12, yy+26, xx+94, yy+120), radius=26,
                                   fill=accent if index <= active else paper, outline=ink, width=2)
        return
    if style == 'cinematic':
        for index in range(3):
            radius = 28 + 23 * index
            cx = x + 80 + (active - 1) * 9
            draw.ellipse((cx-radius, y+70-radius, cx+radius, y+70+radius),
                         outline=accent if index <= active else ink, width=3)
        return
    for index in range(3):
        xx = x + 17 * index
        yy = y + 29 * index
        if style == 'paper':
            draw.polygon([(xx, yy), (xx+151, yy-18), (xx+184, yy+34), (xx+32, yy+55)],
                         fill=accent if index <= active else paper, outline=ink)
        else:
            draw.rounded_rectangle((xx, yy, xx+159, yy+45), radius=4,
                                   fill=paper, outline=accent if index <= active else ink, width=2)
            draw.line((xx+16, yy+22, xx+103, yy+22), fill=accent if index <= active else ink, width=3)


def render_frame(px, style, title, text, index, count, progress, options, size=SIZE, *, cover=False):
    width, height = size
    bg, paper, ink, accent = PALETTES[style]
    if options.get('tone'):
        accents = {'warm': ('#ffca86', '#9d4524'), 'cool': ('#9eeefa', '#245b8c')}
        dark = style in ('signal', 'cinematic', 'drafting', 'chalkboard', 'reasoning')
        accent = accents[options['tone']][0 if dark else 1]
    image = Image.new('RGB', size, bg)
    draw = ImageDraw.Draw(image)
    margin = max(42, width // 16)
    top, bottom = int(height*.18), int(height*(.85 if cover else .76))
    draw.rounded_rectangle((margin, top, width-margin, bottom), radius=12, fill=paper,
                           outline=ink if style in ('comic', 'chalkboard') else None, width=4)
    if style in ('notebook', 'drafting', 'reasoning'):
        for x in range(margin+23, width-margin-12, 32):
            for y in range(top+20, bottom-12, 26):
                draw.point((x,y), fill=accent)
    elif style == 'comic':
        for x in range(13, width, 20):
            for y in range(13, height, 20):
                if x < margin or y < top or x > width-margin or y > bottom:
                    draw.ellipse((x,y,x+3,y+3), fill=accent)
    if not cover:
        draw_lines(draw, px.font(22), title, (margin, int(height*.09)), width-2*margin, ink, 1)
    if cover:
        px_size = max(48, min(92, width // 12))
        draw_lines(draw, px.font(px_size), title, (margin+32, top+56), width-2*margin-64, ink, 4)
        draw.line((margin+32, bottom-48, width-margin-32, bottom-48), fill=accent, width=7)
    else:
        label = options.get('emphasis', '')
        emphasis = label if label and label in text else ''
        focal = hero_text(text)
        draw_lines(draw, px.font(49), focal, (margin+38, top+60), int(width*.49), ink)
        if emphasis:
            draw_lines(draw, px.font(29), emphasis, (margin+39, bottom-62), int(width*.46), accent, 1)
        decoration(draw, style, ink, accent, paper, width, height, min(2, int(progress*3)))
        draw.rectangle((margin+38, bottom-12, width-margin-38, bottom-7), fill=bg)
        span = width - 2*margin - 76
        draw.rectangle((margin+38, bottom-12, margin+38+span*(index+progress)/max(1,count), bottom-7), fill=accent)
        font = px.font(40 if options.get('large_captions') else 32)
        draw.rounded_rectangle((margin, bottom+18, width-margin, height-27), radius=9, fill=paper)
        draw_lines(draw, font, text, (margin+22, bottom+36), width-2*margin-44, ink, 2)
    return image


def render(manifest, skill_dir):
    directory = manifest.resolve().parent
    spec = json.loads(manifest.read_text(encoding='utf-8'))
    style = spec['variant']
    if style not in LANSHU_STYLES:
        raise ValueError('蓝书讲解风格无效')
    options = render_options(spec.get('prompt', ''))
    title = display_text(spec['title'])
    cover = display_text(options.get('cover') or spec.get('cover') or title)
    px = load_engine(skill_dir)
    for filename, size in [('cover-portrait.png', (900, 1200)), ('cover-landscape.png', (1200, 900))]:
        render_frame(px, style, cover, '', 0, 1, 0, options, size, cover=True).save(directory / filename)
    voice = directory / 'narration.wav'
    with wave.open(str(voice), 'rb') as wav:
        duration = wav.getnframes() / wav.getframerate()
    if not 0.25 <= duration <= 300:
        raise ValueError('配音时长必须在 0.25 秒至 5 分钟之间')
    captions = read_caption_rows(directory / 'captions.json', duration)
    starts = [caption[0] for caption in captions]
    frames = math.ceil(duration * FPS)
    command = [
        'ffmpeg', '-y', '-nostdin', '-hide_banner', '-loglevel', 'error',
        '-f', 'rawvideo', '-pixel_format', 'rgb24', '-video_size', '1280x720',
        '-framerate', str(FPS), '-i', 'pipe:0', '-i', str(voice),
        '-c:v', 'libx264', '-preset', 'veryfast', '-pix_fmt', 'yuv420p',
        '-c:a', 'aac', '-movflags', '+faststart', str(directory / 'video.mp4'),
    ]
    with subprocess.Popen(command, stdin=subprocess.PIPE) as process:
        progress = 15
        last = None
        for frame in range(frames):
            time = frame / FPS
            index = max(0, bisect_right(starts, time) - 1)
            start, end, text = captions[index]
            phase = min(1, max(0, (time-start)/(end-start)))
            key = index, int(phase*12)
            if key != last:
                data = render_frame(px, style, title, text, index, len(captions), phase, options).tobytes()
                last = key
            process.stdin.write(data)
            next_progress = int((15 + 80 * frame / frames) // 5) * 5
            if next_progress > progress:
                progress = next_progress
                print(f'PROGRESS {progress}', flush=True)
        process.stdin.close()
        if process.wait():
            raise RuntimeError('蓝书视频编码失败')
    subprocess.run(['ffmpeg', '-v', 'error', '-xerror', '-i', str(directory / 'video.mp4'),
                    '-map', '0:v:0', '-map', '0:a:0', '-f', 'null', '-'],
                   check=True, timeout=120)
    print('PROGRESS 100', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', type=Path, required=True)
    parser.add_argument('--skill-dir', type=Path, required=True)
    args = parser.parse_args()
    render(args.manifest, args.skill_dir)
