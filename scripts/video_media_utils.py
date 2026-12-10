"""Shared FFmpeg/PyAV, typography, palette, and built-in cover helpers for video compositors."""

from functools import lru_cache
import os
from pathlib import Path
import subprocess

from PIL import Image, ImageDraw, ImageFont, ImageOps

if __package__:
    from .pixel_video import wrap
    from .pyav_media import extract_frame_rgb, ffmpeg_bin, find_any_font, probe_media
else:
    from pixel_video import wrap
    from pyav_media import extract_frame_rgb, ffmpeg_bin, find_any_font, probe_media


COVER_SIZES = {'cover-portrait.png': (900, 1200), 'cover-landscape.png': (1200, 900)}
FFMPEG = ['ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error']
LOCAL_MP4 = ['-protocol_whitelist', 'file', '-f', 'mov', '-enable_drefs', '0', '-use_absolute_path', '0']
FONT_CANDIDATES = (
    '/System/Library/Fonts/Hiragino Sans GB.ttc',
    '/System/Library/Fonts/PingFang.ttc',
    '/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc',
    '/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc',
    '/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc',
    '/usr/share/fonts/truetype/wqy/wqy-microhei.ttc',
)


class CompositionError(Exception):
    pass


def ffmpeg_cmd():
    return [ffmpeg_bin() or 'ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error']


@lru_cache(maxsize=16)
def font(size):
    for path in (os.environ.get('PIXKIT_FONT'), *FONT_CANDIDATES):
        if path and Path(path).is_file():
            return ImageFont.truetype(path, size)
    found = find_any_font(allow_download=True)
    if found:
        return ImageFont.truetype(found, size)
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def probe(path):
    return probe_media(path)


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
        while lines[-1] and face.getlength(lines[-1] + '…') > width:
            lines[-1] = lines[-1][:-1]
        lines[-1] += '…'
    return lines


def write_lines(draw, text, size, bounds, *, fill, limit, anchor='lt'):
    x, y, width = bounds
    face = font(size)
    lines = rows(text, face, width, limit)
    for index, line in enumerate(lines):
        draw.text((x, y + round(index * size * 1.24)), line, font=face, fill=fill, anchor=anchor)


def square_scale(width, height):
    # Fit the source's display shape before resetting SAR, even for anamorphic service output.
    ratio = 'if(gt(sar,0),dar,iw/ih)'
    return (
        f"scale=w='max(2,trunc(min({width},{height}*{ratio})/2)*2)':"
        f"h='max(2,trunc(min({height},{width}/{ratio})/2)*2)',setsar=1"
    )


def build_covers(source, folder, title, seconds, colors):
    frame = folder / 'presenter-still.png'
    ff = ffmpeg_bin()
    still_img = None
    if ff:
        try:
            subprocess.run(
                [ff, '-nostdin', '-hide_banner', '-loglevel', 'error', '-xerror',
                 '-ss', f'{min(0.65, seconds * 0.25):.4f}', *LOCAL_MP4,
                 '-i', str(source), '-map', '0:v:0', '-frames:v', '1', '-vf', square_scale(960, 960),
                 '-threads', '2', str(frame)], check=True, timeout=40,
            )
            still_img = Image.open(frame).convert('RGB')
        except (OSError, subprocess.SubprocessError):
            still_img = None
    if still_img is None:
        still_img = extract_frame_rgb(source, at_seconds=min(0.65, seconds * 0.25))
    try:
        paper, ink, accent = colors
        for name, size in COVER_SIZES.items():
            width, height = size
            cover = Image.new('RGB', size, paper)
            draw = ImageDraw.Draw(cover)
            draw.rounded_rectangle((32, 32, width - 32, height - 32), radius=35, outline=accent, width=3)
            portrait = height > width
            draw.text((72, 85), '数字人', font=font(28), fill=accent, anchor='lt')
            draw.line((72, 136, 168, 136), fill=accent, width=5)
            position = (72, 165 if portrait else 298, width - 144 if portrait else 455)
            write_lines(draw, title, 66 if portrait else 72, position, fill=ink, limit=3)
            widget = (72, 450, width - 72, height - 70) if portrait else (565, 68, width - 67, height - 68)
            left, top, right, bottom = widget
            draw.rounded_rectangle(widget, radius=22, fill=ink)
            content = ImageOps.contain(still_img, (right - left - 12, bottom - top - 12))
            cover.paste(content, (left + (right - left - content.width) // 2, top + (bottom - top - content.height) // 2))
            cover.save(folder / name)
    finally:
        still_img.close()
