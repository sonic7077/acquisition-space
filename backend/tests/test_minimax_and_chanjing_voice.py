"""Tests for MiniMax voice cloning and Chanjing personal voice integration."""
import io
import json
from pathlib import Path
import struct
import wave

from fastapi.testclient import TestClient
import httpx

from backend.app.integrations import minimax_tts
from backend.app.integrations.chanjing import ChanjingClient
from backend.app.main import create_app


def login(client, username, password):
    resp = client.post('/api/auth/login', json={'username': username, 'password': password})
    assert resp.status_code == 200, resp.text
    return client


def make_wav_bytes(seconds=0.3, rate=24000):
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as wf:
        wf.setparams((1, 2, rate, 0, 'NONE', 'not compressed'))
        frames = int(rate * seconds)
        wf.writeframes(struct.pack('<' + 'h' * frames, *([1200] * frames)))
    return buf.getvalue()


def make_approved_short_draft(client, ip_id):
    draft = client.post('/api/drafts', json={
        'ip_id': ip_id,
        'title': '买保险先看哪三处',
        'body': '很多家庭买保险容易踩坑。第一看保障责任，第二看免责条款，第三看续保条件。',
        'skill': 'original-video-writer',
    }).json()
    res = client.post(f"/api/drafts/{draft['id']}/approve", json={'version': draft['version']})
    assert res.status_code == 200, res.text
    return res.json()


def test_minimax_settings_check_clone_and_config(tmp_path, monkeypatch):
    app = create_app(tmp_path)
    admin = login(TestClient(app), 'admin', 'admin')

    # Reject non-HTTPS / forbidden metadata URLs
    bad = admin.put('/api/settings', json={'minimax_tts': {'base_url': 'http://169.254.169.254/v1', 'enabled': True}})
    assert bad.status_code == 422

    # Save valid MiniMax settings with encrypted API key
    saved = admin.put('/api/settings', json={
        'minimax_tts': {
            'base_url': 'https://api.minimaxi.com/v1',
            'api_key': 'sk-minimax-secret-12345',
            'group_id': '123456',
            'model': 'speech-2.8-hd',
            'enabled': True,
        },
    })
    assert saved.status_code == 200, saved.text
    mm_cfg = saved.json()['minimax_tts']
    assert mm_cfg['api_key_configured'] is True
    assert 'api_key' not in mm_cfg
    assert 'sk-minimax-secret-12345' not in saved.text

    # Mock MiniMax HTTP endpoints for check & clone
    calls = []

    def handler(request: httpx.Request):
        calls.append((request.method, request.url.path))
        assert request.headers.get('Authorization') == 'Bearer sk-minimax-secret-12345'
        if request.url.path.endswith('/get_voice'):
            return httpx.Response(200, json={
                'base_resp': {'status_code': 0, 'status_msg': 'success'},
                'voice_cloning': [{'voice_id': 'my_cloned_01', 'voice_name': '张伟主声音'}],
            })
        if request.url.path.endswith('/files/upload'):
            return httpx.Response(200, json={
                'base_resp': {'status_code': 0, 'status_msg': 'success'},
                'file': {'file_id': 987654321},
            })
        if request.url.path.endswith('/voice_clone'):
            body = json.loads(request.content.decode('utf-8'))
            assert body['file_id'] == 987654321
            return httpx.Response(200, json={
                'base_resp': {'status_code': 0, 'status_msg': 'success'},
                'input_sensitive': False,
            })
        return httpx.Response(404)

    orig_init = minimax_tts.MiniMaxTTSClient.__init__

    def patched_init(self, *args, **kwargs):
        kwargs['transport'] = httpx.MockTransport(handler)
        orig_init(self, *args, **kwargs)

    monkeypatch.setattr(minimax_tts.MiniMaxTTSClient, '__init__', patched_init)

    check = admin.post('/api/settings/minimax-tts/check')
    assert check.status_code == 200, check.text
    assert check.json()['ok'] is True
    assert check.json()['cloned_voices'][0]['voice_id'] == 'my_cloned_01'

    # Clone voice via multipart upload
    cloned = admin.post(
        '/api/settings/minimax-tts/clone',
        data={'voice_name': '张伟测试声', 'voice_id': 'zw_voice_001', 'authorized': 'true'},
        files={'reference_audio': ('sample.wav', make_wav_bytes(), 'audio/wav')},
    )
    assert cloned.status_code == 200, cloned.text
    assert cloned.json() == {'voice_id': 'zw_voice_001', 'voice_name': '张伟测试声'}

    # Non-admin cannot access MiniMax settings routes
    team = admin.post('/api/teams', json={'name': '一组'}).json()['id']
    admin.post('/api/users', json={
        'username': 'member1', 'name': '队员1', 'password': 'Password1234!',
        'role': 'member', 'team_id': team, 'ip_ids': [],
    })
    member = login(TestClient(app), 'member1', 'Password1234!')
    assert member.post('/api/settings/minimax-tts/check').status_code == 403

    # Config exposes minimax_available & configured default voice (no secret)
    cfg = admin.get('/api/assets/pixel/config').json()
    assert cfg['minimax_available'] is True
    assert cfg['minimax_voice_configured'] is True
    assert cfg['minimax_voice_name'] == '张伟测试声'
    assert 'sk-minimax' not in json.dumps(cfg)


