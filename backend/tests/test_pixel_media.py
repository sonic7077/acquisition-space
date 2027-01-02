import json
import sys
import wave

from fastapi.testclient import TestClient
import pytest

from backend.app.db import Record
from backend.tests.test_writer_profiles import env


@pytest.mark.parametrize('supplied_text', ['', '手工参考转写。'])
def test_qwen_transcribes_the_prepared_reference_only_when_needed(tmp_path, monkeypatch, supplied_text):
    from backend.app import pixel_media
    from backend.app.integrations import transcript

    reference = tmp_path / 'reference.wav'
    with wave.open(str(reference), 'wb') as audio:
        audio.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
        audio.writeframes(b'\x00\x10' * 32000)
    transcribed = []

    def local_asr(spec, path, folder, progress, *, language):
        assert language == 'zh'
        transcribed.append(path.read_bytes())
        assert folder.parent == tmp_path
        return '本地参考转写。'

    monkeypatch.setattr(transcript, 'local_whisper', lambda: ('whisper', 'base.pt'))
    monkeypatch.setattr(transcript, 'transcribe_locally', local_asr)

    def run(_command, work, *_, **_kwargs):
        job = json.loads((work / 'job.json').read_text())
        with wave.open(job['reference_audio'], 'rb') as prepared:
            assert prepared.getframerate() == 24000
        assert job['reference_text'] == (supplied_text or '本地参考转写。')
        expected = [] if supplied_text else [(work / 'voice-reference.wav').read_bytes()]
        assert transcribed == expected

    monkeypatch.setattr(pixel_media, 'run_command', run)
    pixel_media.generate_narration(tmp_path, {
        'voice': 'clone', 'clone_engine': 'qwen', 'reference_audio': str(reference),
        'reference_text': supplied_text,
    })


def test_qwen_reports_missing_local_asr_before_synthesis(tmp_path, monkeypatch):
    from backend.app import pixel_media
    from backend.app.integrations import transcript

    monkeypatch.setattr(transcript, 'local_whisper', lambda: None)
    with pytest.raises(pixel_media.RenderError, match='本机 Whisper'):
        pixel_media.generate_narration(tmp_path, {'voice': 'clone', 'clone_engine': 'qwen'})
    assert not (tmp_path / 'job.json').exists()


def test_narration_timeout_shows_ffmpeg_error(tmp_path, monkeypatch):
    from backend.app import pixel_media
    from scripts.pixel_narration import TEMPO_TIMEOUT_EXIT

    run_command = pixel_media.run_command

    def timed_out(_command, work, timeout, error, **kwargs):
        run_command([sys.executable, '-c', f'raise SystemExit({TEMPO_TIMEOUT_EXIT})'],
                    work, timeout, error, **kwargs)

    monkeypatch.setattr(pixel_media, 'run_command', timed_out)
    with pytest.raises(pixel_media.RenderError, match='FFmpeg 调整语速超时'):
        pixel_media.generate_narration(tmp_path, {'voice': 'male'})


def test_style_demos_are_available_by_scheme_and_support_streaming(env, monkeypatch):
    from backend.app import pixel_media

    app, client, _, users = env

    class ConcurrentFileResponse(pixel_media.FileResponse):
        async def __call__(self, scope, receive, send):
            # A paused video stream must not keep the worker from taking SQLite's write lock.
            with app.state.Session() as db:
                db.connection().exec_driver_sql('PRAGMA busy_timeout=0')
                db.connection().exec_driver_sql('BEGIN IMMEDIATE')
            await super().__call__(scope, receive, send)

    monkeypatch.setattr(pixel_media, 'FileResponse', ConcurrentFileResponse)
    folder = app.state.data_dir / 'video-style-demos'
    examples = {('pixel', 'arcade'): b'pixel demo', ('lanshu', 'drafting'): b'drafting demo'}
    for (scheme, variant), content in examples.items():
        path = folder / scheme / f'{variant}.mp4'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    (folder / 'lanshu/presenter.mp4').write_bytes(b'unavailable style')

    config = client.get('/api/assets/pixel/config').json()
    demo_urls = {(scheme['id'], variant['id']): variant['demo_url']
                 for scheme in config['schemes'] for variant in scheme['variants'] if 'demo_url' in variant}
    assert demo_urls.keys() == examples.keys()
    for key, url in demo_urls.items():
        response = client.get(url, headers={'Range': 'bytes=0-3'})
        assert response.status_code == 206
        assert response.headers['content-type'] == 'video/mp4'
        assert response.content == examples[key][:4]
        assert TestClient(app).get(url).status_code == 401
    prefix = '/api/assets/pixel/demos'
    for route in ('pixel/drafting', 'pixel/console', 'lanshu/presenter'):
        assert client.get(f'{prefix}/{route}').status_code == 404
    assert client.put('/api/users/role-permissions/member', json={'enabled': ['ops-tasks']}).is_success
    assert users['member'].get(demo_urls['pixel', 'arcade']).status_code == 403


