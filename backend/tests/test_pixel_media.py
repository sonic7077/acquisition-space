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


def test_saved_voice_only_uses_spark_even_when_qwen_is_configured(env, monkeypatch, tmp_path):
    app, client, ip, _ = env
    from backend.app import pixel_media, pixel_voice

    model = tmp_path / 'qwen-model'
    (model / 'speech_tokenizer').mkdir(parents=True)
    for file in ('config.json', 'model.safetensors', 'speech_tokenizer/model.safetensors'):
        (model / file).write_bytes(b'model fixture')
    python = tmp_path / 'voice-python'
    python.touch(mode=0o700)
    monkeypatch.setenv('ACQUISITION_QWEN_PYTHON', str(python))
    monkeypatch.setenv('ACQUISITION_QWEN_MODEL_DIR', str(model))
    for field in ('PYTHON', 'ROOT', 'MODEL_DIR'):
        monkeypatch.delenv('ACQUISITION_SPARK_' + field, raising=False)
    monkeypatch.setattr(pixel_media, 'render_ready', lambda: True)

    user_id = client.get('/api/auth/me').json()['id']
    pixel_voice.save_reference(app, user_id, b'RIFFsample', '')
    draft = short_draft(client, ip)
    assert client.put('/api/settings', json={'pixel_media': {'enabled': True, 'spark_enabled': True}}).is_success

    config = client.get('/api/assets/pixel/config').json()
    assert config['clone_available'] is False
    assert config['reference_configured'] is True
    form = {
        'draft_id': draft['id'], 'version': draft['version'], 'voice': 'clone', 'use_saved_reference': 'true',
    }
    rejected = client.post('/api/assets/pixel', data=form)
    assert rejected.status_code == 409 and 'Spark-TTS' in rejected.json()['detail']

    source = tmp_path / 'spark-source'
    (source / 'cli').mkdir(parents=True)
    (source / 'cli/SparkTTS.py').touch()
    spark_model = tmp_path / 'spark-model'
    spark_model.mkdir()
    (spark_model / 'config.yaml').touch()
    monkeypatch.setenv('ACQUISITION_SPARK_PYTHON', str(python))
    monkeypatch.setenv('ACQUISITION_SPARK_ROOT', str(source))
    monkeypatch.setenv('ACQUISITION_SPARK_MODEL_DIR', str(spark_model))
    assert client.get('/api/assets/pixel/config').json()['clone_available'] is True
    queued = client.post('/api/assets/pixel', data=form)
    assert queued.is_success, queued.text

    def render(work, payload, stage):
        assert payload['clone_engine'] == 'spark'
        assert payload['spark_python'] == str(python)
        assert payload['spark_root'] == str(source) and payload['spark_model_dir'] == str(spark_model)
        assert work.joinpath('reference.wav').read_bytes() == b'RIFFsample'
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
    assert client.put('/api/settings', json={'pixel_media': {'enabled': True}}).is_success
    draft = short_draft(client, ip)
    assert client.post(f"/api/drafts/{draft['id']}/return", json={'reason': '请重新核对'}).is_success
    response = client.post('/api/assets/pixel', data={'draft_id': draft['id'], 'version': 1, 'voice': 'male'})
    assert response.status_code == 409, response.text


