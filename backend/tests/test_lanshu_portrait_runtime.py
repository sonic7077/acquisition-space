"""Test the local engine gateway's readiness and input boundaries."""

from importlib import import_module
from importlib.util import find_spec
from hashlib import sha256
from pathlib import Path
import shutil
import subprocess
import wave

import pytest
from PIL import Image


@pytest.fixture
def runtime():
    module = 'scripts.lanshu_portrait_runtime'
    assert find_spec(module), 'local portrait runtime is missing'
    return import_module(module)


def wave_file(path, seconds):
    with wave.open(str(path), 'wb') as audio:
        audio.setparams((1, 2, 8_000, 0, 'NONE', 'not compressed'))
        audio.writeframes(b'\0' * 16_000 * seconds)


def test_ready_needs_success_marker_local_engine_and_weights(runtime, tmp_path, monkeypatch):
    monkeypatch.setattr(runtime, 'runtime_dir', lambda: tmp_path)
    monkeypatch.setattr(runtime.shutil, 'which', lambda _: '/tmp/native-tool')
    assert not runtime.ready()
    for file in runtime.RUNTIME_FILES:
        path = tmp_path / file
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(b'installed')
    (tmp_path / 'venv/bin/python').chmod(0o700)
    assert not runtime.ready()
    (tmp_path / '.ready').write_text(runtime.ENGINE_REVISION)
    assert runtime.ready()
    (tmp_path / runtime.RUNTIME_FILES[-1]).unlink()
    assert not runtime.ready()


def test_rejects_bad_image_and_excess_narration_before_model_inference(runtime, tmp_path, monkeypatch):
    monkeypatch.setattr(runtime, 'ready', lambda: True)
    monkeypatch.setattr(runtime, '_infer', lambda *args: pytest.fail('unexpected inference'))
    source, narration, output = [tmp_path / n for n in ('portrait.png', 'narration.wav', 'presenter.mp4')]
    source.write_bytes(b'not actually an image')
    wave_file(narration, 1)
    with pytest.raises(runtime.PortraitRuntimeError, match='肖像'):
        runtime.render(source, narration, output)
    Image.new('RGB', (200, 200), 'blue').save(source)
    wave_file(narration, runtime.MAX_NARRATION_SECONDS + 1)
    with pytest.raises(runtime.PortraitRuntimeError, match='60 秒'):
        runtime.render(source, narration, output)
    assert not output.exists()


def test_local_sample_cannot_report_success_without_a_rendered_movie(runtime, tmp_path, monkeypatch):
    monkeypatch.setattr(runtime, 'ready', lambda: True)
    monkeypatch.setattr(runtime, '_infer', lambda *args: Path('/no-rendered-movie.mp4'))
    source, narration, output = [tmp_path / n for n in ('portrait.png', 'narration.wav', 'presenter.mp4')]
    Image.new('RGB', (200, 200), 'blue').save(source)
    wave_file(narration, 1)
    with pytest.raises(runtime.PortraitRuntimeError, match='数字人人物片段'):
        runtime.render(source, narration, output)
    assert not output.exists()


@pytest.mark.skipif(shutil.which('ffmpeg') is None, reason='ffmpeg is required for video fixtures')
def test_installation_probe_requires_moving_video(runtime, tmp_path):
    static, moving = tmp_path / 'static.mp4', tmp_path / 'moving.mp4'
    for source, target in [('color=size=128x128', static), ('testsrc2=size=128x128', moving)]:
        subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', source, '-t', '1', '-c:v', 'libx264', str(target)], check=True)
    assert getattr(runtime, '_video_has_motion', None), 'pilot motion check is missing'
    assert not runtime._video_has_motion(static)
    assert runtime._video_has_motion(moving)


def test_installer_resumes_official_ranges_and_checks_final_digest(tmp_path, monkeypatch):
    module = 'scripts.setup_lanshu_portrait_runtime'
    assert find_spec(module), 'local portrait setup is missing'
    setup = import_module(module)
    payload = b'0123456789'
    asset = setup.ModelAsset('weights/model.bin', 'https://example.test/model.bin', len(payload), sha256(payload).hexdigest())
    partial = tmp_path / 'downloads/model.bin.000000000.tmp'
    partial.parent.mkdir()
    partial.write_bytes(payload[:4])
    calls = []

    def official_range(url, start, end, total, output):
        calls.append((url, start, end, total))
        output.write_bytes(payload[start:end + 1])
        return True

    monkeypatch.setattr(setup, '_fetch_range', official_range)
    setup.download_asset(tmp_path, asset)
    assert calls == [(asset.url, 4, 9, 10)]
    assert (tmp_path / asset.path).read_bytes() == payload
    assert not partial.exists()

    target = tmp_path / asset.path
    target.write_bytes(b'0' * len(payload))
    bad_asset = setup.ModelAsset(asset.path, asset.url, asset.size, 'a' * 64)
    with pytest.raises(RuntimeError, match='SHA-256'):
        setup.download_asset(tmp_path, bad_asset)
    assert target.read_bytes() == b'0' * len(payload)
