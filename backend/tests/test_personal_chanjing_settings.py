"""Tests for per-user isolated Chanjing digital human settings & avatar bindings."""
from fastapi.testclient import TestClient

from backend.app import chanjing_person, pixel_media
from backend.app.main import create_app


def _login(client: TestClient, username: str, password: str):
    res = client.post('/api/auth/login', json={'username': username, 'password': password})
    assert res.status_code == 200, res.text


def _create_member(client: TestClient, username: str, name: str, password: str):
    res = client.post('/api/users', json={
        'username': username,
        'name': name,
        'password': password,
        'role': 'member',
        'active': True,
    })
    assert res.status_code == 200, res.text
    return res.json()


def test_personal_chanjing_settings_strictly_isolated_per_user(tmp_path, monkeypatch):
    app = create_app(str(tmp_path / 'data'))
    monkeypatch.setattr(pixel_media, 'framevideo_runtime_ready', lambda: True)
    monkeypatch.setattr(pixel_media, 'framevideo_runtime_status', lambda: {'ready': True, 'mode': 'builtin'})

    with TestClient(app) as admin_client:
        _login(admin_client, 'admin', 'admin')
        _create_member(admin_client, 'alice', '爱丽丝', 'alice1234567')
        _create_member(admin_client, 'bob', '鲍勃', 'bob123456789')

    with TestClient(app) as alice, TestClient(app) as bob:
        _login(alice, 'alice', 'alice1234567')
        _login(bob, 'bob', 'bob123456789')

        # Initial state: neither has personal config nor system config
        st_a = alice.get('/api/my/chanjing-settings')
        assert st_a.status_code == 200
        body_a = st_a.json()
        assert body_a['credential_source'] == 'none'
        assert body_a['personal_config']['app_id'] == ''
        assert body_a['personal_config']['secret_key_configured'] is False
        assert body_a['personal_config']['enabled'] is False
        assert body_a['person'] is None

        # Reject enabling without complete credentials
        bad = alice.put('/api/my/chanjing-settings', json={'app_id': 'alice-app', 'enabled': True})
        assert bad.status_code == 422

        # Alice saves her own Chanjing credentials
        saved = alice.put('/api/my/chanjing-settings', json={
            'app_id': 'alice-app-01',
            'secret_key': 'alice-secret-xyz',
            'enabled': True,
        })
        assert saved.status_code == 200, saved.text
        saved_json = saved.json()
        assert saved_json['credential_source'] == 'personal'
        assert saved_json['personal_config']['app_id'] == 'alice-app-01'
        assert saved_json['personal_config']['secret_key_configured'] is True
        assert saved_json['personal_config']['enabled'] is True
        # Secret must NEVER be returned
        assert 'alice-secret-xyz' not in saved.text
        assert 'secret_key_encrypted' not in saved.text

        # Alice's pixel config immediately picks up her personal Chanjing credentials
        pix_a = alice.get('/api/assets/pixel/config')
        assert pix_a.status_code == 200
        assert pix_a.json()['chanjing_credential_source'] == 'personal'
        assert pix_a.json()['framevideo_runtime_ready'] is True

        # Bob is completely isolated from Alice's credentials
        st_b = bob.get('/api/my/chanjing-settings')
        assert st_b.status_code == 200
        assert st_b.json()['credential_source'] == 'none'
        assert st_b.json()['personal_config']['app_id'] == ''
        assert st_b.json()['personal_config']['secret_key_configured'] is False

        pix_b = bob.get('/api/assets/pixel/config')
        assert pix_b.status_code == 200
        assert pix_b.json()['chanjing_credential_source'] == 'none'
        assert pix_b.json()['framevideo_runtime_ready'] is False

        # Updating enabled/app_id without passing secret_key preserves existing encrypted secret
        upd = alice.put('/api/my/chanjing-settings', json={
            'app_id': 'alice-app-01',
            'enabled': False,
        })
        assert upd.status_code == 200
        assert upd.json()['personal_config']['secret_key_configured'] is True
        assert upd.json()['personal_config']['enabled'] is False
        assert upd.json()['credential_source'] == 'none'

        # Re-enable without re-entering secret_key
        reen = alice.put('/api/my/chanjing-settings', json={
            'app_id': 'alice-app-01',
            'enabled': True,
        })
        assert reen.status_code == 200
        assert reen.json()['credential_source'] == 'personal'

        # Clearing secret disables personal override
        cleared = alice.delete('/api/my/chanjing-settings/secret')
        assert cleared.status_code == 200
        assert cleared.json()['personal_config']['secret_key_configured'] is False
        assert cleared.json()['personal_config']['enabled'] is False
        assert cleared.json()['credential_source'] == 'none'


