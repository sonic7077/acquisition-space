from backend.app import pixel_media
from backend.app.integrations.chanjing import ChanjingClient
from backend.tests.test_pixel_media import env, short_draft


def test_person_binding_requires_official_ready_status(env, monkeypatch):
    _, admin, ip, users = env
    endpoint = '/api/settings/framevideo/person'
    assert admin.put('/api/settings', json={'framevideo': {
        'enabled': True, 'app_id': 'fixture-app', 'secret_key': 'fixture-secret',
    }, 'pixel_media': {'enabled': True}}).is_success
    status = 1

    def detail(self, method, path, **options):
        assert method == 'GET' and path == '/customised_person'
        assert options['params'] == {'id': 'C-owner', 'source': 1}
        return {'id': 'C-owner', 'name': '本人', 'status': status,
                'is_open': 1, 'width': 1080, 'height': 1920}, {}

    monkeypatch.setattr(ChanjingClient, '_call', detail)
    binding = {'person_id': 'C-owner', 'confirmed': True}
    assert users['member'].get(endpoint).status_code == 403
    assert admin.put(endpoint, json={**binding, 'confirmed': False}).status_code == 422
    assert admin.put(endpoint, json=binding).status_code == 409
    assert admin.get(endpoint).json()['person'] is None
    status = 2
    assert admin.put(endpoint, json=binding).json()['person']['name'] == '本人'
    assert admin.get(endpoint).json()['person']['id'] == 'C-owner'

    monkeypatch.setattr(pixel_media, 'render_ready', lambda: True)
    draft = short_draft(admin, ip)
    form = {'draft_id': draft['id'], 'version': draft['version'], 'voice': 'male',
            'scheme': 'pixel', 'variant': 'arcade', 'transition_person': 'self'}
    queued = admin.post('/api/assets/pixel', data=form)
    assert queued.status_code == 202, queued.text
    assert queued.json()['transition_person'] == 'self'

    assert admin.delete(endpoint).is_success
    assert admin.post('/api/assets/pixel', data=form).status_code == 409


def test_transition_upload_and_composition_keep_original_audio(tmp_path, monkeypatch):
    import hashlib
    import json
    import shutil
    import subprocess

    import httpx
    import pytest

    from backend.app import pixel_media

    if not (shutil.which('ffmpeg') and shutil.which('ffprobe')):
        pytest.skip('FFmpeg is required to verify the transition render')

    def ffmpeg(*args):
        return subprocess.check_output(['ffmpeg', '-v', 'error', '-nostdin', *map(str, args)])

    ffmpeg('-f', 'lavfi', '-i', 'color=blue:s=320x240:r=25:d=5.96',
           '-f', 'lavfi', '-i', 'sine=frequency=440:duration=5.96', '-c:v', 'libx264',
           '-threads', 2, '-c:a', 'aac', tmp_path / 'video.mp4')
    ffmpeg('-f', 'lavfi', '-i', 'color=red:s=120x180:r=25:d=3', '-c:v', 'libx264',
           '-threads', 2, tmp_path / 'fixture.mp4')
    ffmpeg('-i', tmp_path / 'video.mp4', '-ar', 16000, '-ac', 1, '-t', 3,
           tmp_path / 'narration.wav')
    (tmp_path / 'captions.json').write_text(json.dumps([[0, 1.5, '先看'], [1.5, 3, '再看']]))

    def audio_hash():
        data = ffmpeg('-i', tmp_path / 'video.mp4', '-map', '0:a:0', '-c', 'copy', '-f', 'adts', '-')
        return hashlib.sha256(data).digest()

    def frame(time, x, y):
        return ffmpeg('-ss', time, '-i', tmp_path / 'video.mp4', '-frames:v', 1,
                      '-vf', f'crop=2:2:{x}:{y}', '-pix_fmt', 'rgb24', '-f', 'rawvideo', '-')[0:3]

    routes = []

    def official(request):
        path = request.url.path
        routes.append(path)
        if request.method == 'PUT':
            import wave
            assert request.url.host == 'chanjing-prod.oss-cn-shanghai.aliyuncs.com'
            assert 'access_token' not in request.headers
            assert request.content == (tmp_path / 'presenter.wav').read_bytes()
            with wave.open(str(tmp_path / 'presenter.wav'), 'rb') as audio:
                assert audio.getnframes() / audio.getframerate() == 3
            return httpx.Response(200)
        if path == '/sample.mp4':
            assert 'access_token' not in request.headers
            content = (tmp_path / 'fixture.mp4').read_bytes()
            return httpx.Response(200, headers={'content-type': 'video/mp4', 'content-length': str(len(content))},
                                  stream=httpx.ByteStream(content))
        if path.endswith('/create_upload_url'):
            assert request.url.params['service'] == 'make_video_audio'
        if path.endswith('/create_video'):
            body = json.loads(request.content)
            assert 'source' not in body and body['person']['id'] == 'female-fixture'
            assert body['audio'] == {'type': 'audio', 'volume': 100, 'file_id': 'remote-audio'}
            assert body['add_compliance_watermark'] is True
        value = {
            '/access_token': {'access_token': 'fixture-token', 'expire_in': 1_900_000_000},
            '/list_common_dp': {'list': [
                {'id': f'{gender}-fixture', 'name': gender, 'gender': gender,
                 'figures': [{'type': 'half_body', 'width': 120, 'height': 180}]}
                for gender in ('male', 'female')
            ]},
            '/common/create_upload_url': {'file_id': 'remote-audio', 'mime_type': 'audio/x-wav',
                                          'sign_url': 'https://chanjing-prod.oss-cn-shanghai.aliyuncs.com/upload'},
            '/common/file_detail': {'status': 1},
            '/create_video': 'remote-video',
            '/video': {'queue_status': 'completed', 'duration': 3,
                       'video_url': 'https://res.chanjing.cc/sample.mp4'},
        }[path.removeprefix('/open/v1')]
        return httpx.Response(200, json={'code': 0, 'data': value})

    original_audio = audio_hash()
    original_session = pixel_media.chanjing_session

    def session(client, credentials, stage, checkpoint):
        return original_session(lambda *args, **kwargs: client(
            *args, **kwargs, sleep=lambda _: None, transport=httpx.MockTransport(official)),
            credentials, stage, checkpoint)

    monkeypatch.setattr(pixel_media, 'chanjing_session', session)
    pixel_media.generate_transition(tmp_path, {'voice': 'clone', 'transition_gender': 'female', 'scheme': 'lanshu', 'variant': 'notebook'},
                                   lambda *_: None, lambda *_: None, ('fixture-app', 'fixture-secret'))
    assert routes == ['/open/v1/access_token', '/open/v1/list_common_dp', '/open/v1/common/create_upload_url',
                      '/upload', '/open/v1/common/file_detail', '/open/v1/create_video', '/open/v1/video',
                      '/sample.mp4']
    assert audio_hash() == original_audio
    def red(time, x, y):
        r, g, b = frame(time, x, y)
        return r > 180 and max(g, b) < 60

    assert red('0.3', 270, 132)
    assert red('1.70', 272, 94)
    assert red('2.95', 284, 36)
    assert not red('2.95', 272, 94)
    assert not red('2.95', 260, 12)
    assert frame('2.95', 140, 110)[2] > 180
    assert red('5.90', 284, 36)