UNIFIED_AUDIO_SETTINGS = {'enabled': True, 'api_key': 'sk-test-audio', 'voice_id': 'mm_default', 'voice_name': '默认音频'}


def test_local_clone_is_retired_in_favor_of_unified_audio(env, monkeypatch, tmp_path):
    app, client, ip, _ = env
    from backend.app import pixel_media, pixel_voice

    monkeypatch.setattr(pixel_media, 'render_ready', lambda: True)
    user_id = client.get('/api/auth/me').json()['id']
    pixel_voice.save_reference(app, user_id, b'RIFFsample', '')
    draft = short_draft(client, ip)
    assert client.put('/api/settings', json={
        'pixel_media': {'enabled': True},
        'minimax_tts': UNIFIED_AUDIO_SETTINGS,
    }).is_success

    config = client.get('/api/assets/pixel/config').json()
    assert config['clone_available'] is False
    assert config['reference_configured'] is False
    assert config['minimax_available'] is True
    rejected = client.post('/api/assets/pixel', data={
        'draft_id': draft['id'], 'version': draft['version'], 'voice': 'clone', 'use_saved_reference': 'true',
    })
    assert rejected.status_code == 422

    queued = client.post('/api/assets/pixel', data={
        'draft_id': draft['id'], 'version': draft['version'], 'voice': 'minimax', 'use_saved_reference': 'true',
    })
    assert queued.is_success, queued.text

    def render(work, payload, stage, **_kwargs):
        assert payload['voice'] == 'minimax'
        assert payload['minimax_voice_id'] == 'mm_default'
        for filename, _ in pixel_media.OUTPUTS.values():
            (work / filename).write_bytes(b'test render')

    monkeypatch.setattr(pixel_media, 'generate', render)
    assert pixel_media.run_once(app)
    result = client.get('/api/assets/pixel', params={'draft_id': draft['id'], 'version': draft['version']})
    assert result.json()['job']['status'] == 'ready'


def short_draft(client, ip):
    response = client.post('/api/drafts', json={
        'ip_id': ip['id'], 'skill': 'original-video-writer',
        'title': '读懂你的保单', 'body': '先确认保障责任，再对照合同中的适用范围。',
    })
    assert response.is_success, response.text
    draft = response.json()
    approved = client.post(f"/api/drafts/{draft['id']}/approve", json={'version': draft['version']})
    assert approved.is_success, approved.text
    return approved.json()


def test_original_draft_must_still_be_approved_before_media_generation(env, monkeypatch):
    _, client, ip, _ = env
    from backend.app import pixel_media
    monkeypatch.setattr(pixel_media, 'render_ready', lambda: True)
    assert client.put('/api/settings', json={'pixel_media': {'enabled': True}, 'minimax_tts': UNIFIED_AUDIO_SETTINGS}).is_success
    draft = short_draft(client, ip)
    assert client.post(f"/api/drafts/{draft['id']}/return", json={'reason': '请重新核对'}).is_success
    response = client.post('/api/assets/pixel', data={'draft_id': draft['id'], 'version': 1, 'voice': 'male'})
    assert response.status_code == 409, response.text