def test_pixel_preview_then_attach_is_versioned_and_idempotent(env, monkeypatch):
    app, client, ip, users = env
    draft = short_draft(client, ip)
    assert client.get('/api/assets/pixel/config').json()['enabled'] is False
    response = client.put('/api/settings', json={'pixel_media': {'enabled': True}})
    assert response.is_success, response.text
    from backend.app import pixel_media
    monkeypatch.setattr(pixel_media, 'render_ready', lambda: True)
    config = client.get('/api/assets/pixel/config').json()
    assert {k: config[k] for k in ('enabled', 'clone_available', 'reference_configured', 'clone_unavailable_reason')} == {
        'enabled': True, 'clone_available': False, 'reference_configured': False,
        'clone_unavailable_reason': 'spark_disabled',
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

    def render(work, payload, stage):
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

    def render(work, payload, stage):
        for filename, _ in pixel_media.OUTPUTS.values():
            (work / filename).write_bytes(b'test render')

    monkeypatch.setattr(pixel_media, 'generate', render)
    assert client.put('/api/settings', json={'pixel_media': {'enabled': True}}).is_success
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
    assert client.put('/api/settings', json={'pixel_media': {'enabled': True}}).is_success
    from backend.app import pixel_media
    monkeypatch.setattr(pixel_media, 'render_ready', lambda: True)
    monkeypatch.setattr(pixel_media, 'spark_runtime', lambda: {
        'spark_python': '/trusted/python', 'spark_root': '/trusted/source', 'spark_model_dir': '/trusted/model',
    })
    assert client.put('/api/settings', json={'pixel_media': {'spark_enabled': True}}).is_success
    draft = short_draft(client, ip)
    form = {'draft_id': draft['id'], 'version': 1, 'voice': 'clone', 'reference_text': '参考语音文字。'}
    clip = {'reference_audio': ('spoken.wav', b'sample', 'audio/wav')}
    assert client.post('/api/assets/pixel', data=form, files=clip).status_code == 422
    job = client.post('/api/assets/pixel', data={**form, 'authorized': 'true'}, files=clip).json()
    assert job['status'] == 'queued'

    def render(work, payload, stage):
        assert work.joinpath('reference.wav').read_bytes() == b'sample'
        assert payload['reference_text'] == '参考语音文字。'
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
    client.put('/api/settings', json={'pixel_media': {'enabled': True}}).raise_for_status()
    draft = short_draft(client, ip)
    query = {'draft_id': draft['id'], 'version': draft['version']}
    form = {**query, 'voice': 'male'}
    first = client.post('/api/assets/pixel', data=form).json()

    def interrupted(work, payload, stage):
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


def test_saved_voice_presence_is_independent_of_cloning_runtime(env, monkeypatch):
    from backend.app import pixel_media, pixel_voice

    app, client, ip, users = env
    actor = client.get('/api/auth/me').json()['id']
    pixel_voice.save_reference(app, actor, b'RIFFsample', '')
    monkeypatch.setattr(pixel_media, 'render_ready', lambda: True)
    monkeypatch.setattr(pixel_media, 'spark_runtime', lambda: {})

    config_path = '/api/assets/pixel/config'
    assert client.put('/api/settings', json={'pixel_media': {'enabled': True, 'spark_enabled': True}}).is_success
    config = client.get(config_path).json()
    clone_fields = ('enabled', 'clone_available', 'reference_configured', 'clone_unavailable_reason', 'clone_engine')
    assert {k: config[k] for k in clone_fields} == {
        'enabled': True, 'clone_available': False, 'reference_configured': True,
        'clone_unavailable_reason': 'clone_runtime_missing', 'clone_engine': 'spark',
    }
    assert users['member'].get(config_path).json()['reference_configured'] is False
    draft = short_draft(client, ip)
    response = client.post('/api/assets/pixel', data={
        'draft_id': draft['id'], 'version': draft['version'], 'voice': 'clone', 'use_saved_reference': 'true',
    })
    assert response.status_code == 409

    assert client.put('/api/settings', json={'pixel_media': {'spark_enabled': False}}).is_success
    config = client.get(config_path).json()
    assert config['reference_configured'] is True
    assert config['clone_unavailable_reason'] == 'spark_disabled'


def test_reusable_reference_is_account_scoped_and_checked_again_before_processing(env, monkeypatch):
    from backend.app import pixel_media, pixel_voice

    app, client, ip, users = env
    monkeypatch.setattr(pixel_media, 'render_ready', lambda: True)
    monkeypatch.setattr(pixel_media, 'spark_runtime', lambda: {'spark_python': '/trusted/python'})
    source = {'value': (b'reference WAV', '本人参考音频。')}
    with app.state.Session() as db:
        from sqlalchemy import select
        from backend.app.db import User
        actor = db.scalar(select(User).where(User.username == 'admin')).id
    monkeypatch.setattr(pixel_voice, 'has_reference', lambda app, user_id: user_id == actor and bool(source['value']))
    monkeypatch.setattr(pixel_voice, 'read_reference', lambda app, user_id: source['value'] if user_id == actor else None)
    assert client.put('/api/settings', json={'pixel_media': {'enabled': True, 'spark_enabled': True}}).is_success
    assert client.get('/api/assets/pixel/config').json()['reference_configured'] is True
    assert users['member'].get('/api/assets/pixel/config').json()['reference_configured'] is False

    draft = short_draft(client, ip)
    data = {'draft_id': draft['id'], 'version': draft['version'], 'voice': 'clone', 'use_saved_reference': 'true'}
    job = client.post('/api/assets/pixel', data=data)
    assert job.status_code == 202, job.text
    key = job.json()['id']
    assert not pixel_media.job_root(app, key).exists()

    def render(work, payload, stage):
        assert work.joinpath('reference.wav').read_bytes() == source['value'][0]
        assert payload['reference_text'] == source['value'][1]
        for filename, _ in pixel_media.OUTPUTS.values():
            (work / filename).write_bytes(b'test render')

    monkeypatch.setattr(pixel_media, 'generate', render)
    assert pixel_media.run_once(app)
    assert not pixel_media.job_root(app, key).joinpath('reference.wav').exists()
    assert client.get('/api/assets/pixel', params={'draft_id': draft['id'], 'version': 1}).json()['job']['status'] == 'ready'
    next_draft = short_draft(client, ip)
    queued = client.post('/api/assets/pixel', data={**data, 'draft_id': next_draft['id']})
    assert queued.status_code == 202, queued.text
    source['value'] = None
    assert pixel_media.run_once(app)
    with app.state.Session() as db:
        record = db.get(Record, queued.json()['id'])
        assert record.payload['status'] == 'failed'
        assert 'reference_text' not in record.payload and 'reference_digest' not in record.payload


def test_admin_selects_local_qwen_for_new_jobs(env, monkeypatch):
    from backend.app import pixel_media
    app, admin, ip, _ = env
    monkeypatch.setattr(pixel_media, 'render_ready', lambda: True)
    monkeypatch.setattr(pixel_media, 'qwen_runtime', lambda: {
        'qwen_python': '/local/python', 'qwen_model_dir': '/local/model',
    }, raising=False)
    settings = admin.put('/api/settings', json={'pixel_media': {'enabled': True, 'clone_engine': 'qwen'}})
    assert settings.is_success, settings.text
    config = admin.get('/api/assets/pixel/config').json()
    assert config['clone_engine'] == 'qwen' and config['clone_available']
    draft = short_draft(admin, ip)
    clip = {'reference_audio': ('sample.wav', b'sample', 'audio/wav')}
    r = admin.post('/api/assets/pixel', data={'draft_id': draft['id'], 'version': draft['version'],
                   'voice': 'clone', 'authorized': 'true'}, files=clip)
    assert r.status_code == 202, r.text

    def generate(work, payload, stage):
        assert payload['clone_engine'] == 'qwen'
        assert payload['qwen_model_dir'] == '/local/model'
        assert payload['reference_audio'].endswith('reference.wav')
        for name, _ in pixel_media.OUTPUTS.values():
            (work / name).write_bytes(b'media')

    monkeypatch.setattr(pixel_media, 'generate', generate)
    assert pixel_media.run_once(app)
    assert admin.get('/api/assets/pixel', params={
        'draft_id': draft['id'], 'version': draft['version'],
    }).json()['job']['status'] == 'ready'


def test_regeneration_keeps_previous_render_and_validates_plan(env, monkeypatch):
    from backend.app import pixel_media

    app, client, ip, _ = env
    monkeypatch.setattr(pixel_media, 'render_ready', lambda: True)
    monkeypatch.setattr(pixel_media, 'lanshu_runtime_ready', lambda: True)
    assert client.put('/api/settings', json={'pixel_media': {'enabled': True}}).is_success
    draft = short_draft(client, ip)
    endpoint = '/api/assets/pixel'
    data = {'draft_id': draft['id'], 'version': draft['version'], 'voice': 'male'}
    assert client.post(endpoint, data={**data, 'scheme': 'lanshu', 'variant': 'unknown'}).status_code == 422
    catalog = client.get(endpoint + '/config').json()['schemes']
    lanshu = next(item for item in catalog if item['id'] == 'lanshu')
    assert sum(variant.get('available', True) for variant in lanshu['variants']) == 12

    payloads = []

    def render(work, payload, stage):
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
