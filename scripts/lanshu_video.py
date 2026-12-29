"""Render a Lanshu project, then make publishing covers from the actual illustration."""
import argparse
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess

if __package__:
    from .lanshu_builtin import render_builtin_lanshu
    from .lanshu_runtime import OUTRO_TAIL_SECONDS, render_lanshu, runtime_ready
    from .pyav_media import extract_frame_rgb, ffmpeg_bin, find_any_font, load_font
    from .video_schemes import render_options
    from .video_story import prepare_storyboard
    from .video_validation import verify_render
else:
    from lanshu_builtin import render_builtin_lanshu
    from lanshu_runtime import OUTRO_TAIL_SECONDS, render_lanshu, runtime_ready
    from pyav_media import extract_frame_rgb, ffmpeg_bin, find_any_font, load_font
    from video_schemes import render_options
    from video_story import prepare_storyboard
    from video_validation import verify_render


CJK_FONTS = (
    '/System/Library/Fonts/PingFang.ttc',
    '/System/Library/Fonts/STHeiti Medium.ttc',
    '/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc',
    '/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc',
    '/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc',
    '/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc',
)


def cover_font():
    configured = os.environ.get('ACQUISITION_LANSHU_FONT')
    candidates = (configured,) if configured else CJK_FONTS
    found = next((Path(path) for path in candidates if path and Path(path).is_file()), None)
    if found:
        return found
    if not configured:
        runtime_dir = os.environ.get('ACQUISITION_VIDEO_RUNTIME_DIR', '').strip()
        if not runtime_dir and os.environ.get('ACQUISITION_DATA_DIR', '').strip():
            runtime_dir = str(Path(os.environ['ACQUISITION_DATA_DIR']).expanduser().resolve() / 'video-runtime')
        if runtime_dir:
            fonts_dir = Path(runtime_dir).expanduser() / 'fonts'
            if fonts_dir.is_dir():
                for ext in ('*.otf', '*.ttf', '*.ttc'):
                    managed_font = next(iter(sorted(fonts_dir.glob(ext))), None)
                    if managed_font and managed_font.is_file():
                        return managed_font
    any_font = find_any_font(allow_download=False)
    return Path(any_font) if any_font else None


def lines_that_fit(title, font, available_width):
    rows = []
    row = ''
    for character in title:
        if row and font.getlength(row + character) > available_width:
            rows.append(row)
            row = ''
        row += character
    if row:
        rows.append(row)
    return rows


def render_covers(work, title, storyboard):
    from PIL import Image, ImageDraw, ImageFont, ImageOps

    font_path = cover_font()
    target = next((beat for beat in storyboard['beats'] if beat['kind'] not in ('opening', 'close')),
                  storyboard['beats'][0])
    cue_at = target.get('cue_at')
    if not isinstance(cue_at, (int, float)):
        cue_at = target.get('start', 0.0)
    at = min(max(0.0, float(target.get('end', 1.0)) - .01), max(float(target.get('start', 0.0)), float(cue_at)) + .35)
    ff = ffmpeg_bin()
    source = None
    if ff:
        try:
            frame = subprocess.run(
                [ff, '-v', 'error', '-nostdin', '-ss', str(max(0, at)), '-i', str(work / 'video.mp4'),
                 '-frames:v', '1', '-vf', 'crop=iw:ih*0.86:0:0', '-c:v', 'png', '-f', 'image2pipe', 'pipe:1'],
                check=True, capture_output=True, timeout=35,
            )
            source = Image.open(BytesIO(frame.stdout)).convert('RGB')
        except (OSError, subprocess.SubprocessError):
            source = None
    if source is None:
        raw_img = extract_frame_rgb(work / 'video.mp4', at_seconds=max(0.0, at))
        source = raw_img.crop((0, 0, raw_img.width, int(raw_img.height * 0.86)))
    title = ' '.join(title.split())[:72]
    for name, (width, height) in (('portrait', (900, 1200)), ('landscape', (1200, 900))):
        canvas = ImageOps.fit(source, (width, height), centering=(.57, .38))
        sz = round(width * .072)
        text_face = ImageFont.truetype(str(font_path), sz) if font_path else load_font(sz, allow_download=True)
        margin = round(width * .07)
        rows = lines_that_fit(title, text_face, width - 2 * margin)
        line_height = round(sz * 1.23)
        block = line_height * len(rows) + margin * 2
        shade = Image.new('RGBA', canvas.size)
        overlay = ImageDraw.Draw(shade)
        for y in range(max(0, height - block), height):
            fraction = (y - (height - block)) / block
            overlay.line((0, y, width, y), fill=(13, 22, 32, round(min(.94, fraction * 1.45) * 255)))
        cover = Image.alpha_composite(canvas.convert('RGBA'), shade)
        draw = ImageDraw.Draw(cover)
        y = height - margin - line_height * len(rows)
        for line in rows:
            draw.text((margin, y), line, font=text_face, fill='white', stroke_width=2, stroke_fill='#14202c', anchor='lt')
            y += line_height
        cover.convert('RGB').save(work / f'cover-{name}.png')