def test_personal_chanjing_check_and_person_binding_flow(tmp_path, monkeypatch):
    app = create_app(str(tmp_path / 'data'))
    monkeypatch.setattr(pixel_media, 'framevideo_runtime_ready', lambda: True)
    monkeypatch.setattr(pixel_media, 'framevideo_runtime_status', lambda: {'ready': True, 'mode': 'builtin'})

    seen_creds = []

    class FakeChanjingClient:
        def __init__(self, app_id, secret_key):
            self.app_id = app_id
            self.secret_key = secret_key
            seen_creds.append((app_id, secret_key))

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def _safe(self, value):
            return str(value or '').strip()

        def check_connection(self):
            assert self.app_id == 'alice-app-check'
            assert self.secret_key == 'alice-sec-check'
            return True

        def _call(self, method, path, **kwargs):
            if path == '/list_customised_person':
                return ({
                    'list': [
                        {'id': 'pers_alice_1', 'name': '爱丽丝分身', 'status': 2, 'is_open': 1, 'width': 1080, 'height': 1920},
                        {'id': 'pers_alice_2', 'name': '制作中分身', 'status': 1, 'is_open': 0, 'width': 0, 'height': 0},
                    ],
                    'page_info': {'total_page': 1},
                }, None)
            if path == '/customised_person':
                return ({
                    'id': 'pers_alice_1',
                    'name': '爱丽丝分身',
                    'status': 2,
                    'is_open': 1,
                    'width': 1080,
                    'height': 1920,
                }, None)
            raise AssertionError(f'Unexpected call: {method} {path}')

    monkeypatch.setattr(chanjing_person, 'ChanjingClient', FakeChanjingClient)

    with TestClient(app) as admin_client:
        _login(admin_client, 'admin', 'admin')
        _create_member(admin_client, 'alice', '爱丽丝', 'alice1234567')
        _create_member(admin_client, 'bob', '鲍勃', 'bob123456789')

    with TestClient(app) as alice, TestClient(app) as bob:
        _login(alice, 'alice', 'alice1234567')
        _login(bob, 'bob', 'bob123456789')

        # Check before saving fails cleanly with 409
        pre = alice.post('/api/my/chanjing-settings/check')
        assert pre.status_code == 409

        # Save personal credentials & test connection
        assert alice.put('/api/my/chanjing-settings', json={
            'app_id': 'alice-app-check',
            'secret_key': 'alice-sec-check',
            'enabled': True,
        }).status_code == 200

        chk = alice.post('/api/my/chanjing-settings/check')
        assert chk.status_code == 200
        assert chk.json() == {'ok': True}
        assert ('alice-app-check', 'alice-sec-check') in seen_creds

        # Fetch catalog & bind personal avatar
        cat = alice.get('/api/my/chanjing-settings/person/catalog?page=1')
        assert cat.status_code == 200
        people = cat.json()['people']
        assert len(people) == 2
        assert people[0]['ready'] is True
        assert people[1]['ready'] is False

        # Must confirm authorization
        unconf = alice.put('/api/my/chanjing-settings/person', json={'person_id': 'pers_alice_1', 'confirmed': False})
        assert unconf.status_code == 422

        bound = alice.put('/api/my/chanjing-settings/person', json={'person_id': 'pers_alice_1', 'confirmed': True})
        assert bound.status_code == 200
        assert bound.json()['person'] == {'id': 'pers_alice_1', 'name': '爱丽丝分身'}

        # Verify Alice sees her own avatar, Bob does NOT
        assert alice.get('/api/my/chanjing-settings').json()['person'] == {'id': 'pers_alice_1', 'name': '爱丽丝分身'}
        assert alice.get('/api/assets/pixel/config').json()['personal_avatar'] == {'id': 'pers_alice_1', 'name': '爱丽丝分身'}
        assert bob.get('/api/my/chanjing-settings').json()['person'] is None

        # Unbind personal avatar
        unb = alice.delete('/api/my/chanjing-settings/person')
        assert unb.status_code == 200
        assert unb.json()['person'] is None
        assert alice.get('/api/my/chanjing-settings').json()['person'] is None