def test_completed_transition_recovers_same_job_without_resubmitting(env, monkeypatch):
    from backend.app import pixel_media, pixel_voice
    from backend.tests.test_pixel_media import short_draft

    app, admin, ip, users = env
    draft = short_draft(admin, ip)
    monkeypatch.setattr(pixel_media, 'lanshu_runtime_ready', lambda: True)
    monkeypatch.setattr(pixel_media, 'transition_runtime_ready', lambda: True)
    monkeypatch.setattr(pixel_media, 'clone_runtime', lambda engine: {'spark_python': 'test-python'})
    user_id = admin.get('/api/auth/me').json()['id']
    pixel_voice.save_reference(app, user_id, b'RIFFsample', '本人录音。')
    assert admin.put('/api/settings', json={
        'framevideo': {'enabled': True, 'app_id': 'fixture-app', 'secret_key': 'fixture-key'},
        'pixel_media': {'enabled': True, 'clone_engine': 'spark'},
    }).is_success
    route = '/api/assets/pixel'
    form = {'draft_id': draft['id'], 'version': draft['version'], 'voice': 'female',
            'scheme': 'lanshu', 'variant': 'notebook', 'transition_person': 'public'}
    assert admin.post(route, data={**form, 'voice': 'clone'}).status_code == 422
    form.update(voice='clone', use_saved_reference='true', transition_gender='female')
    job = admin.post(route, data=form)
    assert job.status_code == 202, job.text
    assert job.json()['transition_gender'] == 'female' and job.json()['saved_voice'] is True
    key = job.json()['id']

    def local(work, payload, stage):
        assert (work / 'reference.wav').read_bytes() == b'RIFFsample'
        assert payload['voice'] == 'clone' and payload['transition_gender'] == 'female'
        for filename in ('narration.wav', 'captions.json', 'video.mp4', 'cover-portrait.png', 'cover-landscape.png'):
            (work / filename).write_bytes(filename.encode())

    def cloud(work, payload, stage, checkpoint, credentials):
        checkpoint('video', 'submitted', 'full-length-avatar')
        checkpoint('video', 'completed', None)
        (work / 'video.mp4').replace(work / 'explainer-source.mp4')
        (work / 'presenter-source.mp4').write_bytes(b'original avatar')
        raise pixel_media.RenderError('本地合成中断')

    monkeypatch.setattr(pixel_media, 'generate', local)
    monkeypatch.setattr(pixel_media, 'generate_transition', cloud)
    assert pixel_media.run_once(app)
    view = admin.get(route, params={'draft_id': draft['id'], 'version': draft['version']}).json()['job']
    assert view['recoverable'] and view['video_task_id'] == 'full-length-avatar'
    assert admin.post(route, data={**form, 'replace_job_id': key}).status_code == 409
    assert users['member'].post(f'{route}/{key}/recover').status_code == 403

    def compose(work, payload, stage):
        assert (work / 'presenter-source.mp4').read_bytes() == b'original avatar'
        assert (work / 'explainer-source.mp4').read_bytes() == b'video.mp4'
        (work / 'video.mp4').write_bytes(b'recovered composite')

    monkeypatch.setattr(pixel_media, 'compose_transition', compose)
    assert admin.post(f'{route}/{key}/recover').json()['id'] == key
    assert pixel_media.run_once(app)
    assert admin.get(f'{route}/{key}/video').content == b'recovered composite'
