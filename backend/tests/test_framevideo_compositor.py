import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


SCRIPT = Path(__file__).resolve().parents[2] / 'scripts/framevideo_compositor.py'


def _cli(*args, env=None):
    return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True,
                          text=True, env=env, timeout=180)


def test_status_does_not_install_missing_toolchain(tmp_path):
    runtime = tmp_path / 'runtime'
    result = _cli('status', env={**os.environ, 'FRAMEVIDEO_RUNTIME_DIR': str(runtime)})
    assert result.returncode == 1
    report = json.loads(result.stdout)
    assert report['ready'] is False
    assert report['version'] == '0.0.13'
    assert not runtime.exists()


@pytest.mark.parametrize(('aspect', 'size', 'source_size', 'source_seconds', 'audio_codec'), [
    ('9:16', (720, 1280), '180x320', 1.6, 'pcm_f32le'),
    ('16:9', (1280, 720), '320x180', 0.8, 'pcm_s16le'),
])
def test_renders_complete_presenter_frame_with_original_narration(tmp_path, aspect, size, source_size, source_seconds, audio_codec):
    runtime = Path(os.environ.get('FRAMEVIDEO_RUNTIME_DIR', Path.home() / '.local/share/acquisition-space/framevideo'))
    if not (runtime / 'toolchain/node_modules/@framevideo/cli/package.json').is_file():
        pytest.skip('此渲染验证需要已安装的 FrameVideo CLI')
    from PIL import Image

    readiness = _cli('status')
    assert readiness.returncode == 0, (readiness.stdout, readiness.stderr)
    assert shutil.which('ffmpeg') and shutil.which('ffprobe')
    (tmp_path / 'job.json').write_text(json.dumps({
        'title': '测试数字人口播', 'body': '这是一段测试音频。', 'aspect_ratio': aspect,
        'prompt': '封面标题：测试封面',
    }, ensure_ascii=False), encoding='utf-8')
    (tmp_path / 'captions.json').write_text(json.dumps([[0.2, 0.6, '这是一段测试音频。'], [0.6, 1.2, '下一句字幕。']],
                                                        ensure_ascii=False), encoding='utf-8')
    # Give the provider footage corner marks and its own unrelated audio. The movie
    # must preserve the image marks and use the separate wav as its sole audio.
    subprocess.run([
        'ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', f'color=c=red:s={source_size}:d={source_seconds}',
        '-f', 'lavfi', '-i', f'sine=frequency=800:duration={source_seconds}',
        '-vf', 'drawbox=x=0:y=0:w=20:h=20:color=green:t=fill,drawbox=x=iw-20:y=ih-20:w=20:h=20:color=blue:t=fill',
        '-c:v', 'libx264', '-c:a', 'aac', str(tmp_path / 'presenter-source.mp4'),
    ], check=True, timeout=20)
    narration_duration = 1.2
    subprocess.run([
        'ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', f'sine=frequency=440:duration={narration_duration}',
        '-ar', '16000', '-c:a', audio_codec, str(tmp_path / 'narration.wav'),
    ], check=True, timeout=20)
    narration_before = (tmp_path / 'narration.wav').read_bytes()
    result = _cli('render', '--job-dir', str(tmp_path))
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert (tmp_path / 'narration.wav').read_bytes() == narration_before
    video = tmp_path / 'video.mp4'
    report = json.loads(subprocess.check_output([
        'ffprobe', '-v', 'error', '-show_streams', '-show_format', '-of', 'json', str(video),
    ], timeout=10))
    image, audio = report['streams']
    assert (image['codec_name'], image['width'], image['height']) == ('h264', *size)
    assert (audio['codec_name'], audio['sample_rate'], audio['channels']) == ('aac', '16000', 1)
    assert abs(float(report['format']['duration']) - narration_duration) < 0.08
    assert abs(float(audio['duration']) - narration_duration) < 0.01
    raw_audio = subprocess.check_output([
        'ffmpeg', '-v', 'error', '-i', str(video), '-vn', '-f', 's16le', 'pipe:1',
    ], timeout=10)
    waveform = [int.from_bytes(raw_audio[i:i + 2], 'little', signed=True) for i in range(3200, 32000, 2)]
    positive_crossings = sum(a <= 0 < b for a, b in zip(waveform, waveform[1:]))
    assert 380 <= positive_crossings <= 410

    frame = tmp_path / 'last-frame.png'
    subprocess.run([
        'ffmpeg', '-v', 'error', '-ss', '1.08', '-i', str(video), '-frames:v', '1', str(frame),
    ], check=True, timeout=10)
    with Image.open(frame) as still:
        colors = still.convert('RGB').getcolors(still.width * still.height)
        assert any(count > 50 and g > 75 and r < 40 and b < 40 for count, (r, g, b) in colors)
        assert any(count > 50 and b > 160 and r < 40 and g < 40 for count, (r, g, b) in colors)
    for filename, dimensions in (('cover-portrait.png', (900, 1200)), ('cover-landscape.png', (1200, 900))):
        with Image.open(tmp_path / filename) as cover:
            assert cover.size == dimensions and cover.format == 'PNG'
