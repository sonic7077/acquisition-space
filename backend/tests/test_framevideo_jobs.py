import sys


import pytest
from backend.app import pixel_media
from backend.app.db import Record
from backend.app.integrations import chanjing
from backend.tests.test_pixel_media import env, short_draft


def test_framevideo_runs_through_draft_worker_and_attachment(env, monkeypatch):
    app, client, ip, users = env
    draft = short_draft(client, ip)
    monkeypatch.setattr(pixel_media, 'framevideo_runtime_ready', lambda: True)
    path = '/api/assets/pixel'
    form = {'draft_id': draft['id'], 'version': draft['version'], 'scheme': 'framevideo',
            'variant': 'presenter', 'voice': 'female'}
    assert client.post(path, data=form).status_code == 409
    patch = {
        'framevideo': {'enabled': True, 'app_id': 'worker-app', 'secret_key': 'worker-key'},
        'minimax_tts': {'enabled': True, 'api_key': 'sk-test-audio'},
    }
    assert users['member'].put('/api/settings', json=patch).status_code == 403
    assert client.put('/api/settings', json=patch).is_success
    config = client.get(path + '/config').json()
    mode = next(s for s in config['schemes'] if s['id'] == 'framevideo')
    assert config['enabled'] and config['framevideo_runtime_ready']
    assert mode['variants'][0]['available']
    assert client.post(path, data={**form, 'voice': 'clone'}).status_code == 422
    assert users['member'].post(path, data=form).status_code == 403

    response = client.post(path, data=form)
    assert response.status_code == 202, response.text
    job = response.json()
    assert client.post(path, data=form).json()['id'] == job['id']

    def render(work, payload, stage, checkpoint, *, credentials, **_kwargs):
        assert payload['body'] == draft['body'] and payload['voice'] == 'female'
        assert credentials == ('worker-app', 'worker-key')
        checkpoint('audio', 'submitted', 'fixture-tts')
        stage('presenting', 45)
        query = client.get(path, params={'draft_id': draft['id'], 'version': draft['version']})
        assert query.json()['job']['status'] == 'presenting'
        checkpoint('audio', 'completed', None)
        checkpoint('video', 'completed', 'fixture-video')
        for filename, _ in pixel_media.OUTPUTS.values():
            (work / filename).write_bytes(b'compositor fixture')

    monkeypatch.setattr(pixel_media, 'generate_framevideo', render)
    assert pixel_media.run_once(app)
    attach = client.post(f"{path}/{job['id']}/attach", json={'cover': 'portrait'})
    assert attach.is_success, attach.text
    assert {row['filename'] for row in client.get('/api/assets').json()} >= {
        '数字人口播.mp4', '数字人封面-3x4.png',
    }


def test_framevideo_uncertain_submission_blocks_duplicate_paid_jobs(env, monkeypatch):
    app, client, ip, _ = env
    draft = short_draft(client, ip)
    monkeypatch.setattr(pixel_media, 'framevideo_runtime_ready', lambda: True)
    assert client.put('/api/settings', json={
        'framevideo': {'enabled': True, 'app_id': 'worker-app', 'secret_key': 'worker-key'},
        'minimax_tts': {'enabled': True, 'api_key': 'sk-test-audio'},
    }).is_success
    path = '/api/assets/pixel'
    form = {'draft_id': draft['id'], 'version': draft['version'], 'scheme': 'framevideo',
            'voice': 'male'}
    job = client.post(path, data=form).json()

    def interrupted(work, payload, stage, checkpoint, *, credentials, **_kwargs):
        checkpoint('video', 'submitted', 'fixture-video')
        raise pixel_media.RenderError('任务状态未知')

    monkeypatch.setattr(pixel_media, 'generate_framevideo', interrupted)
    assert pixel_media.run_once(app)
    duplicate = client.post(path, data={**form, 'replace_job_id': job['id']})
    assert duplicate.status_code == 409 and 'fixture-video' in duplicate.json()['detail']


def test_renderer_subprocess_receives_runtime_paths_without_cloud_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv('FRAMEVIDEO_RUNTIME_DIR', '/test/framevideo')
    monkeypatch.setenv('FRAMEVIDEO_BROWSER_PATH', '/test/chromium')
    monkeypatch.setenv('CHANJING_SECRET_KEY', 'test-fixture')
    check = """import os
assert os.environ.get('FRAMEVIDEO_RUNTIME_DIR') == '/test/framevideo'
assert os.environ.get('FRAMEVIDEO_BROWSER_PATH') == '/test/chromium'
assert 'CHANJING_SECRET_KEY' not in os.environ
"""
    pixel_media.run_command([sys.executable, '-c', check], tmp_path, 5, '运行环境传递失败')


