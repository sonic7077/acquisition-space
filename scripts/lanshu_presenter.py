"""Compose a Lanshu presenter delivery using the approved narration as its clock."""

import argparse
from functools import lru_cache
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import wave

from PIL import Image, ImageDraw, ImageFont, ImageOps

if __package__:
    from .pixel_video import display_text, read_caption_rows, wrap
    from .video_schemes import render_options
else:
    from pixel_video import display_text, read_caption_rows, wrap
    from video_schemes import render_options


SIZE = (1080, 1920)
FPS = 30
COVER_SIZES = {'cover-portrait.png': (900, 1200), 'cover-landscape.png': (1200, 900)}
FFMPEG = ['ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error']
LOCAL_MP4 = ['-protocol_whitelist', 'file', '-f', 'mov', '-enable_drefs', '0', '-use_absolute_path', '0']
NUMBER = re.compile(r'\d+(?:[.,]\d+)?(?:[%％]|万|元|年|岁|天|项|倍)?')
PHRASE_END = re.compile(r'[，。；！？、：,.;!?:\n]')
FONT_CANDIDATES = (
    '/System/Library/Fonts/Hiragino Sans GB.ttc',
    '/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc',
    '/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc',
    '/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc',
)


class CompositionError(Exception):
    pass


@lru_cache(maxsize=16)
def font(size):
    for path in (os.environ.get('ACQUISITION_PRESENTER_FONT'), os.environ.get('PIXKIT_FONT'), *FONT_CANDIDATES):
        if path and Path(path).is_file():
            return ImageFont.truetype(path, size)
    raise CompositionError('缺少数字人口播所需的中文字体')


def probe(path):
    result = subprocess.run(
        ['ffprobe', '-v', 'error', *LOCAL_MP4, '-show_streams', '-show_format', '-of', 'json', str(path)],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=25,
    )
    return json.loads(result.stdout)


def duration_of(narration):
    with wave.open(str(narration), 'rb') as audio:
        seconds = audio.getnframes() / audio.getframerate()
    if not 0.25 <= seconds <= 300:
        raise CompositionError('配音时长必须在 0.25 秒至 5 分钟之间')
    return seconds


def validate_source(source, seconds):
    if not source.is_file() or not 0 < source.stat().st_size <= 100 * 1024**2:
        raise CompositionError('无法读取本机生成的人物画面文件')
    report = probe(source)
    video = [stream for stream in report['streams'] if stream['codec_type'] == 'video']
    if len(video) != 1 or video[0].get('disposition', {}).get('attached_pic'):
        raise CompositionError('本机模型未生成可合成的单路视频画面')
    if not (64 <= video[0]['width'] <= 4096 and 64 <= video[0]['height'] <= 4096):
        raise CompositionError('人物画面的分辨率不受支持')
    try:
        length = float(video[0].get('duration', report['format'].get('duration')))
    except (TypeError, ValueError):
        length = math.nan
    # Fractions of a second are normal at container boundaries. Do not add a long freeze over spoken words.
    if not math.isfinite(length) or not -0.25 <= length - seconds <= 0.75:
        raise CompositionError('数字人画面时长与配音不一致，请重新生成并检查本机模型')


def palette(tone):
    if tone == 'cool':
        return '#eaf1ef', '#183a3d', '#2b7668'
    if tone == 'warm':
        return '#f5e6d0', '#352c26', '#b4482b'
    return '#f5efe7', '#292623', '#a83f36'


def rows(text, face, width, limit):
    lines = list(wrap((text,), face, width))
    if len(lines) > limit:
        lines = lines[:limit]
        while face.getlength(lines[-1] + '…') > width:
            lines[-1] = lines[-1][:-1]
        lines[-1] += '…'
    return lines


def write_lines(draw, text, size, bounds, *, fill, limit, anchor='lt'):
    x, y, width = bounds
    face = font(size)
    lines = rows(text, face, width, limit)
    for index, line in enumerate(lines):
        draw.text((x, y + round(index * size * 1.24)), line, font=face, fill=fill, anchor=anchor)


def keyword(text, title, requested):
    if requested and requested in text:
        return requested
    if number := NUMBER.search(text):
        return number[0]
    for term in PHRASE_END.split(title):
        if 2 <= len(term) <= 12 and term in text:
            return term
    return next((phrase.strip()[:12] for phrase in PHRASE_END.split(text) if len(phrase.strip()) >= 2), '')


