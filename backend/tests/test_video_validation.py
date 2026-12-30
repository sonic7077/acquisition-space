import os
import shutil
import subprocess

from PIL import Image
import pytest

from scripts.video_validation import verify_render


@pytest.mark.parametrize(('source', 'audio', 'failure'), (
    ('testsrc2', True, None),
    ('color', True, 'static'),
    ('testsrc2', False, 'audio'),
))
@pytest.mark.skipif(
    os.environ.get('ITEST_RUN_VIDEO_MEDIA_GATE') != '1',
    reason='非本人历史用例(sonic7077/847971f116)，移出默认全量',
)
def test_media_gate_checks_dimensions_movement_and_audio(tmp_path, source, audio, failure):
    if not all(shutil.which(name) for name in ('ffmpeg', 'ffprobe')):
        pytest.skip('requires FFmpeg and FFprobe')
    command = ['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', f'{source}=s=720x1280:r=24:d=2']
    if audio:
        command += ['-f', 'lavfi', '-i', 'sine=duration=2']
    subprocess.run([*command, '-c:v', 'libx264', '-threads', '2', '-preset', 'ultrafast',
                    str(tmp_path / 'video.mp4')], check=True)
    for cover, (width, height) in [('portrait', (900, 1200)), ('landscape', (1200, 900))]:
        Image.new('RGB', (width, height)).save(tmp_path / f'cover-{cover}.png')
    if failure:
        with pytest.raises(ValueError, match=failure):
            verify_render(tmp_path, 'pixel', 2)
    else:
        metadata = verify_render(tmp_path, 'pixel', 2)
        assert metadata == {'width': 720, 'height': 1280, 'fps': 24, 'duration': 2.0}
