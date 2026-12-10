import shutil
import subprocess
import sys

import pytest

from backend.app import pixel_media
from backend.tests.test_pixel_media import short_draft
from backend.tests.test_writer_profiles import env
from scripts.lanshu_video import mix_narration


@pytest.mark.skipif(not shutil.which('ffmpeg'), reason='ffmpeg is required')
def test_lanshu_mix_puts_narration_at_the_start_even_if_rendered_audio_is_silent(tmp_path):
    audio_dir = tmp_path / 'lanshu-project' / 'assets' / 'audio'
    audio_dir.mkdir(parents=True)
    ffmpeg = ['ffmpeg', '-v', 'error', '-nostdin']
    subprocess.run([*ffmpeg, '-f', 'lavfi', '-i', 'color=size=160x90:duration=2',
                    '-f', 'lavfi', '-i', 'anullsrc', '-shortest', '-c:v', 'libx264',
                    str(tmp_path / 'video.mp4')], check=True, timeout=20)
    subprocess.run([*ffmpeg, '-f', 'lavfi', '-i', 'sine=frequency=450:duration=1.25',
                    str(tmp_path / 'narration.wav')], check=True, timeout=20)
    subprocess.run([*ffmpeg, '-f', 'lavfi', '-i', 'anullsrc', '-t', '1.25',
                    str(audio_dir / 'sfx.wav')], check=True, timeout=20)

    mix_narration(tmp_path)
    output = subprocess.check_output([*ffmpeg, '-i', str(tmp_path / 'video.mp4'),
                                      '-vn', '-t', '0.25', '-f', 's16le', 'pipe:1'], timeout=20)
    assert any(output)


def test_lanshu_uses_full_render_entrypoint(tmp_path, monkeypatch):
    commands = []
    monkeypatch.setattr(pixel_media, 'generate_minimax_narration', lambda *a, **kw: 1.0)
    monkeypatch.setattr(pixel_media, 'run_command', lambda command, *_a, **_kw: commands.append(command))
    monkeypatch.setattr(pixel_media, 'render_python', lambda: '/pixel-python')

    pixel_media.generate(tmp_path, {'scheme': 'lanshu', 'variant': 'notebook'}, lambda *_: None)

    assert commands == [[sys.executable, str(pixel_media.ROOT / 'scripts/lanshu_video.py'),
                         '--manifest', str(tmp_path / 'job.json')]]


def test_unavailable_full_runtime_blocks_lanshu_but_keeps_pixel_available(env, monkeypatch):
    _, client, ip, _ = env
    monkeypatch.setenv('ACQUISITION_LANSHU_RUNTIME', '/missing/lanshu')
    monkeypatch.setattr(pixel_media, 'render_ready', lambda: True)
    assert client.put('/api/settings', json={
        'pixel_media': {'enabled': True},
        'minimax_tts': {'enabled': True, 'api_key': 'sk-lanshu-test'},
    }).is_success
    draft = short_draft(client, ip)
    form = {'draft_id': draft['id'], 'version': draft['version'], 'voice': 'female'}
    path = '/api/assets/pixel'
    schemes = {item['id']: item['variants'] for item in client.get(path + '/config').json()['schemes']}
    assert all(variant['available'] is False for variant in schemes['lanshu'])
    assert all(variant.get('available', True) for variant in schemes['pixel'])
    rejected = client.post(path, data={**form, 'scheme': 'lanshu', 'variant': 'notebook'})
    assert rejected.status_code == 409 and 'HyperFrames' in rejected.json()['detail']
    assert client.post(path, data=form).status_code == 202


def test_lanshu_only_runtime_is_enough_to_queue_full_render(env, monkeypatch):
    _, client, ip, _ = env
    monkeypatch.setattr(pixel_media, 'render_ready', lambda: False)
    monkeypatch.setattr(pixel_media, 'lanshu_runtime_ready', lambda: True)
    assert client.put('/api/settings', json={
        'pixel_media': {'enabled': True},
        'minimax_tts': {'enabled': True, 'api_key': 'sk-lanshu-test'},
    }).is_success
    draft = short_draft(client, ip)
    form = {'draft_id': draft['id'], 'version': draft['version'], 'voice': 'female'}
    path = '/api/assets/pixel'
    config = client.get(path + '/config').json()
    assert config['enabled']
    schemes = {item['id']: item['variants'] for item in config['schemes']}
    assert all(variant['available'] is False for variant in schemes['pixel'])
    assert sum(variant['available'] for variant in schemes['lanshu']) == 12
    assert client.post(path, data={**form, 'scheme': 'lanshu', 'variant': 'notebook'}).status_code == 202