def test_pixel_preview_then_attach_is_versioned_and_idempotent(env, monkeypatch):
    app, client, ip, users = env
    draft = short_draft(client, ip)
    assert client.get('/api/assets/pixel/config').json()['enabled'] is False
    response = client.put('/api/settings', json={'pixel_media': {'enabled': True}, 'minimax_tts': UNIFIED_AUDIO_SETTINGS})
    assert response.is_success, response.text
    from backend.app import pixel_media
    monkeypatch.setattr(pixel_media, 'render_ready', lambda: True)
    config = client.get('/api/assets/pixel/config').json()
    assert {k: config[k] for k in ('enabled', 'clone_available', 'reference_configured', 'minimax_available')} == {
        'enabled': True, 'clone_available': False, 'reference_configured': False, 'minimax_available': True,
    }
    data = {'draft_id': draft['id'], 'version': 1, 'voice': 'female'}
    assert users['member'].post('/api/assets/pixel', data=data).status_code == 403
    image = b'\x89PNG\r\n\x1a\ncover'
    manual = client.post('/api/assets', data=data, files={'file': ('prior.png', image)})
    assert manual.is_success
    response = client.post('/api/assets/pixel', data=data)
    assert response.is_success, response.text
    job = response.json()
    assert job['status'] == 'queued'
    assert client.post('/api/assets/pixel', data=data).json()['id'] == job['id']
    assert client.get('/api/assets/pixel', params={'draft_id': draft['id'], 'version': 1}).json()['job']['id'] == job['id']
    assert client.post(f"/api/assets/pixel/{job['id']}/attach", json={'cover': 'portrait'}).status_code == 409

    def render(work, payload, stage, **_kwargs):
        assert payload['body'] == draft['body']
        assert payload['voice'] == 'female'
        stage('rendering', 40)
        for filename, _ in pixel_media.OUTPUTS.values():
            (work / filename).write_bytes(b'test render')

    monkeypatch.setattr(pixel_media, 'generate', render)
    assert pixel_media.run_once(app)
    assert [asset['id'] for asset in client.get('/api/assets').json()] == [manual.json()['id']]
    base = f"/api/assets/pixel/{job['id']}"
    assert client.get(base + '/video').headers['content-type'] == 'video/mp4'
    assert users['member'].get(base + '/portrait').status_code == 403
    applied = client.post(base + '/attach', json={'cover': 'landscape'})
    assert applied.is_success, applied.text
    assert applied.json()['status'] == 'attached'
    assert client.post(base + '/attach', json={'cover': 'landscape'}).is_success
    assert client.post(base + '/attach', json={'cover': 'portrait'}).status_code == 409
    assets = client.get('/api/assets').json()
    generated = [asset for asset in assets if asset.get('source_type') == 'ai_generated']
    assert {asset['type'] for asset in generated} == {'video', 'cover'}
    assert all(asset['draft_version'] == 1 for asset in generated)
    assert next(asset for asset in generated if asset['type'] == 'cover')['filename'].endswith('-4x3.png')
    pending = client.get('/api/assets/pending-content').json()[0]
    assert pending['media_status'] == 'generated'
    assert client.post('/api/assets', data=data, files={'file': ('replacement.png', image)}).is_success
    local_reg = client.post('/api/assets/register-local', json={
        'draft_id': draft['id'],
        'asset_type': 'cover',
        'items': [{'local_path': '/tmp/replacement.png', 'filename': 'replacement.png', 'bytes': len(image)}],
    })
    assert local_reg.status_code == 409, local_reg.text
    handoff = client.get('/api/schedules/content-options', params={'draft_id': draft['id']}).json()
    assert handoff['video'] == '像素短视频.mp4' and handoff['cover'] == '像素封面-4x3.png'
    schedule = client.post('/api/schedules', json={
        'draft_id': draft['id'], 'account': '测试账号', 'platform': '抖音', 'planned_at': '2099-01-01T00:00:00+08:00',
    })
    assert schedule.is_success, schedule.text
    assert schedule.json()['asset_id'] == next(asset['id'] for asset in generated if asset['type'] == 'video')
    assert client.patch('/api/drafts/' + draft['id'], json={'version': 1, 'body': '新版正文。'}).is_success
    assert client.post(base + '/attach', json={'cover': 'landscape'}).status_code == 409


def test_deleted_generated_media_can_be_regenerated(env, monkeypatch):
    app, client, ip, _ = env
    from backend.app import pixel_media
    monkeypatch.setattr(pixel_media, 'render_ready', lambda: True)

    def render(work, payload, stage, **_kwargs):
        for filename, _ in pixel_media.OUTPUTS.values():
            (work / filename).write_bytes(b'test render')

    monkeypatch.setattr(pixel_media, 'generate', render)
    assert client.put('/api/settings', json={'pixel_media': {'enabled': True}, 'minimax_tts': UNIFIED_AUDIO_SETTINGS}).is_success
    draft = short_draft(client, ip)
    data = {'draft_id': draft['id'], 'version': 1}
    job = client.post('/api/assets/pixel', data={**data, 'voice': 'male'}).json()
    assert pixel_media.run_once(app)
    assert client.post(f"/api/assets/pixel/{job['id']}/attach", json={'cover': 'portrait'}).is_success
    video = next(asset for asset in client.get('/api/assets').json() if asset['type'] == 'video')
    assert client.delete('/api/assets/' + video['id']).is_success
    assert client.get('/api/assets/pending-content').json()[0]['media_status'] == 'generated_incomplete'
    options = client.get('/api/schedules/content-options', params={'draft_id': draft['id']}).json()
    assert options['video'] is None and options['cover'] is None
    assert client.get('/api/assets/pixel', params=data).json()['job']['status'] == 'failed'
    replacement = client.post('/api/assets/pixel', data={**data, 'voice': 'female'}).json()
    assert replacement['status'] == 'queued' and replacement['id'] != job['id']
    assert client.get('/api/assets/pending-content').json()[0]['media_status'] == 'generated_incomplete'
    upload = client.post('/api/assets', data=data, files={
        'file': ('replacement.mp4', b'\x00\x00\x00\x18ftypmp42'),
    })
    assert upload.is_success, upload.text
    assert client.get('/api/assets/pending-content').json()[0]['media_status'] == 'complete'
    options = client.get('/api/schedules/content-options', params={'draft_id': draft['id']}).json()
    assert options['video'] == 'replacement.mp4' and options['cover'] is None


