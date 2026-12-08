import base64
from io import BytesIO
import json

import httpx
from PIL import Image

from backend.app import pixel_media
from backend.app.integrations import video_covers
from backend.tests.test_pixel_media import env, short_draft


def test_video_survives_cover_failure_and_retries_without_rerender(env, monkeypatch):
    app, admin, ip, users = env
    monkeypatch.setattr(pixel_media, 'lanshu_runtime_ready', lambda: True)
    config = {'base_url': 'https://images.example/v1', 'model': 'fixture-image', 'api_key': 'cover-secret', 'enabled': True}
    assert users['member'].put('/api/settings', json={'image_generation': config}).status_code == 403
    result = admin.put('/api/settings', json={'pixel_media': {'enabled': True}, 'image_generation': config})
    assert result.is_success and result.json()['image_generation']['api_key_configured'] is True
    assert 'cover-secret' not in result.text
    draft = short_draft(admin, ip)

    attempts = []

    def handle(request):
        payload = json.loads(request.content)
        assert request.url.path == '/v1/images/generations'
        assert request.headers['Authorization'] == 'Bearer cover-secret'
        assert payload['quality'] == 'high' and payload['model'] == 'fixture-image'
        assert draft['body'] in payload['prompt']
        attempts.append(payload['size'])
        if len(attempts) == 1:
            return httpx.Response(503)
        raw = BytesIO()
        size = tuple(map(int, payload['size'].split('x')))
        Image.new('RGB', size, '#124768').save(raw, format='PNG')
        return httpx.Response(200, json={'data': [{'b64_json': base64.b64encode(raw.getvalue()).decode()}]})

    original = video_covers.generate
    monkeypatch.setattr(video_covers, 'generate',
                        lambda *args: original(*args, transport=httpx.MockTransport(handle)))

    renders = []

    def generate(work, payload, stage):
        assert payload['external_covers'] is True
        renders.append(payload['variant'])
        (work / 'video.mp4').write_bytes(b'unchanged video')

    monkeypatch.setattr(pixel_media, 'generate', generate)
    query = {'draft_id': draft['id'], 'version': draft['version']}
    route = '/api/assets/pixel'
    job = admin.post(route, data={**query, 'voice': 'male', 'scheme': 'lanshu', 'variant': 'notebook'}).json()
    media = f"{route}/{job['id']}"
    assert pixel_media.run_once(app)
    status = admin.get(route, params=query).json()['job']
    assert status['status'] == 'ready' and 'HTTP 503' in status['cover_error']
    assert admin.get(media + '/video').content == b'unchanged video'
    assert admin.post(media + '/attach', json={'cover': 'portrait'}).status_code == 409
    assert admin.post(media + '/covers').status_code == 202
    assert admin.get(media + '/video').content == b'unchanged video'
    assert admin.post(media + '/covers').status_code == 409
    assert pixel_media.run_once(app)
    status = admin.get(route, params=query).json()['job']
    assert status['status'] == 'ready' and status['cover_source'] == 'image_api' and not status['cover_error']
    assert renders == ['notebook']
    assert attempts == ['1024x1536', '1024x1536', '1536x1024']
    for kind, dimensions in (('portrait', (900, 1200)), ('landscape', (1200, 900))):
        with Image.open(BytesIO(admin.get(media + '/' + kind).content)) as cover:
            assert cover.size == dimensions
    assert admin.post(media + '/attach', json={'cover': 'portrait'}).status_code == 200
