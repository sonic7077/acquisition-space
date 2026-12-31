"""Check generated media before it can enter the pending publication queue."""
from fractions import Fraction
import subprocess

from PIL import Image

if __package__:
    from .pyav_media import ffmpeg_bin, probe_media, sample_gray_frames_pyav
else:
    from pyav_media import ffmpeg_bin, probe_media, sample_gray_frames_pyav


RENDER_FORMATS = {
    'pixel': (1920, 1080, 30),
    ('pixel', '9:16'): (720, 1280, 24),
    ('pixel', '16:9'): (1920, 1080, 30),
    'lanshu': (1920, 1080, 30),
    ('lanshu', '16:9'): (1920, 1080, 30),
    'markmap': (1920, 1080, 30),
    ('markmap', '16:9'): (1920, 1080, 30),
    'flat': (1920, 1080, 30),
    ('flat', '16:9'): (1920, 1080, 30),
}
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


def verify_render(directory, scheme, expected_duration, *, covers=True, aspect_ratio=None):
    video = directory / 'video.mp4'
    info = probe_media(video)
    clips = [stream for stream in info.get('streams', []) if stream.get('codec_type') == 'video']
    audio = [stream for stream in info.get('streams', []) if stream.get('codec_type') == 'audio']
    if len(audio) != 1 or len(clips) != 1:
        raise ValueError('expected one video and one audio stream')
    width, height, fps = RENDER_FORMATS.get((scheme, aspect_ratio), RENDER_FORMATS[scheme])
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
    ff = ffmpeg_bin()
    if ff:
        sample_filter = f'fps={max(2, 8 / duration):.6f},scale={SAMPLING_WIDTH}:{SAMPLING_HEIGHT},format=gray'
        samples = subprocess.run(
            [ff, '-v', 'error', '-xerror', '-nostdin', '-i', str(video),
             '-map', '0:v:0', '-vf', sample_filter, '-f', 'rawvideo', 'pipe:1',
             '-map', '0:a:0', '-f', 'null', '-'],
            check=True, capture_output=True, timeout=240,
        )
        raw_frames = samples.stdout
    else:
        raw_frames = sample_gray_frames_pyav(video, width=SAMPLING_WIDTH, height=SAMPLING_HEIGHT, min_samples=8)
    if not has_visible_movement(raw_frames):
        raise ValueError('static frames')
    return {'width': width, 'height': height, 'fps': fps, 'duration': round(duration, 2)}