def test_pixel_job_drops_failed_or_outdated_results_and_reference(env, monkeypatch):
    app, client, ip, _ = env
    assert client.put('/api/settings', json={
        'pixel_media': {'enabled': True},
        'minimax_tts': UNIFIED_AUDIO_SETTINGS,
    }).is_success
    from backend.app import pixel_media
    monkeypatch.setattr(pixel_media, 'render_ready', lambda: True)
    draft = short_draft(client, ip)
    form = {'draft_id': draft['id'], 'version': 1, 'voice': 'minimax'}
    clip = {'reference_audio': ('spoken.wav', b'sample', 'audio/wav')}
    assert client.post('/api/assets/pixel', data=form, files=clip).status_code == 422
    job = client.post('/api/assets/pixel', data={**form, 'authorized': 'true'}, files=clip).json()
    assert job['status'] == 'queued'

    def render(work, payload, stage, **_kwargs):
        assert work.joinpath(payload['reference_file']).read_bytes() == b'sample'
        assert client.patch('/api/drafts/' + draft['id'], json={'version': 1, 'body': '并发修改。'}).is_success

    monkeypatch.setattr(pixel_media, 'generate', render)
    assert pixel_media.run_once(app)
    assert not client.get('/api/assets').json()
    assert not (app.state.data_dir / 'pixel-media' / job['id']).exists()
    with app.state.Session() as db:
        record = db.get(Record, job['id'])
        assert record.payload['status'] == 'failed'
        assert 'reference_text' not in record.payload


def test_worker_restart_allows_immediate_manual_video_retry(env, monkeypatch):
    import pytest
    from backend.app import pixel_media
    from backend.app.main import create_app

    app, client, ip, _ = env
    monkeypatch.setattr(pixel_media, 'render_ready', lambda: True)
    client.put('/api/settings', json={'pixel_media': {'enabled': True}, 'minimax_tts': UNIFIED_AUDIO_SETTINGS}).raise_for_status()
    draft = short_draft(client, ip)
    query = {'draft_id': draft['id'], 'version': draft['version']}
    form = {**query, 'voice': 'male'}
    first = client.post('/api/assets/pixel', data=form).json()

    def interrupted(work, payload, stage, **_kwargs):
        assert pixel_media.run_once(app) is False
        assert client.get('/api/assets/pixel', params=query).json()['job']['status'] == 'narrating'
        raise KeyboardInterrupt()

    monkeypatch.setattr(pixel_media, 'generate', interrupted)
    with pytest.raises(KeyboardInterrupt):
        pixel_media.run_once(app)

    restarted = create_app(app.state.data_dir)
    pixel_media.run_once(restarted)
    failed = client.get('/api/assets/pixel', params=query).json()['job']
    assert failed['status'] == 'failed'
    assert not pixel_media.job_root(app, first['id']).exists()

    retry = {**form, 'replace_job_id': first['id']}
    next_job = client.post('/api/assets/pixel', data=retry)
    next_job.raise_for_status()
    assert next_job.json()['id'] != first['id']
    assert client.post('/api/assets/pixel', data=retry).json()['id'] == next_job.json()['id']


def test_unified_audio_requires_enabled_config_before_enabling_video(env, monkeypatch):
    from backend.app import pixel_media

    app, client, ip, _ = env
    monkeypatch.setattr(pixel_media, 'render_ready', lambda: True)
    config_path = '/api/assets/pixel/config'
    assert client.put('/api/settings', json={'pixel_media': {'enabled': True}}).is_success
    config = client.get(config_path).json()
    assert config['enabled'] is False
    assert config['minimax_available'] is False
    draft = short_draft(client, ip)
    assert client.post('/api/assets/pixel', data={
        'draft_id': draft['id'], 'version': draft['version'], 'voice': 'male',
    }).status_code == 409

    assert client.put('/api/settings', json={'minimax_tts': UNIFIED_AUDIO_SETTINGS}).is_success
    config = client.get(config_path).json()
    assert config['enabled'] is True
    assert config['minimax_available'] is True
    assert config['clone_available'] is False
    assert config['reference_configured'] is False