def test_non_admin_chanjing_personal_voice_binding_personal_and_system_modes(tmp_path, monkeypatch):
    import httpx
    from backend.app.integrations.chanjing import ChanjingClient

    app = create_app(str(tmp_path / 'data'))
    monkeypatch.setattr(pixel_media, 'render_ready', lambda: True)
    monkeypatch.setattr(pixel_media, 'lanshu_runtime_ready', lambda: True)
    monkeypatch.setattr(pixel_media, 'framevideo_runtime_ready', lambda: True)
    monkeypatch.setattr(pixel_media, 'framevideo_runtime_status', lambda: {'ready': True, 'mode': 'builtin'})
    monkeypatch.setattr(pixel_media, 'transition_runtime_ready', lambda: True)

    def cj_handler(request: httpx.Request):
        path = request.url.path
        if path.endswith('/access_token'):
            return httpx.Response(200, json={'code': 0, 'data': {'access_token': 'tok-my-cj', 'expire_in': 4102444800}})
        if path.endswith('/list_common_audio'):
            return httpx.Response(200, json={'code': 0, 'data': {'list': [
                {'id': 'cj-common-1', 'name': '知性女声', 'gender': 'female', 'lang': 'zh-CN', 'audition': 'https://res.chanjing.cc/cm1.wav'},
                {'id': 'cj-common-2', 'name': '沉稳男声', 'gender': 'male', 'lang': 'zh-CN'},
            ]}})
        if path.endswith('/list_customised_audio'):
            body = request.read().decode('utf-8')
            if '"source": 0' in body or '"source":0' in body:
                return httpx.Response(200, json={'code': 0, 'data': {'list': [
                    {'id': 'C-Audio-AliceOpen', 'name': '爱丽丝OpenAPI声', 'type': 'cicada2.0', 'status': 2, 'audio_path': 'https://res.chanjing.cc/alice-open.mp3'},
                ], 'page_info': {'page': 1, 'total_page': 1}}})
            return httpx.Response(200, json={'code': 0, 'data': {'list': [
                {'id': 'C-Alice-Voice', 'name': '爱丽丝本声', 'type': 'cicada2.0', 'status': 2, 'audio_path': 'https://res.chanjing.cc/alice.mp3'},
                {'id': 'C-Bob-Voice', 'name': '鲍勃本声', 'type': 'cicada2.0', 'status': 2, 'audio_path': 'https://res.chanjing.cc/bob.mp3'},
                {'id': 'C-Pending-Voice', 'name': '制作中音色', 'status': 1},
            ], 'page_info': {'page': 1, 'total_page': 1}}})
        if path.endswith('/customised_audio'):
            vid = request.url.params.get('id')
            mapping = {
                'C-Audio-AliceOpen': {'id': 'C-Audio-AliceOpen', 'name': '爱丽丝OpenAPI声', 'status': 2, 'audio_path': 'https://res.chanjing.cc/alice-open.mp3'},
                'C-Alice-Voice': {'id': 'C-Alice-Voice', 'name': '爱丽丝本声', 'status': 2, 'audio_path': 'https://res.chanjing.cc/alice.mp3'},
                'C-Bob-Voice': {'id': 'C-Bob-Voice', 'name': '鲍勃本声', 'status': 2, 'audio_path': 'https://res.chanjing.cc/bob.mp3'},
                'C-Pending-Voice': {'id': 'C-Pending-Voice', 'name': '制作中音色', 'status': 1},
            }
            if vid in mapping:
                return httpx.Response(200, json={'code': 0, 'data': mapping[vid]})
            return httpx.Response(200, json={'code': 50000, 'msg': '不存在'})
        if path.endswith('/common/create_upload_url'):
            return httpx.Response(200, json={'code': 0, 'data': {
                'sign_url': 'https://chanjing-prod.oss-cn-shanghai.aliyuncs.com/upload/voice.mp3',
                'full_path': 'https://res.chanjing.cc/chanjing/res/voice.mp3',
                'mime_type': 'audio/mpeg',
                'file_id': 'file-clone-1',
            }})
        if request.method == 'PUT' and request.url.host == 'chanjing-prod.oss-cn-shanghai.aliyuncs.com':
            return httpx.Response(200)
        if path.endswith('/common/file_detail'):
            return httpx.Response(200, json={'code': 0, 'data': {'status': 1}})
        if path.endswith('/create_customised_audio'):
            return httpx.Response(200, json={'code': 0, 'data': 'C-Audio-NewCloned01'})
        return httpx.Response(404)

    orig_init = ChanjingClient.__init__

    def patched_init(self, *args, **kwargs):
        kwargs['transport'] = httpx.MockTransport(cj_handler)
        kwargs['sleep'] = lambda _s: None
        orig_init(self, *args, **kwargs)

    monkeypatch.setattr(ChanjingClient, '__init__', patched_init)

    with TestClient(app) as admin_client:
        _login(admin_client, 'admin', 'admin')
        ip = admin_client.post('/api/ips', json={'name': '共享IP'}).json()
        team = admin_client.post('/api/teams', json={'name': '一组'}).json()['id']
        for uname, display, pwd in (('alice', '爱丽丝', 'alice1234567'), ('bob', '鲍勃', 'bob123456789')):
            res = admin_client.post('/api/users', json={
                'username': uname, 'name': display, 'password': pwd,
                'role': 'member', 'team_id': team, 'ip_ids': [ip['id']], 'active': True,
            })
            assert res.status_code == 200, res.text
        # Admin configures unified platform Digital Human (with default common voice) + pixel_media
        assert admin_client.put('/api/settings', json={
            'pixel_media': {'enabled': True},
            'minimax_tts': {'enabled': False},
            'framevideo': {
                'enabled': True,
                'app_id': 'sys-shared-app',
                'secret_key': 'sys-shared-secret',
                'voice_id': 'cj-common-2',
                'voice_name': '沉稳男声',
                'voice_source': 0,
            },
        }).status_code == 200

    with TestClient(app) as alice, TestClient(app) as bob, TestClient(app) as admin_client:
        _login(alice, 'alice', 'alice1234567')
        _login(bob, 'bob', 'bob123456789')
        _login(admin_client, 'admin', 'admin')

        # Mode A: Non-admin inheriting platform shared Chanjing credentials
        st_a0 = alice.get('/api/my/chanjing-settings').json()
        assert st_a0['credential_source'] == 'system'
        assert st_a0['audio_status']['verified'] is False
        assert st_a0['voice'] is None
        assert st_a0['audio_status']['system_default_voice']['id'] == 'cj-common-2'

        # Non-admin tests & activates Chanjing Audio via /api/my/chanjing-settings/audio/check
        chk = alice.post('/api/my/chanjing-settings/audio/check')
        assert chk.status_code == 200, chk.text
        assert chk.json()['audio_verified'] is True
        assert chk.json()['credential_source'] == 'system'
        assert chk.json()['common_count'] == 2
        assert chk.json()['custom_count'] == 3

        # Non-admin lists voices (common audition preview + OpenAPI source=0 + main-site source=1)
        voices_res = alice.get('/api/my/chanjing-settings/voices?page=1')
        assert voices_res.status_code == 200, voices_res.text
        assert len(voices_res.json()['common_voices']) == 2
        assert voices_res.json()['common_voices'][0]['preview_url'] == 'https://res.chanjing.cc/cm1.wav'
        assert len(voices_res.json()['custom_voices']) == 4
        assert voices_res.json()['custom_voices'][0]['id'] == 'C-Audio-AliceOpen'
        assert voices_res.json()['custom_voices'][0]['voice_channel'] == 'openapi'
        assert voices_res.json()['custom_voices'][0]['tts_supported'] is True
        assert voices_res.json()['custom_voices'][1]['voice_channel'] == 'main_site'
        assert voices_res.json()['custom_voices'][1]['tts_supported'] is False

        # Non-admin can clone an OpenAPI custom voice (source=0) usable in animation + digital human
        cloned = alice.post(
            '/api/my/chanjing-settings/voice/clone',
            data={'voice_name': '爱丽丝新声', 'model_type': 'cicada2.0', 'authorized': 'true'},
            files={'reference_audio': ('sample.mp3', b'ID3' + b'\x00' * 1024, 'audio/mpeg')},
        )
        assert cloned.status_code == 200, cloned.text
        assert cloned.json()['voice_id'] == 'C-Audio-NewCloned01'
        assert cloned.json()['source'] == 0
        assert cloned.json()['voice_channel'] == 'openapi'

        # Binding custom voice requires confirmed=True and ready status==2
        assert alice.put('/api/my/chanjing-settings/voice', json={
            'voice_id': 'C-Alice-Voice', 'voice_source': 1, 'confirmed': False,
        }).status_code == 422
        assert alice.put('/api/my/chanjing-settings/voice', json={
            'voice_id': 'C-Pending-Voice', 'voice_source': 1, 'confirmed': True,
        }).status_code == 409

        # Alice binds her personal Chanjing main-site voice (source=1) on shared system credentials
        bound_a = alice.put('/api/my/chanjing-settings/voice', json={
            'voice_id': 'C-Alice-Voice', 'voice_source': 1, 'confirmed': True,
        })
        assert bound_a.status_code == 200, bound_a.text
        assert bound_a.json()['voice']['id'] == 'C-Alice-Voice'
        assert bound_a.json()['voice']['name'] == '爱丽丝本声'
        assert bound_a.json()['voice']['source'] == 1
        assert bound_a.json()['voice']['preview_url'] == 'https://res.chanjing.cc/alice.mp3'

        # Alice's pixel config uses HER bound Chanjing voice & marks tts_supported=False (main-site only)
        pix_a = alice.get('/api/assets/pixel/config').json()
        assert pix_a['chanjing_audio_available'] is True
        assert pix_a['chanjing_audio_voice_bound'] is True
        assert pix_a['chanjing_audio_voice_id'] == 'C-Alice-Voice'
        assert pix_a['chanjing_audio_voice_name'] == '爱丽丝本声'
        assert pix_a['chanjing_audio_voice_source'] == 1
        assert pix_a['chanjing_audio_voice_tts_supported'] is False

        # Bob is STRICTLY isolated from Alice's bound voice (Bob falls back to system default)
        assert bob.get('/api/my/chanjing-settings').json()['voice'] is None
        pix_b = bob.get('/api/assets/pixel/config').json()
        assert pix_b['chanjing_audio_available'] is True
        assert pix_b['chanjing_audio_voice_bound'] is False
        assert pix_b['chanjing_audio_voice_id'] == 'cj-common-2'
        assert pix_b['chanjing_audio_voice_name'] == '沉稳男声'

        # Admin's system default is untouched
        pix_adm = admin_client.get('/api/assets/pixel/config').json()
        assert pix_adm['chanjing_audio_voice_id'] == 'cj-common-2'

        # Alice creates a draft, admin approves it
        draft = alice.post('/api/drafts', json={
            'ip_id': ip['id'],
            'title': '非管理员绑定禅境声音测试',
            'body': '这是非管理员账号使用个人绑定禅境声音生成短视频的正文内容，核对条款后再投保。',
            'skill': 'original-video-writer',
        }).json()
        assert admin_client.post(f"/api/drafts/{draft['id']}/approve", json={'version': draft['version']}).status_code == 200

        # Main-site voice (source=1) is cleanly blocked on animation scheme with clear guidance
        blocked_anim = alice.post('/api/assets/pixel', data={
            'draft_id': draft['id'],
            'version': str(draft['version']),
            'scheme': 'pixel',
            'variant': 'arcade',
            'voice': 'chanjing',
            'cover_ratios': 'none',
        })
        assert blocked_anim.status_code == 409
        assert '主站个人音色' in blocked_anim.json()['detail']

        # Main-site voice (source=1) IS allowed on digital human (framevideo) scheme directly!
        ok_fv = alice.post('/api/assets/pixel', data={
            'draft_id': draft['id'],
            'version': str(draft['version']),
            'scheme': 'framevideo',
            'variant': 'presenter',
            'voice': 'chanjing',
            'cover_ratios': 'none',
        })
        assert ok_fv.status_code == 202, ok_fv.text
        assert ok_fv.json()['chanjing_voice_name'] == '爱丽丝本声'

        # Now Alice binds an OpenAPI custom voice (source=0) -> allowed on animation scheme!
        bound_open = alice.put('/api/my/chanjing-settings/voice', json={
            'voice_id': 'C-Audio-AliceOpen', 'voice_source': 0, 'voice_channel': 'openapi', 'confirmed': True,
        })
        assert bound_open.status_code == 200, bound_open.text
        assert bound_open.json()['voice']['source'] == 0
        assert alice.get('/api/assets/pixel/config').json()['chanjing_audio_voice_tts_supported'] is True

        draft2 = alice.post('/api/drafts', json={
            'ip_id': ip['id'],
            'title': 'OpenAPI定制音色动画测试',
            'body': '使用 OpenAPI 定制音色生成动画短视频，完全兼容独立语音合成。',
            'skill': 'original-video-writer',
        }).json()
        assert admin_client.post(f"/api/drafts/{draft2['id']}/approve", json={'version': draft2['version']}).status_code == 200
        enq = alice.post('/api/assets/pixel', data={
            'draft_id': draft2['id'],
            'version': str(draft2['version']),
            'scheme': 'pixel',
            'variant': 'arcade',
            'voice': 'chanjing',
            'cover_ratios': 'none',
        })
        assert enq.status_code == 202, enq.text
        assert enq.json()['chanjing_voice_name'] == '爱丽丝OpenAPI声'

        # Alice can also bind a common Chanjing voice (source=0) and then unbind
        bound_common = alice.put('/api/my/chanjing-settings/voice', json={
            'voice_id': 'cj-common-1', 'voice_source': 0, 'confirmed': True,
        })
        assert bound_common.status_code == 200, bound_common.text
        assert bound_common.json()['voice']['id'] == 'cj-common-1'
        assert bound_common.json()['voice']['source'] == 0

        unb = alice.delete('/api/my/chanjing-settings/voice')
        assert unb.status_code == 200
        assert alice.get('/api/my/chanjing-settings').json()['voice'] is None
        assert alice.get('/api/assets/pixel/config').json()['chanjing_audio_voice_id'] == 'cj-common-2'

        # Mode B: Non-admin saves own personal Chanjing credentials, verifies audio, binds personal voice
        assert bob.put('/api/my/chanjing-settings', json={
            'app_id': 'bob-own-app', 'secret_key': 'bob-own-secret', 'enabled': True,
        }).status_code == 200
        st_b1 = bob.get('/api/my/chanjing-settings').json()
        assert st_b1['credential_source'] == 'personal'
        assert st_b1['audio_status']['verified'] is False
        assert bob.post('/api/my/chanjing-settings/audio/check').json()['audio_verified'] is True
        assert bob.put('/api/my/chanjing-settings/voice', json={
            'voice_id': 'C-Bob-Voice', 'voice_source': 1, 'confirmed': True,
        }).status_code == 200
        pix_b2 = bob.get('/api/assets/pixel/config').json()
        assert pix_b2['chanjing_audio_credential_source'] == 'personal'
        assert pix_b2['chanjing_audio_voice_id'] == 'C-Bob-Voice'
        assert pix_b2['chanjing_audio_voice_name'] == '鲍勃本声'
        assert pix_b2['chanjing_audio_voice_source'] == 1