def test_minimax_synthesize_narration_writes_wav_and_captions(tmp_path):
    wav_hex = make_wav_bytes(seconds=0.4).hex()

    def handler(request: httpx.Request):
        assert request.url.path.endswith('/t2a_v2')
        body = json.loads(request.content.decode('utf-8'))
        assert body['voice_setting']['voice_id'] == 'zw_voice_001'
        assert body['output_format'] == 'hex'
        return httpx.Response(200, json={
            'base_resp': {'status_code': 0, 'status_msg': 'success'},
            'data': {'audio': wav_hex, 'status': 2},
        })

    with minimax_tts.MiniMaxTTSClient(
        'sk-api-test-key',
        'https://api.minimaxi.com/v1',
        group_id='999999',
        transport=httpx.MockTransport(handler),
    ) as client:
        assert client._params() == {}
        seconds = client.synthesize_narration(
            tmp_path,
            '第一句讲保障责任。第二句讲免责条款。',
            'zw_voice_001',
        )
    assert seconds > 0
    assert (tmp_path / 'narration.wav').is_file()
    captions = json.loads((tmp_path / 'captions.json').read_text(encoding='utf-8'))
    assert len(captions) == 2
    assert captions[0][0] < captions[0][1] <= captions[1][0] < captions[1][1]