def emphasis_events(captions, title, requested, intro_end):
    candidates = [(max(intro_end, start), end, keyword(text, title, requested)) for start, end, text in captions]
    candidates = [(start, end, word) for start, end, word in candidates if end - start >= 0.42 and word]
    chosen = []
    if requested:
        match = next((cue for cue in candidates if cue[2] == requested), None)
        if match:
            chosen.append(match)
    # Spread callouts across the explanation and keep a spoken term visible for at most 2.4 seconds.
    for _, index in sorted((not NUMBER.search(cue[2]), index) for index, cue in enumerate(candidates)):
        cue = candidates[index]
        if all(abs(cue[0] - used[0]) >= 4.0 and cue[2] != used[2] for used in chosen):
            chosen.append(cue)
            if len(chosen) >= 4:
                break
    return [(start, min(end, start + 2.4), word, index) for index, (start, end, word) in enumerate(sorted(chosen))]


def overlay(path, title, caption, callout, intro, colors, large):
    paper, ink, accent = colors
    graphics = Image.new('RGBA', SIZE)
    draw = ImageDraw.Draw(graphics)
    draw.rounded_rectangle((63, 50, 89, 76), radius=7, fill=accent)
    draw.text((108, 49), '数字人口播', font=font(24), fill=accent, anchor='lt')
    if intro:
        write_lines(draw, title, 54, (64, 100, 952), fill=ink, limit=2)
    elif callout:
        word, index = callout
        face = font(47)
        first = rows(word, face, 860, 1)[0]
        width = round(face.getlength(first)) + 58
        if index % 2:
            draw.rounded_rectangle((63, 100, 63 + width, 180), radius=18, fill=accent)
            draw.text((92, 114), first, font=face, fill=paper, anchor='lt')
        else:
            draw.line((68, 175, 54 + width, 175), fill=accent, width=8)
            draw.text((70, 112), first, font=face, fill=ink, anchor='lt')
    if caption:
        draw.rounded_rectangle((49, 1673, 1031, 1823), radius=24, fill='#fffaf2')
        draw.rounded_rectangle((73, 1697, 80, 1801), radius=3, fill=accent)
        size = 50 if large else 43
        while size > 28 and len(list(wrap((caption,), font(size), 887))) > 2:
            size -= 2
        write_lines(draw, caption, size, (102, 1694, 887), fill=ink, limit=2)
    graphics.save(path, compress_level=1)


def overlay_track(folder, seconds, title, captions, options, colors):
    # Reserve the graphic bands above and below the presenter window. Frame snapping makes each cue deterministic.
    intro_end = min(seconds, 1.8, max(0.55, seconds * 0.19))
    callouts = emphasis_events(captions, title, options.get('emphasis'), intro_end)
    events = {0, math.ceil(seconds * FPS)}
    for time in [intro_end, *(time for start, end, _ in captions for time in (start, end)),
                 *(time for start, end, _, _ in callouts for time in (start, end))]:
        events.add(round(time * FPS))
    numbered = sorted(events)
    lines = ['ffconcat version 1.0']
    for index, (start, end) in enumerate(zip(numbered, numbered[1:])):
        time = (start + 0.5) / FPS
        caption = next((text for a, b, text in captions if a <= time < b), '')
        callout = next(((word, i) for a, b, word, i in callouts if a <= time < b), None)
        name = f'card-{index}.png'
        overlay(folder / name, title, caption, callout, time < intro_end, colors, options.get('large_captions'))
        lines.extend([f'file {name}', f'option framerate {FPS}', f'duration {(end - start) / FPS:.7f}'])
    # concat needs an ending packet to give the last still its full interval.
    lines.extend([f'file {name}', f'option framerate {FPS}'])
    (folder / 'captions.ffconcat').write_text('\n'.join(lines) + '\n', encoding='ascii')


def square_scale(width, height):
    # Fit the source's display shape before resetting SAR, even for anamorphic service output.
    ratio = 'if(gt(sar,0),dar,iw/ih)'
    return (
        f"scale=w='max(2,trunc(min({width},{height}*{ratio})/2)*2)':"
        f"h='max(2,trunc(min({height},{width}/{ratio})/2)*2)',setsar=1"
    )


def encode(source, narration, folder, seconds, paper):
    color = '0x' + paper[1:]
    graph = (
        '[0:v:0]setpts=PTS-STARTPTS,fps=30,tpad=stop_mode=clone:stop_duration=0.3,'
        f'{square_scale(1080, 1390)},'
        f'pad=1080:1920:(ow-iw)/2:240+(1390-ih)/2:color={color}[presenter];'
        '[2:v:0]fps=30,format=rgba[graphics];[presenter][graphics]overlay=eof_action=repeat[v]'
    )
    command = [*FFMPEG, '-xerror', '-protocol_whitelist', 'file', '-filter_complex_threads', '2',
               *LOCAL_MP4, '-threads', '2', '-i', str(source), '-protocol_whitelist', 'file', '-f', 'wav',
               '-i', str(narration), '-protocol_whitelist', 'file', '-f', 'concat', '-safe', '0',
               '-i', 'captions.ffconcat', '-filter_complex', graph, '-map', '[v]', '-map', '1:a:0',
               '-t', f'{seconds:.6f}', '-c:v', 'libx264', '-threads', '4', '-preset', 'veryfast',
               '-crf', '21', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-b:a', '128k',
               '-movflags', '+faststart', '-progress', 'pipe:1', '-nostats', 'video.mp4']
    with subprocess.Popen(command, cwd=folder, stdout=subprocess.PIPE, text=True, encoding='ascii') as process:
        previous = 25
        for line in process.stdout:
            key, _, value = line.strip().partition('=')
            if key == 'out_time_us' and value.lstrip('-').isdigit():
                progress = min(85, 25 + int(float(value) * 60 / (seconds * 1_000_000)))
                if progress >= previous + 5:
                    print(f'PROGRESS {progress}', flush=True)
                    previous = progress
        if process.wait():
            raise CompositionError('无法合成数字人口播画面和字幕')