def test_regeneration_keeps_previous_render_and_validates_plan(env, monkeypatch):
    from backend.app import pixel_media

    app, client, ip, _ = env
    monkeypatch.setattr(pixel_media, 'render_ready', lambda: True)
    monkeypatch.setattr(pixel_media, 'lanshu_runtime_ready', lambda: True)
    assert client.put('/api/settings', json={
        'pixel_media': {'enabled': True},
        'minimax_tts': UNIFIED_AUDIO_SETTINGS,
    }).is_success
    draft = short_draft(client, ip)
    endpoint = '/api/assets/pixel'
    data = {'draft_id': draft['id'], 'version': draft['version'], 'voice': 'male'}
    assert client.post(endpoint, data={**data, 'scheme': 'lanshu', 'variant': 'unknown'}).status_code == 422
    catalog = client.get(endpoint + '/config').json()['schemes']
    lanshu = next(item for item in catalog if item['id'] == 'lanshu')
    assert sum(variant.get('available', True) for variant in lanshu['variants']) == 10

    payloads = []

    def render(work, payload, stage, **_kwargs):
        payloads.append(payload)
        for filename, _ in pixel_media.OUTPUTS.values():
            (work / filename).write_bytes(b'media')

    monkeypatch.setattr(pixel_media, 'generate', render)
    first = client.post(endpoint, data=data).json()
    assert pixel_media.run_once(app)
    attached = client.post(f"{endpoint}/{first['id']}/attach", json={'cover': 'portrait'})
    assert attached.is_success, attached.text
    assert client.put('/api/settings', json={'image_generation': {
        'enabled': True, 'base_url': 'https://images.example/v1', 'model': 'fixture', 'api_key': 'fixture',
    }}).is_success

    def create_covers(work, *_):
        for kind in ('portrait', 'landscape'):
            (work / pixel_media.OUTPUTS[kind][0]).write_bytes(b'api cover')

    monkeypatch.setattr(pixel_media.video_covers, 'generate', create_covers)
    request = {**data, 'scheme': 'lanshu', 'variant': 'casefile', 'prompt': '关闭配乐',
               'replace_job_id': first['id']}
    second = client.post(endpoint, data=request)
    assert second.status_code == 202 and second.json()['id'] != first['id']
    assert client.post(endpoint, data=request).json()['id'] == second.json()['id']
    assert client.get(f"{endpoint}/{first['id']}/video").content == b'media'
    assert pixel_media.run_once(app)
    state = client.get(endpoint, params={k: data[k] for k in ('draft_id', 'version')}).json()
    assert state['previous']['id'] == first['id']
    assert payloads[1]['scheme'] == 'lanshu' and payloads[1]['variant'] == 'casefile'
    assert payloads[1]['external_covers'] is True
    assert payloads[1]['prompt'] == '关闭配乐'
    assert payloads[1]['body'] == payloads[0]['body']
    options = '/api/schedules/content-options'
    params = {'draft_id': draft['id']}
    assert client.get(options, params=params).json()['video'] == '像素短视频.mp4'
    assert client.post(f"{endpoint}/{second.json()['id']}/attach", json={'cover': 'landscape'}).is_success
    package = client.get(options, params=params).json()
    assert (package['video'], package['cover']) == ('蓝书短视频.mp4', '蓝书封面-4x3.png')
    assert client.get(f"{endpoint}/{first['id']}/video").content == b'media'