def test_chanjing_personal_voice_binding_and_enqueue(tmp_path, monkeypatch):
    app = create_app(tmp_path)
    admin = login(TestClient(app), 'admin', 'admin')
    ip = admin.post('/api/ips', json={'name': '保险顾问'}).json()
    draft = make_approved_short_draft(admin, ip['id'])

    # Configure Chanjing credentials & enable
    res = admin.put('/api/settings', json={
        'framevideo': {'enabled': True, 'app_id': 'cj-app-1', 'secret_key': 'cj-secret-1'},
        'minimax_tts': {'enabled': True, 'api_key': 'sk-mm-1', 'voice_id': 'mm_voice_01', 'voice_name': 'MiniMax默认'},
    })
    assert res.status_code == 200, res.text

    def chanjing_handler(request: httpx.Request):
        if request.url.path.endswith('/access_token'):
            return httpx.Response(200, json={'code': 0, 'data': {'access_token': 'tok-1', 'expire_in': 4102444800}})
        if request.url.path.endswith('/list_customised_audio'):
            body = json.loads(request.content.decode('utf-8'))
            assert body.get('source') == 1
            return httpx.Response(200, json={
                'code': 0,
                'data': {
                    'list': [
                        {
                            'id': 'C-VoiceClone-abc123',
                            'name': '声韵融合',
                            'status': 2,
                            'progress': 100,
                            'audio_path': 'https://res.chanjing.cc/sample.mp3',
                        },
                        {
                            'id': 'C-VoiceClone-pending',
                            'name': '制作中音色',
                            'status': 1,
                            'progress': 40,
                        },
                    ],
                    'page_info': {'page': 1, 'total_page': 1},
                },
            })
        if request.url.path.endswith('/customised_audio'):
            assert request.url.params.get('source') == '1'
            vid = request.url.params.get('id')
            if vid == 'C-VoiceClone-abc123':
                return httpx.Response(200, json={
                    'code': 0,
                    'data': {
                        'id': 'C-VoiceClone-abc123',
                        'name': '声韵融合',
                        'status': 2,
                        'audio_path': 'https://res.chanjing.cc/sample.mp3',
                    },
                })
            return httpx.Response(200, json={'code': 50000, 'msg': '不存在'})
        return httpx.Response(404)

    orig_cj_init = ChanjingClient.__init__

    def patched_cj_init(self, *args, **kwargs):
        kwargs['transport'] = httpx.MockTransport(chanjing_handler)
        orig_cj_init(self, *args, **kwargs)

    monkeypatch.setattr(ChanjingClient, '__init__', patched_cj_init)
    monkeypatch.setattr('backend.app.pixel_media.framevideo_runtime_ready', lambda: True)
    monkeypatch.setattr('backend.app.pixel_media.transition_runtime_ready', lambda: True)

    # Query catalog
    cat = admin.get('/api/settings/framevideo/voice/catalog?page=1')
    assert cat.status_code == 200, cat.text
    voices = cat.json()['voices']
    assert len(voices) == 2
    assert voices[0]['ready'] is True
    assert voices[0]['preview_url'] == 'https://res.chanjing.cc/sample.mp3'
    assert voices[1]['ready'] is False

    # Bind personal voice requires confirmation
    assert admin.put('/api/settings/framevideo/voice', json={'voice_id': 'C-VoiceClone-abc123', 'confirmed': False}).status_code == 422
    bound = admin.put('/api/settings/framevideo/voice', json={'voice_id': 'C-VoiceClone-abc123', 'confirmed': True})
    assert bound.status_code == 200, bound.text
    assert bound.json()['voice']['name'] == '声韵融合'

    # Pixel config unifies all voices under MiniMax audio and does not expose legacy Chanjing personal voice
    cfg = admin.get('/api/assets/pixel/config').json()
    assert cfg['personal_voice'] is None
    assert cfg['minimax_available'] is True

    # Legacy chanjing_self voice is rejected under unified audio
    rejected = admin.post('/api/assets/pixel', data={
        'draft_id': draft['id'],
        'version': str(draft['version']),
        'scheme': 'framevideo',
        'variant': 'presenter',
        'voice': 'chanjing_self',
        'transition_gender': 'female',
    })
    assert rejected.status_code == 422

    # Enqueue framevideo with unified default female voice
    job = admin.post('/api/assets/pixel', data={
        'draft_id': draft['id'],
        'version': str(draft['version']),
        'scheme': 'framevideo',
        'variant': 'presenter',
        'voice': 'female',
    })
    assert job.status_code == 202, job.text
    assert job.json()['voice'] == 'female'

    # Enqueue framevideo with unified cloned default voice on a second draft
    draft2 = make_approved_short_draft(admin, ip['id'])
    job2 = admin.post('/api/assets/pixel', data={
        'draft_id': draft2['id'],
        'version': str(draft2['version']),
        'scheme': 'framevideo',
        'variant': 'presenter',
        'voice': 'minimax',
        'use_saved_reference': 'true',
        'transition_gender': 'male',
    })
    assert job2.status_code == 202, job2.text
    assert job2.json()['voice'] == 'minimax'

    # Unbind legacy Chanjing personal voice still succeeds
    assert admin.delete('/api/settings/framevideo/voice').status_code == 200
    assert admin.get('/api/assets/pixel/config').json()['personal_voice'] is None
