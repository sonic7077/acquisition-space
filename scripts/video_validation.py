"""Check generated media before it can enter the pending publication queue."""
from fractions import Fraction
import json
import subprocess

from PIL import Image


RENDER_FORMATS = {'pixel': (720, 1280, 24), 'lanshu': (1920, 1080, 30)}
SAMPLING_WIDTH = 64
SAMPLING_HEIGHT = 36


def cover_size(path):
    with Image.open(path, formats=('PNG',)) as image:
        size = image.size
        image.verify()
        return size


def has_visible_movement(raw_frames):
    size = SAMPLING_WIDTH * SAMPLING_HEIGHT
    frames = [raw_frames[offset:offset + size] for offset in range(0, len(raw_frames) - size + 1, size)]
    return any(sum(abs(first - second) for first, second in zip(previous, frame)) > size * .35
               for previous, frame in zip(frames, frames[1:]))


def verify_render(directory, scheme, expected_duration, *, covers=True):
    video = directory / 'video.mp4'
    raw = subprocess.run(
        ['ffprobe', '-v', 'error', '-show_entries',
         'stream=codec_type,width,height,avg_frame_rate,duration:format=duration', '-of', 'json', str(video)],
        check=True, capture_output=True, timeout=20,
    )
    info = json.loads(raw.stdout)
    clips = [stream for stream in info.get('streams', []) if stream.get('codec_type') == 'video']
    audio = [stream for stream in info.get('streams', []) if stream.get('codec_type') == 'audio']
    if len(audio) != 1 or len(clips) != 1:
        raise ValueError('expected one video and one audio stream')
    width, height, fps = RENDER_FORMATS[scheme]
    actual = clips[0]
    if (actual.get('width'), actual.get('height'), Fraction(actual.get('avg_frame_rate', '0'))) != (width, height, fps):
        raise ValueError('unexpected canvas or frame rate')
    duration = float(info['format']['duration'])
    if (not .25 <= duration
            or abs(duration - expected_duration) > .35
            or abs(float(audio[0].get('duration', duration)) - duration) > .35):
        raise ValueError('video duration differs from narration')
    if covers and any(cover_size(directory / f'cover-{name}.png') != dimensions
           for name, dimensions in (('portrait', (900, 1200)), ('landscape', (1200, 900)))):
        raise ValueError('unexpected cover dimensions')

    # Sample at least eight frames and keep reading through EOF so a damaged tail
    # fails validation even after a visibly animated frame has been found.
    sample_filter = f'fps={max(2, 8 / duration):.6f},scale={SAMPLING_WIDTH}:{SAMPLING_HEIGHT},format=gray'
    samples = subprocess.run(
        ['ffmpeg', '-v', 'error', '-xerror', '-nostdin', '-i', str(video),
         '-map', '0:v:0', '-vf', sample_filter, '-f', 'rawvideo', 'pipe:1',
         '-map', '0:a:0', '-f', 'null', '-'],
        check=True, capture_output=True, timeout=240,
    )
    if not has_visible_movement(samples.stdout):
        raise ValueError('static frames')
    return {'width': width, 'height': height, 'fps': fps, 'duration': round(duration, 2)}