def mix_narration(work):
    video = work / 'video.mp4'
    mixed = work / 'video-mixed.mp4'
    ff = ffmpeg_bin() or 'ffmpeg'
    subprocess.run([
        ff, '-y', '-v', 'error', '-xerror', '-nostdin', '-i', str(video),
        '-i', str(work / 'narration.wav'), '-i', str(work / 'lanshu-project/assets/audio/sfx.wav'),
        '-filter_complex', '[1:a]asetpts=PTS-STARTPTS,apad[voice];[2:a]asetpts=PTS-STARTPTS[bed];'
        '[voice][bed]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.95:latency=1[audio]',
        '-map', '0:v:0', '-map', '[audio]', '-c:v', 'copy', '-c:a', 'aac', '-b:a', '192k',
        '-shortest', '-movflags', '+faststart', str(mixed),
    ], check=True, timeout=180)
    mixed.replace(video)


def _narration_duration(work: Path, fallback: float) -> float:
    import wave

    wav = work / 'narration.wav'
    if wav.is_file():
        try:
            with wave.open(str(wav), 'rb') as wf:
                if wf.getframerate() > 0 and wf.getnframes() > 0:
                    return wf.getnframes() / wf.getframerate()
        except Exception:
            pass
    return float(fallback)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--manifest', type=Path, required=True)
    args = parser.parse_args()
    manifest = args.manifest.resolve()
    spec = json.loads(manifest.read_text(encoding='utf-8'))
    work = manifest.parent
    storyboard = prepare_storyboard(work, spec)
    expected_duration = _narration_duration(work, storyboard['duration']) + OUTRO_TAIL_SECONDS
    generic_title = str(spec.get('generic_title') or spec.get('title') or '').strip()
    title = render_options(spec.get('prompt', '')).get('cover') or spec.get('title') or generic_title or spec.get('cover') or ''
    used_builtin = False
    if runtime_ready():
        try:
            render_lanshu(manifest)
            mix_narration(work)
            verify_render(work, 'lanshu', expected_duration, covers=False)
        except Exception as exc:
            print(f'LANSHU_HF_FALLBACK: {type(exc).__name__}: {str(exc)[:240]}', flush=True)
            for stale in ('video.mp4', 'video-mixed.mp4'):
                (work / stale).unlink(missing_ok=True)
            render_builtin_lanshu(work, spec, storyboard)
            used_builtin = True
    else:
        render_builtin_lanshu(work, spec, storyboard)
        used_builtin = True
    if not spec.get('external_covers'):
        render_covers(work, title, storyboard)
    if used_builtin or not spec.get('external_covers'):
        verify_render(work, 'lanshu', expected_duration, covers=not spec.get('external_covers'))
    print('PROGRESS 100', flush=True)


if __name__ == '__main__':
    main()
