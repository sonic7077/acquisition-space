import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


SCRIPT = Path(__file__).resolve().parents[2] / 'scripts' / 'lanshu_presenter.py'


@pytest.fixture
def renderer():
    if not all(shutil.which(name) for name in ('ffmpeg', 'ffprobe')):
        pytest.skip('FFmpeg is required for video composition')
    return sys.executable


def assemble_inputs(tmp_path, clip_seconds):
    manifest = tmp_path / 'job.json'
    manifest.write_text(json.dumps({
        'title': '读懂保单', 'body': '先核对保障责任。再核对免赔额。', 'cover': '保单怎么读',
        'prompt': '大字幕；重点：免赔额',
    }, ensure_ascii=False), encoding='utf-8')
    (tmp_path / 'captions.json').write_text(
        json.dumps([[0, 1.0, '先核对保障责任。'], [1.1, 2.6, '再核对免赔额。']], ensure_ascii=False), encoding='utf-8'
    )
    subprocess.run([
        'ffmpeg', '-nostdin', '-v', 'error', '-f', 'lavfi', '-i', f'testsrc2=size=360x200:rate=30:duration={clip_seconds}',
        '-f', 'lavfi', '-i', f'sine=frequency=900:duration={clip_seconds}', '-c:v', 'libx264',
        '-vf', 'setsar=2/1', '-pix_fmt', 'yuv420p', '-c:a', 'aac', str(tmp_path / 'presenter-source.mp4'),
    ], check=True, timeout=20)
    subprocess.run([
        'ffmpeg', '-nostdin', '-v', 'error', '-f', 'lavfi', '-i', 'sine=frequency=400:duration=2.6',
        '-ar', '16000', '-ac', '1', str(tmp_path / 'narration.wav'),
    ], check=True, timeout=20)
    return manifest


def compose(renderer, manifest):
    return subprocess.run([renderer, str(SCRIPT), '--manifest', str(manifest)], capture_output=True, text=True, timeout=90)


def sample(movie, time, x, y):
    return tuple(subprocess.check_output([
        'ffmpeg', '-v', 'error', '-ss', str(time), '-i', str(movie), '-vf', f'crop=2:2:{x}:{y}',
        '-frames:v', '1', '-pix_fmt', 'rgb24', '-f', 'rawvideo', 'pipe:1',
    ], timeout=10)[:3])


def test_composes_presenter_video_with_locked_audio_and_two_cover_ratios(tmp_path, renderer):
    result = compose(renderer, assemble_inputs(tmp_path, 2.62))
    assert result.returncode == 0, result.stderr
    assert 'PROGRESS 100' in result.stdout
    movie = tmp_path / 'video.mp4'
    probe = json.loads(subprocess.check_output([
        'ffprobe', '-v', 'error', '-show_streams', '-show_format', '-of', 'json', str(movie),
    ], text=True, timeout=10))
    video, audio = probe['streams']
    assert (video['codec_name'], video['width'], video['height'], video['r_frame_rate']) == ('h264', 1080, 1920, '30/1')
    assert audio['codec_name'] == 'aac'
    assert abs(float(probe['format']['duration']) - 2.6) < 0.075
    assert video['sample_aspect_ratio'] == '1:1'
    # The 360×200 input has 2:1 pixels, so its displayed picture is only 300 px tall at 1080 px wide.
    paper = (245, 239, 231)
    matte = sample(movie, 0.3, 540, 650)
    assert all(abs(value - expected) < 5 for value, expected in zip(matte, paper))
    # The caption panel is absent in the scheduled silence between the two known cues.
    assert sample(movie, 0.3, 62, 1730) != sample(movie, 1.05, 62, 1730)

    # The supplied vendor clip has its own 900 Hz tone. Only the 400 Hz approved narration should be audible.
    pcm = subprocess.check_output([
        'ffmpeg', '-v', 'error', '-i', str(movie), '-map', '0:a:0', '-ac', '1', '-ar', '16000', '-f', 's16le', 'pipe:1',
    ], timeout=10)
    import struct
    samples = struct.unpack(f'<{len(pcm) // 2}h', pcm)
    window = samples[8000:24000]
    assert 790 <= sum(a <= 0 < b or b <= 0 < a for a, b in zip(window, window[1:])) <= 810

    subprocess.run([renderer, '-c', '''
from PIL import Image
from pathlib import Path
from sys import argv
for name, size in [('cover-portrait.png', (900, 1200)), ('cover-landscape.png', (1200, 900))]:
    with Image.open(Path(argv[1]) / name) as image:
        assert image.format == 'PNG' and image.size == size
        assert len(image.resize((20, 20)).getcolors(400)) > 25
''', str(tmp_path)], check=True, timeout=10)


def test_rejects_presenter_footage_that_cannot_follow_locked_audio(tmp_path, renderer):
    result = compose(renderer, assemble_inputs(tmp_path, 0.75))
    assert result.returncode != 0
    assert '数字人画面时长与配音不一致' in result.stderr
    assert not (tmp_path / 'video.mp4').exists()