def test_pixel_media_enabled_by_default_and_startup_cleans_legacy_transcription(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from backend.app import pixel_media
    from backend.app.db import Record
    from backend.app.main import create_app

    monkeypatch.setattr(pixel_media, 'render_ready', lambda: True)
    data_dir = tmp_path / 'defaults_data'
    app1 = create_app(data_dir)
    with app1.state.Session.begin() as db:
        row = db.get(Record, 'system-settings')
        legacy = {
            **(row.payload if row else {}),
            'pixel_media': {'enabled': False},
            'transcription': {
                'base_url': 'https://asr.example/v1',
                'model': 'whisper-1',
                'api_key_encrypted': app1.state.secrets.encrypt('sk-legacy-asr'),
            },
        }
        if row:
            row.payload = legacy
        else:
            db.add(Record(id='system-settings', kind='settings', payload=legacy))

    # Re-create app -> startup auto-enables pixel_media and clears legacy cloud transcription for unified Whisper
    app2 = create_app(data_dir)
    with TestClient(app2) as client:
        login = client.post('/api/auth/login', json={'username': 'admin', 'password': 'admin'})
        assert login.is_success, login.text
        s0 = client.get('/api/settings').json()
        assert s0['pixel_media']['enabled'] is True
        assert not (s0.get('transcription') or {}).get('model')
        assert not (s0.get('transcription') or {}).get('api_key_configured')
        # Enabling only audio immediately unlocks pixel video without manually toggling pixel_media
        assert client.put('/api/settings', json={'minimax_tts': UNIFIED_AUDIO_SETTINGS}).is_success
        cfg = client.get('/api/assets/pixel/config').json()
        assert cfg['enabled'] is True
        assert cfg['diagnostics']['pixel_enabled'] is True


def test_long_spoken_short_video_body_up_to_3000_chars_is_accepted(env, monkeypatch):
    from backend.app import pixel_media

    app, client, ip, _ = env
    monkeypatch.setattr(pixel_media, 'render_ready', lambda: True)
    assert client.put('/api/settings', json={'minimax_tts': UNIFIED_AUDIO_SETTINGS}).is_success

    long_body = ('先算住院缺口，再看家庭保单配置逻辑与报销免赔额。' * 85).strip()
    assert 1800 < len(long_body) < 2500
    resp = client.post('/api/drafts', json={
        'ip_id': ip['id'],
        'skill': 'original-video-writer',
        'title': '给爸妈买险先算住院缺口',
        'body': long_body,
    })
    assert resp.is_success, resp.text
    draft = resp.json()
    approved = client.post(f"/api/drafts/{draft['id']}/approve", json={'version': draft['version']})
    assert approved.is_success, approved.text
    queued = client.post('/api/assets/pixel', data={
        'draft_id': draft['id'],
        'version': str(draft['version']),
        'voice': 'male',
    })
    assert queued.is_success, queued.text
    assert queued.json()['status'] == 'queued'

    # Long 10–15 minute spoken scripts (e.g. 5000 chars) are also accepted seamlessly up to MAX_SHORT_VIDEO_BODY_CHARS (12000)
    fifteen_min_body = ('先算住院缺口，再看家庭保单配置逻辑与报销免赔额。' * 200).strip()
    assert 4500 < len(fifteen_min_body) < pixel_media.MAX_SHORT_VIDEO_BODY_CHARS
    with app.state.Session.begin() as db:
        row = db.get(Record, draft['id'])
        row.payload = {**row.payload, 'body': fifteen_min_body}
        job_row = db.get(Record, queued.json()['id'])
        job_row.payload = {**job_row.payload, 'status': 'failed'}
    queued_long = client.post('/api/assets/pixel', data={
        'draft_id': draft['id'],
        'version': str(draft['version']),
        'voice': 'male',
        'replace_job_id': queued.json()['id'],
    })
    assert queued_long.is_success, queued_long.text

    # Above 12000 chars still fails cleanly with the updated char-limit error message
    too_long = '测' * (pixel_media.MAX_SHORT_VIDEO_BODY_CHARS + 5)
    with app.state.Session.begin() as db:
        row = db.get(Record, draft['id'])
        row.payload = {**row.payload, 'body': too_long}
    rejected = client.post('/api/assets/pixel', data={
        'draft_id': draft['id'],
        'version': str(draft['version']),
        'voice': 'male',
        'replace_job_id': queued_long.json()['id'],
    })
    assert rejected.status_code == 422
    assert str(pixel_media.MAX_SHORT_VIDEO_BODY_CHARS) in rejected.text


def test_narration_synthesis_and_inspect_have_no_5min_or_10min_duration_cap(tmp_path, monkeypatch):
    from backend.app import pixel_media
    from backend.app.integrations import minimax_tts
    from scripts import pixel_narration

    # 1. MiniMax TTS > 5 minutes (360s) must succeed without raising "配音成品超出 5 分钟"
    mm_dir = tmp_path / 'mm'
    mm_dir.mkdir()
    client = minimax_tts.MiniMaxTTSClient('sk-test', 'https://api.minimaxi.com/v1')
    # 2 chunks × 180s @ 24kHz = 360s (> 300s)
    pcm_180s = (b'\x10\x00\xf0\xff') * (minimax_tts.SAMPLE_RATE * 90)
    monkeypatch.setattr(client, 'synthesize_audio_bytes', lambda *_a, **_kw: b'fake-mp3')
    monkeypatch.setattr(minimax_tts, '_decode_audio_to_pcm', lambda *_a, **_kw: pcm_180s)
    dur = client.synthesize_narration(mm_dir, '第一段长文内容。' * 15 + '第二段长文内容。' * 15, 'voice_1', speed=1.0)
    assert dur > 300.0
    assert (mm_dir / 'narration.wav').is_file()

    # 2. Local write_narration > 5 minutes (320s) must also succeed
    local_dir = tmp_path / 'local'
    local_dir.mkdir()
    pcm_160s = (b'\x20\x00\xe0\xff') * (8000 * 80)
    pixel_narration.write_narration(local_dir, ['第一句', '第二句'], 8000, lambda _s: pcm_160s, speed=1.0)
    assert (local_dir / 'narration.wav').is_file()

    # 3. _inspect_narration > 10 minutes (660s) must succeed without artificial 600s cap
    long_wav = tmp_path / 'long_11min.wav'
    with wave.open(str(long_wav), 'wb') as wf:
        wf.setparams((1, 2, 1000, 0, 'NONE', 'not compressed'))
        wf.writeframes((b'\x10\x00\xf0\xff') * (1000 * 330))  # 660 seconds at 1000 Hz
    inspected_dur, digest = pixel_media._inspect_narration(long_wav)
    assert inspected_dur == pytest.approx(660.0, abs=0.1)
    assert len(digest) == 64


def test_multi_version_compare_switch_and_script_duration_estimate(env, monkeypatch):
    from backend.app import pixel_media

    app, client, ip, _ = env
    monkeypatch.setattr(pixel_media, 'render_ready', lambda: True)
    monkeypatch.setattr(pixel_media, 'jaycen_pixel_ready', lambda: True)
    monkeypatch.setattr(pixel_media, 'markmap_runtime_ready', lambda: True)
    monkeypatch.setattr(pixel_media, 'lanshu_runtime_ready', lambda: True)
    assert client.put('/api/settings', json={'minimax_tts': UNIFIED_AUDIO_SETTINGS}).is_success

    body = '个人养老金急用时能不能取，关键看三个法定条件和提前支取规则。' * 12
    draft = client.post('/api/drafts', json={
        'ip_id': ip['id'],
        'skill': 'original-video-writer',
        'title': '个人养老金急用时能取吗',
        'body': body,
    }).json()
    assert client.post(f"/api/drafts/{draft['id']}/approve", json={'version': draft['version']}).is_success

    # Before any job exists, status returns script_chars & estimated_duration_sec for ETA display
    initial = client.get('/api/assets/pixel', params={'draft_id': draft['id'], 'version': draft['version']}).json()
    assert initial['job'] is None
    assert initial['versions'] == []
    assert initial['script_chars'] > 200
    assert initial['estimated_duration_sec'] >= 45

    def mark_job_ready(job_id: str, marker: bytes):
        work = pixel_media.job_root(app, job_id)
        work.mkdir(parents=True, exist_ok=True)
        (work / 'video.mp4').write_bytes(b'ftypmp42' + marker)
        (work / 'cover-portrait.png').write_bytes(b'\x89PNG' + marker)
        (work / 'cover-landscape.png').write_bytes(b'\x89PNG' + marker)
        with app.state.Session.begin() as db:
            row = db.get(Record, job_id)
            row.payload = {**row.payload, 'status': 'ready', 'progress': 100}

    # Generate v1 (pixel/arcade), complete & attach it
    v1 = client.post('/api/assets/pixel', data={
        'draft_id': draft['id'],
        'version': str(draft['version']),
        'scheme': 'pixel',
        'variant': 'arcade',
        'voice': 'male',
        'cover_ratios': 'portrait,landscape',
    }).json()
    mark_job_ready(v1['id'], b'v1-pixel')
    att1 = client.post(f"/api/assets/pixel/{v1['id']}/attach", json={'covers': ['portrait', 'landscape']})
    assert att1.is_success, att1.text
    assert att1.json()['status'] == 'attached'

    # Generate v2 (markmap) on the exact same draft & version for side-by-side comparison
    v2 = client.post('/api/assets/pixel', data={
        'draft_id': draft['id'],
        'version': str(draft['version']),
        'scheme': 'markmap',
        'variant': 'mindmap',
        'voice': 'male',
        'cover_ratios': 'portrait,landscape',
        'replace_job_id': v1['id'],
    }).json()
    assert v2['id'] != v1['id']
    mark_job_ready(v2['id'], b'v2-markmap')

    state_after_v2 = client.get('/api/assets/pixel', params={'draft_id': draft['id'], 'version': draft['version']}).json()
    assert state_after_v2['script_chars'] == initial['script_chars']
    assert state_after_v2['estimated_duration_sec'] == initial['estimated_duration_sec']
    assert [item['id'] for item in state_after_v2['versions']] == [v1['id'], v2['id']]
    assert [item['status'] for item in state_after_v2['versions']] == ['attached', 'ready']
    assert client.get(f"/api/assets/pixel/{v1['id']}/video").content == b'ftypmp42v1-pixel'
    assert client.get(f"/api/assets/pixel/{v2['id']}/video").content == b'ftypmp42v2-markmap'

    # Switching chosen version to v2 demotes v1 back to ready while preserving v1 preview
    att2 = client.post(f"/api/assets/pixel/{v2['id']}/attach", json={'covers': ['portrait', 'landscape']})
    assert att2.is_success, att2.text
    assert att2.json()['status'] == 'attached'
    with app.state.Session() as db:
        drow = db.get(Record, draft['id'])
        pkg = pixel_media.package_for(db, drow)
        assert pkg is not None and pkg.id == v2['id']
        v1_row = db.get(Record, v1['id'])
        assert v1_row.payload['status'] == 'ready'
        assert 'asset_ids' not in v1_row.payload

    # User can switch back to v1 cleanly at any time
    att1_again = client.post(f"/api/assets/pixel/{v1['id']}/attach", json={'covers': ['portrait', 'landscape']})
    assert att1_again.is_success, att1_again.text
    assert att1_again.json()['status'] == 'attached'
    with app.state.Session() as db:
        drow = db.get(Record, draft['id'])
        pkg = pixel_media.package_for(db, drow)
        assert pkg is not None and pkg.id == v1['id']
        v2_row = db.get(Record, v2['id'])
        assert v2_row.payload['status'] == 'ready'

    # Generating a 3rd version referencing head job (v2) still works seamlessly
    v3 = client.post('/api/assets/pixel', data={
        'draft_id': draft['id'],
        'version': str(draft['version']),
        'scheme': 'lanshu',
        'variant': 'drafting',
        'quality': 'refined',
        'voice': 'male',
        'cover_ratios': 'portrait,landscape',
        'replace_job_id': v2['id'],
    })
    assert v3.is_success, v3.text
    assert v3.json()['status'] == 'queued'


def test_compose_transition_preserves_markmap_explainer_via_chanjing_transition(tmp_path, monkeypatch):
    from backend.app import pixel_media

    work = tmp_path / 'job_mm_trans'
    work.mkdir()
    (work / 'captions.json').write_text(json.dumps([[0.0, 3.2, '个人养老金急用时能取吗']]), encoding='utf-8')

    dispatched_thick = []
    ran_cmds = []
    monkeypatch.setattr(pixel_media, '_dispatch_presenter_to_thick_client', lambda *a, **k: dispatched_thick.append((a, k)))
    monkeypatch.setattr(pixel_media, 'run_command', lambda cmd, *a, **k: ran_cmds.append(cmd))

    stages = []
    pixel_media.compose_transition(
        work,
        {'scheme': 'markmap', 'variant': 'mindmap', 'render_mode': 'auto', 'requested_by': 'u1'},
        lambda st, pct: stages.append((st, pct)),
        app=object(),
    )
    assert dispatched_thick == []
    assert len(ran_cmds) == 1
    assert 'chanjing_transition.py' in str(ran_cmds[0][1])
    assert ran_cmds[0][-1] == '#ffffff'

    # Also verify executor _op_presenter_package refuses missing explainer_file instead of silently producing digital-human-only
    import sys as _sys
    exec_dir = str((pixel_media.ROOT / 'executor').resolve())
    if exec_dir not in _sys.path:
        _sys.path.insert(0, exec_dir)
    import skill_runtime as sr
    import threading

    pm = sr.PluginManager(tmp_path / 'state')
    assets = sr.LocalAssetRegistry(tmp_path / 'state')
    runner = sr.SkillRunner(tmp_path / 'state', pm, assets)
    fake_in = tmp_path / 'presenter.mp4'
    fake_in.write_bytes(b'ftypmp42')
    with pytest.raises(RuntimeError, match='未找到动画底片文件'):
        runner._op_presenter_package(
            'job_missing_expl',
            {'input_file': str(fake_in), 'explainer_file': str(tmp_path / 'missing-explainer.mp4')},
            tmp_path / 'scratch',
            tmp_path / 'out',
            threading.Event(),
        )


