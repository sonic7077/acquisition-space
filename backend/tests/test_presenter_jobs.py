from io import BytesIO
import wave

from PIL import Image
import pytest

from backend.app import pixel_media
from backend.app.db import Record
from backend.tests.test_pixel_media import env, short_draft


def enable(client):
    assert client.put('/api/settings', json={'pixel_media': {'enabled': True}}).is_success
    return client.put('/api/settings', json={'presenter': {'enabled': True}})


def form(draft):
    return {'draft_id': draft['id'], 'version': 1, 'scheme': 'lanshu', 'variant': 'presenter',
            'voice': 'female', 'presenter_authorized': 'true'}


def audio_file(work, seconds=1):
    path = work / 'narration.wav'
    with wave.open(str(path), 'wb') as audio:
        audio.setparams((1, 2, 16_000, 0, 'NONE', 'not compressed'))
        audio.writeframes(b'\x0b\x01' * 16_000 * seconds)
    return path.read_bytes()


@pytest.fixture
def picture():
    png = BytesIO()
    Image.new('RGB', (300, 400), color='white').save(png, format='PNG')
    return {'presenter_image': ('face.png', png.getvalue())}


@pytest.fixture
def ready(monkeypatch):
    monkeypatch.setattr(pixel_media, 'render_ready', lambda: True)
    monkeypatch.setattr(pixel_media, 'presenter_runtime_ready', lambda: True, raising=False)


def test_presenter_needs_admin_switch_and_runtime(ready, env, monkeypatch):
    app, client, ip, users = env
    def lookup():
        cfg = client.get('/api/assets/pixel/config').json()
        return next(v for s in cfg['schemes'] for v in s['variants'] if v['id'] == 'presenter')
    assert lookup()['available'] is False
    res = enable(client)
    assert res.is_success, res.text
    assert lookup()['available'] is True and lookup()['aspect'] == '9:16'
    assert users['member'].put('/api/settings', json={'presenter': {'enabled': False}}).status_code == 403
    monkeypatch.setattr(pixel_media, 'presenter_runtime_ready', lambda: False)
    assert lookup()['available'] is False
    draft = short_draft(client, ip)
    blocked = client.post('/api/assets/pixel', data=form(draft))
    assert blocked.status_code == 409 and '本机' in blocked.json()['detail']


def test_presenter_validates_consent_and_image_privacy(ready, env, picture):
    app, client, ip, _ = env
    draft = short_draft(client, ip)
    assert enable(client).is_success
    data = form(draft)
    assert client.post('/api/assets/pixel', data={**data, 'presenter_authorized': 'false'}, files=picture).status_code == 422
    assert client.post('/api/assets/pixel', data=data).status_code == 422
    assert client.post('/api/assets/pixel', data=data,
                       files={'presenter_image': ('face.png', b'broken')}).status_code == 422
    response = client.post('/api/assets/pixel', data=data, files=picture)
    assert response.status_code == 202, response.text
    key = response.json()['id']
    folder = pixel_media.job_root(app, key)
    with Image.open(folder / 'presenter-image.jpg') as img:
        assert img.format == 'JPEG' and img.size == (300, 400)
    with app.state.Session() as db:
        assert db.get(Record, key).payload['presenter_authorized'] is True
    assert client.get('/api/assets/pixel/' + key + '/photo').status_code in (404, 422)
    assert client.post('/api/assets/pixel', data={**data, 'variant': 'editorial'}, files=picture).status_code == 422


def test_presenter_drives_current_narration_then_attaches_verified_outputs(ready, env, picture, monkeypatch):
    app, client, ip, users = env
    draft = short_draft(client, ip)
    assert enable(client).is_success
    observed = []
    locked_audio = b''

    def narration(work, payload):
        nonlocal locked_audio
        assert payload['body'] == draft['body']
        locked_audio = audio_file(work)
        (work / 'captions.json').write_text('[]')

    def run(command, work, timeout, error, progress=None):
        program = command[1].split('/')[-1]
        with app.state.Session() as db:
            row = db.get(Record, key)
            observed.append((program, row.payload['status']))
        if program == 'lanshu_portrait_runtime.py':
            audio = command[command.index('--audio') + 1]
            assert audio == str(work / 'narration.wav')
            assert (work / 'narration.wav').read_bytes() == locked_audio
            assert (work / 'presenter-image.jpg').is_file()
            (work / 'presenter-source.mp4').write_bytes(b'actual portrait result fixture')
        elif program == 'lanshu_presenter.py':
            assert (work / 'presenter-source.mp4').read_bytes() == b'actual portrait result fixture'
            for filename, _ in pixel_media.OUTPUTS.values():
                (work / filename).write_bytes(b'local output')
        else:
            pytest.fail(program)

    monkeypatch.setattr(pixel_media, 'generate_narration', narration, raising=False)
    monkeypatch.setattr(pixel_media, 'run_command', run)
    response = client.post('/api/assets/pixel', data=form(draft), files=picture)
    assert response.status_code == 202, response.text
    key = response.json()['id']
    assert pixel_media.run_once(app)
    assert observed == [('lanshu_portrait_runtime.py', 'presenting'), ('lanshu_presenter.py', 'rendering')]
    base = f'/api/assets/pixel/{key}'
    assert users['member'].get(base + '/video').status_code == 403
    attached = client.post(base + '/attach', json={'cover': 'portrait'})
    assert attached.is_success and attached.json()['status'] == 'attached', attached.text
    assert {p.name for p in pixel_media.job_root(app, key).iterdir()} == {v[0] for v in pixel_media.OUTPUTS.values()}
    assert {x['filename'] for x in client.get('/api/assets').json()} >= {'蓝书数字人口播.mp4', '蓝书数字人封面-3x4.png'}


def test_invalidated_draft_does_not_start_portrait_model(ready, env, picture, monkeypatch):
    app, client, ip, _ = env
    draft = short_draft(client, ip)
    assert enable(client).is_success
    response = client.post('/api/assets/pixel', data=form(draft), files=picture)
    assert response.status_code == 202, response.text
    assert client.patch('/api/drafts/' + draft['id'], json={'version': 1, 'body': '这一版已被修改。'}).is_success
    monkeypatch.setattr(pixel_media, 'generate', lambda *a: pytest.fail('stale draft was rendered'))
    assert pixel_media.run_once(app)
    with app.state.Session() as db:
        assert db.get(Record, response.json()['id']).payload['status'] == 'failed'
    assert not pixel_media.job_root(app, response.json()['id']).exists()


def test_long_narration_remains_unpublished_without_model_work(ready, env, picture, monkeypatch):
    app, client, ip, _ = env
    assert enable(client).is_success
    draft = short_draft(client, ip)
    response = client.post('/api/assets/pixel', data=form(draft), files=picture)
    assert response.status_code == 202, response.text
    monkeypatch.setattr(pixel_media, 'generate_narration', lambda work, _: audio_file(work, 61))
    monkeypatch.setattr(pixel_media, 'run_command', lambda *args: pytest.fail('over-limit narration reached model'))
    assert pixel_media.run_once(app)
    result = client.get('/api/assets/pixel', params={'draft_id': draft['id'], 'version': 1}).json()['job']
    assert result['status'] == 'failed' and '60 秒' in result['error']
    assert client.get('/api/assets').json() == []