def build_covers(source, folder, title, seconds, colors):
    frame = folder / 'presenter-still.png'
    subprocess.run(
        [*FFMPEG, '-xerror', '-ss', f'{min(0.65, seconds * 0.25):.4f}', *LOCAL_MP4,
         '-i', str(source), '-map', '0:v:0', '-frames:v', '1', '-vf', square_scale(960, 960),
         '-threads', '2', str(frame)], check=True, timeout=40,
    )
    paper, ink, accent = colors
    with Image.open(frame) as still:
        for name, size in COVER_SIZES.items():
            width, height = size
            cover = Image.new('RGB', size, paper)
            draw = ImageDraw.Draw(cover)
            draw.rounded_rectangle((32, 32, width - 32, height - 32), radius=35, outline=accent, width=3)
            portrait = height > width
            draw.text((72, 85), '数字人口播', font=font(28), fill=accent, anchor='lt')
            draw.line((72, 136, 168, 136), fill=accent, width=5)
            position = (72, 165 if portrait else 298, width - 144 if portrait else 455)
            write_lines(draw, title, 66 if portrait else 72, position, fill=ink, limit=3)
            widget = (72, 450, width - 72, height - 70) if portrait else (565, 68, width - 67, height - 68)
            left, top, right, bottom = widget
            draw.rounded_rectangle(widget, radius=22, fill=ink)
            content = ImageOps.contain(still.convert('RGB'), (right - left - 12, bottom - top - 12))
            cover.paste(content, (left + (right - left - content.width) // 2, top + (bottom - top - content.height) // 2))
            cover.save(folder / name)


def verify(movie, seconds):
    report = probe(movie)
    video = [stream for stream in report['streams'] if stream['codec_type'] == 'video']
    audio = [stream for stream in report['streams'] if stream['codec_type'] == 'audio']
    if (len(video) != 1 or len(audio) != 1 or (video[0]['width'], video[0]['height']) != SIZE
            or abs(float(report['format']['duration']) - seconds) > 2 / FPS):
        raise CompositionError('数字人视频的画幅、音轨或时长未通过校验')
    if movie.stat().st_size > 100 * 1024**2:
        raise CompositionError('数字人视频超过 100 MB')
    subprocess.run([*FFMPEG, '-xerror', *LOCAL_MP4, '-threads', '2', '-i', str(movie), '-map', '0:v:0', '-map', '0:a:0',
                    '-f', 'null', '-'], check=True, timeout=180)


def render(manifest):
    directory = manifest.resolve().parent
    spec = json.loads(manifest.read_text(encoding='utf-8'))
    title = display_text(spec['title'])
    options = render_options(spec.get('prompt', ''))
    colors = palette(options.get('tone'))
    cover = display_text(options.get('cover') or spec.get('cover') or title)
    source, narration = directory / 'presenter-source.mp4', directory / 'narration.wav'
    seconds = duration_of(narration)
    validate_source(source, seconds)
    captions = read_caption_rows(directory / 'captions.json', seconds)
    print('PROGRESS 8', flush=True)
    with TemporaryDirectory(prefix='.presenter-composite-', dir=directory) as scratch:
        folder = Path(scratch)
        overlay_track(folder, seconds, title, captions, options, colors)
        print('PROGRESS 25', flush=True)
        encode(source, narration, folder, seconds, colors[0])
        verify(folder / 'video.mp4', seconds)
        output_covers = () if spec.get('external_covers') else tuple(COVER_SIZES)
        if output_covers:
            build_covers(source, folder, cover, seconds, colors)
        for name in ('video.mp4', *output_covers):
            (folder / name).replace(directory / name)
    print('PROGRESS 100', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', type=Path, required=True)
    try:
        render(parser.parse_args().manifest)
    except CompositionError as error:
        sys.exit(str(error))
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        sys.exit(f'数字人口播成片校验失败（{type(error).__name__}）')