def test_framevideo_admin_credentials_are_encrypted_and_used_for_connection_check(env, monkeypatch):
    app, client, _, users = env
    monkeypatch.setattr(chanjing, 'local_values', lambda: ('environment-app', 'environment-key'))
    observed = []
    monkeypatch.setattr(chanjing.ChanjingClient, 'check_connection',
                        lambda service: observed.append((service._app_id, service._secret)))
    uri = '/api/settings/framevideo/check'
    assert users['member'].post(uri).status_code == 403
    assert client.post(uri).json() == {'ok': True}
    response = client.put('/api/settings', json={
        'framevideo': {'enabled': True, 'app_id': 'configured-app', 'secret_key': 'configured-key'},
    })
    assert response.status_code == 200
    assert response.json()['framevideo'] == {
        'enabled': True, 'app_id': 'configured-app', 'secret_key_configured': True,
    }
    with app.state.Session() as db:
        saved = db.get(Record, 'system-settings').payload['framevideo']
        assert 'secret_key' not in saved and saved['secret_key_encrypted'] != 'configured-key'
    assert client.post(uri).json() == {'ok': True}
    assert observed == [('environment-app', 'environment-key'), ('configured-app', 'configured-key')]
    assert client.put('/api/settings', json={'framevideo': {'enabled': False}}).is_success
    assert client.get('/api/settings').json()['framevideo']['secret_key_configured']
    assert client.put('/api/settings', json={'framevideo': {'secret_key': None}}).is_success
    assert client.post(uri).status_code == 409
    assert len(observed) == 2


def test_completed_cloud_video_can_be_recovered_without_resubmitting(env, monkeypatch):
    app, client, ip, users = env
    draft = short_draft(client, ip)
    monkeypatch.setattr(pixel_media, 'framevideo_runtime_ready', lambda: True)
    assert client.put('/api/settings', json={
        'framevideo': {'enabled': True, 'app_id': 'worker-app', 'secret_key': 'worker-key'},
        'minimax_tts': {'enabled': True, 'api_key': 'sk-test-audio'},
    }).is_success
    path = '/api/assets/pixel'
    form = {'draft_id': draft['id'], 'version': draft['version'], 'scheme': 'framevideo', 'voice': 'female'}
    key = client.post(path, data=form).json()['id']

    def interrupted(work, payload, stage, checkpoint, *, credentials, **_kwargs):
        checkpoint('audio', 'submitted', 'fixture-tts')
        checkpoint('audio', 'completed', None)
        checkpoint('video', 'submitted', 'fixture-video')
        checkpoint('video', 'completed', None)
        (work / 'narration.wav').write_bytes(b'original audio')
        (work / 'presenter-source.mp4').write_bytes(b'original video')
        stage('rendering', 80)
        raise pixel_media.RenderError('本地渲染失败')

    monkeypatch.setattr(pixel_media, 'generate_framevideo', interrupted)
    assert pixel_media.run_once(app)
    job = client.get(path, params={'draft_id': draft['id'], 'version': draft['version']}).json()['job']
    assert job['status'] == 'failed'
    assert job['recoverable'] and job['video_task_id'] == 'fixture-video'
    assert client.post(path, data={**form, 'replace_job_id': key}).status_code == 409
    assert users['member'].post(f'{path}/{key}/recover').status_code == 403

    def compose(work, payload, stage):
        assert (work / 'narration.wav').read_bytes() == b'original audio'
        assert (work / 'presenter-source.mp4').read_bytes() == b'original video'
        for filename, _ in pixel_media.OUTPUTS.values():
            (work / filename).write_bytes(b'recovered output')

    def fail_if_called(*args, **kwargs):
        pytest.fail('recovery must use cached media without submitting or querying cloud API')

    monkeypatch.setattr(pixel_media, 'generate_framevideo', fail_if_called)
    monkeypatch.setattr(chanjing.ChanjingClient, '_call', fail_if_called)
    monkeypatch.setattr(pixel_media, 'compose_framevideo', compose)
    first = client.post(f'{path}/{key}/recover')
    assert first.status_code == 202 and first.json()['id'] == key
    assert client.post(f'{path}/{key}/recover').json() == first.json()
    assert pixel_media.run_once(app)
    assert client.get(f'{path}/{key}/video').content == b'recovered output'
    assert client.post(f'{path}/{key}/attach', json={'cover': 'portrait'}).is_success


def test_framevideo_accepts_selected_public_avatar_for_direct_and_agent(env, monkeypatch):
    app, client, ip, _ = env
    draft = short_draft(client, ip)
    monkeypatch.setattr(pixel_media, 'framevideo_runtime_ready', lambda: True)
    assert client.put('/api/settings', json={
        'framevideo': {'enabled': False, 'app_id': 'worker-app', 'secret_key': 'worker-key'},
        'chanjing_agent': {'enabled': True},
        'minimax_tts': {'enabled': True, 'api_key': 'sk-test-audio'},
    }).is_success
    monkeypatch.setattr(chanjing.ChanjingClient, 'transition_people', lambda self: [
        {'id': 'pub-f1', 'name': '晓洁', 'gender': 'female', 'thumbnail': 'https://res.chanjing.cc/f1.png'},
    ])
    avatars = client.get('/api/assets/pixel/public-avatars')
    assert avatars.status_code == 200 and avatars.json()[0]['id'] == 'pub-f1'

    seen = []

    def render(work, payload, stage, checkpoint, *, credentials, **_kwargs):
        seen.append((payload['variant'], payload['voice'], payload.get('public_avatar_id')))
        for filename, _ in pixel_media.OUTPUTS.values():
            (work / filename).write_bytes(b'ok')

    monkeypatch.setattr(pixel_media, 'generate_framevideo', render)
    res = client.post('/api/assets/pixel', data={
        'draft_id': draft['id'], 'version': draft['version'], 'scheme': 'framevideo',
        'variant': 'agent', 'voice': 'female', 'public_avatar_id': 'pub-f1',
    })
    assert res.status_code == 202 and res.json()['public_avatar_id'] == 'pub-f1'
    assert pixel_media.run_once(app)
    assert seen == [('agent', 'female', 'pub-f1')]
