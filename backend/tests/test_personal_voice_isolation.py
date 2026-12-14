"""Strict multi-user isolation tests for per-user voice cloning & admin overview."""
import io
import json
import struct
import wave

from fastapi.testclient import TestClient
import httpx

from backend.app.db import Record
from backend.app.integrations import minimax_tts
from backend.app.main import create_app


def _login(client: TestClient, username: str, password: str) -> TestClient:
    resp = client.post('/api/auth/login', json={'username': username, 'password': password})
    assert resp.status_code == 200, resp.text
    return client


def _wav_bytes(seconds: float = 0.25, rate: int = 24000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as wf:
        wf.setparams((1, 2, rate, 0, 'NONE', 'not compressed'))
        frames = int(rate * seconds)
        wf.writeframes(struct.pack('<' + 'h' * frames, *([900] * frames)))
    return buf.getvalue()


def _make_approved_draft(client: TestClient, ip_id: str, title: str, *, approver: TestClient | None = None):
    draft = client.post('/api/drafts', json={
        'ip_id': ip_id,
        'title': title,
        'body': '这是一条用来验证个人克隆声音隔离机制的测试口播正文，确保每个用户只使用自己的音色。',
        'skill': 'original-video-writer',
    }).raise_for_status().json()
    reviewer = approver or client
    return reviewer.post(f"/api/drafts/{draft['id']}/approve", json={'version': draft['version']}).raise_for_status().json()


def test_personal_voice_clone_strict_isolation_and_admin_overview(tmp_path, monkeypatch):
    app = create_app(tmp_path)
    admin = _login(TestClient(app), 'admin', 'admin')

    team = admin.post('/api/teams', json={'name': '华北获客组'}).raise_for_status().json()
    ip = admin.post('/api/ips', json={'name': '保险顾问IP', 'team_id': team['id']}).raise_for_status().json()

    admin.post('/api/users', json={
        'username': 'leader_a', 'name': '李总', 'password': 'LeaderPassword123!',
        'role': 'leader', 'team_id': team['id'], 'ip_ids': [ip['id']],
    }).raise_for_status()
    admin.post('/api/users', json={
        'username': 'member_b', 'name': '王总', 'password': 'MemberPassword123!',
        'role': 'member', 'team_id': team['id'], 'ip_ids': [ip['id']],
    }).raise_for_status()
    admin.post('/api/users', json={
        'username': 'member_c', 'name': '赵总', 'password': 'MemberPassword123!',
        'role': 'member', 'team_id': team['id'], 'ip_ids': [ip['id']],
    }).raise_for_status()

    leader_a = _login(TestClient(app), 'leader_a', 'LeaderPassword123!')
    member_b = _login(TestClient(app), 'member_b', 'MemberPassword123!')
    member_c = _login(TestClient(app), 'member_c', 'MemberPassword123!')

    # Mock MiniMax API endpoints
    cloned_remote_ids: list[str] = []
    synthesized_voice_ids: list[str] = []
    fake_mp3_hex = b'ID3\x03\x00fake-mp3-bytes'.hex()

    def handler(request: httpx.Request):
        assert request.headers.get('Authorization') == 'Bearer sk-mm-shared-platform'
        if request.url.path.endswith('/files/upload'):
            return httpx.Response(200, json={
                'base_resp': {'status_code': 0, 'status_msg': 'success'},
                'file': {'file_id': 10001},
            })
        if request.url.path.endswith('/voice_clone'):
            body = json.loads(request.content.decode('utf-8'))
            cloned_remote_ids.append(body['voice_id'])
            return httpx.Response(200, json={
                'base_resp': {'status_code': 0, 'status_msg': 'success'},
                'input_sensitive': False,
            })
        if request.url.path.endswith('/t2a_v2'):
            body = json.loads(request.content.decode('utf-8'))
            synthesized_voice_ids.append(body['voice_setting']['voice_id'])
            return httpx.Response(200, json={
                'base_resp': {'status_code': 0, 'status_msg': 'success'},
                'data': {'audio': fake_mp3_hex, 'status': 2},
            })
        return httpx.Response(404)

    orig_init = minimax_tts.MiniMaxTTSClient.__init__

    def patched_init(self, *args, **kwargs):
        kwargs['transport'] = httpx.MockTransport(handler)
        orig_init(self, *args, **kwargs)

    monkeypatch.setattr(minimax_tts.MiniMaxTTSClient, '__init__', patched_init)
    monkeypatch.setattr('backend.app.pixel_media.render_ready', lambda: True)

    # 1. Before admin enables MiniMax audio service, personal voice clone reports not ready and blocks clone
    st_before = leader_a.get('/api/my/voice-clone').raise_for_status().json()
    assert st_before['service_ready'] is False
    assert st_before['voices'] == []
    assert leader_a.post(
        '/api/my/voice-clone',
        data={'voice_name': '李总声音', 'authorized': 'true'},
        files={'reference_audio': ('li.wav', _wav_bytes(), 'audio/wav')},
    ).status_code == 409

    # 2. Admin enables MiniMax audio & clones Admin's own voice
    admin.put('/api/settings', json={
        'pixel_media': {'enabled': True},
        'minimax_tts': {
            'enabled': True,
            'api_key': 'sk-mm-shared-platform',
            'model': 'speech-2.8-hd',
        },
    }).raise_for_status()
    admin_clone = admin.post(
        '/api/settings/minimax-tts/clone',
        data={'voice_name': '管理员本人声音', 'voice_id': 'admin_voice_01', 'authorized': 'true'},
        files={'reference_audio': ('admin.wav', _wav_bytes(), 'audio/wav')},
    )
    assert admin_clone.status_code == 200, admin_clone.text

    # 3. Non-admin users MUST NOT see admin's cloned voice or inherit it in pixel/config or enqueue
    for cli in (leader_a, member_b, member_c):
        my_state = cli.get('/api/my/voice-clone').raise_for_status().json()
        assert my_state['service_ready'] is True
        assert my_state['voices'] == []
        assert my_state['default_voice'] is None
        assert 'sk-mm-shared-platform' not in json.dumps(my_state)

        px_cfg = cli.get('/api/assets/pixel/config').raise_for_status().json()
        assert px_cfg['minimax_available'] is True
        assert px_cfg['minimax_voice_configured'] is False
        assert px_cfg['minimax_voice_name'] == ''
        assert px_cfg['minimax_voices'] == []

        # Non-admin CANNOT access admin all-voices overview or connection check
        assert cli.get('/api/settings/minimax-tts/voices').status_code == 403
        assert cli.post('/api/settings/minimax-tts/check').status_code == 403

    # 4. Leader A clones TWO personal voices; Member B clones ONE personal voice
    v_a1 = leader_a.post(
        '/api/my/voice-clone',
        data={'voice_name': '李总日常声音', 'authorized': 'true'},
        files={'reference_audio': ('li1.wav', _wav_bytes(), 'audio/wav')},
    ).raise_for_status().json()
    v_a2 = leader_a.post(
        '/api/my/voice-clone',
        data={'voice_name': '李总激昂声音', 'authorized': 'true'},
        files={'reference_audio': ('li2.wav', _wav_bytes(), 'audio/wav')},
    ).raise_for_status().json()
    v_b1 = member_b.post(
        '/api/my/voice-clone',
        data={'voice_name': '王总沉稳声音', 'authorized': 'true'},
        files={'reference_audio': ('wang1.wav', _wav_bytes(), 'audio/wav')},
    ).raise_for_status().json()

    assert v_a1['voice_id'] != v_a2['voice_id'] != v_b1['voice_id']
    assert v_a2['is_default'] is True

    # 5. Cross-user voice_id collision is blocked (Member B cannot hijack Leader A's or Admin's voice_id)
    assert member_b.post(
        '/api/my/voice-clone',
        data={'voice_name': '尝试覆盖', 'voice_id': v_a1['voice_id'], 'authorized': 'true'},
        files={'reference_audio': ('bad.wav', _wav_bytes(), 'audio/wav')},
    ).status_code == 409
    assert member_b.post(
        '/api/my/voice-clone',
        data={'voice_name': '尝试覆盖管理员', 'voice_id': 'admin_voice_01', 'authorized': 'true'},
        files={'reference_audio': ('bad2.wav', _wav_bytes(), 'audio/wav')},
    ).status_code == 409

    # 6. Strict read/edit/delete/preview isolation between users
    a_list = leader_a.get('/api/my/voice-clone').raise_for_status().json()['voices']
    b_list = member_b.get('/api/my/voice-clone').raise_for_status().json()['voices']
    c_list = member_c.get('/api/my/voice-clone').raise_for_status().json()['voices']
    assert {v['id'] for v in a_list} == {v_a1['id'], v_a2['id']}
    assert {v['id'] for v in b_list} == {v_b1['id']}
    assert c_list == []

    # Member B cannot rename, set default, delete, or preview Leader A's voices
    assert member_b.patch(f"/api/my/voice-clone/{v_a1['id']}", json={'voice_name': '篡改'}).status_code == 404
    assert member_b.delete(f"/api/my/voice-clone/{v_a1['id']}").status_code == 404
    assert member_b.post(f"/api/my/voice-clone/{v_a1['id']}/preview", json={}).status_code == 404
    assert member_b.post('/api/my/voice-clone/legacy-admin/preview', json={}).status_code == 404

    # Leader A CAN rename, switch default, and preview their own voice
    renamed = leader_a.patch(
        f"/api/my/voice-clone/{v_a1['id']}",
        json={'voice_name': '李总主力声音', 'is_default': True},
    ).raise_for_status().json()
    assert renamed['voice_name'] == '李总主力声音'
    assert renamed['is_default'] is True

    preview_a = leader_a.post(f"/api/my/voice-clone/{v_a1['id']}/preview", json={})
    assert preview_a.status_code == 200
    assert preview_a.headers['content-type'].startswith('audio/mpeg')
    assert synthesized_voice_ids[-1] == v_a1['voice_id']

    # 7. Video generation isolation: users can ONLY generate with their own voices!
    draft_a = _make_approved_draft(leader_a, ip['id'], '李总口播稿')
    draft_b = _make_approved_draft(member_b, ip['id'], '王总口播稿', approver=leader_a)
    draft_c = _make_approved_draft(member_c, ip['id'], '赵总口播稿', approver=leader_a)

    # Member C has no cloned voice -> blocked with 409 (no fallback to admin or others)
    assert member_c.post('/api/assets/pixel', data={
        'draft_id': draft_c['id'], 'version': str(draft_c['version']),
        'scheme': 'pixel', 'variant': 'arcade', 'voice': 'minimax',
        'use_saved_reference': 'true',
    }).status_code == 409

    # Member B tries to pass Leader A's voice_record_id or legacy-admin -> strictly 403!
    assert member_b.post('/api/assets/pixel', data={
        'draft_id': draft_b['id'], 'version': str(draft_b['version']),
        'scheme': 'pixel', 'variant': 'arcade', 'voice': 'minimax',
        'use_saved_reference': 'true', 'voice_record_id': v_a1['id'],
    }).status_code == 403
    assert member_b.post('/api/assets/pixel', data={
        'draft_id': draft_b['id'], 'version': str(draft_b['version']),
        'scheme': 'pixel', 'variant': 'arcade', 'voice': 'minimax',
        'use_saved_reference': 'true', 'voice_record_id': 'legacy-admin',
    }).status_code == 403

    # Member B enqueues using their OWN voice -> succeeds and binds Member B's voice_id
    job_b = member_b.post('/api/assets/pixel', data={
        'draft_id': draft_b['id'], 'version': str(draft_b['version']),
        'scheme': 'pixel', 'variant': 'arcade', 'voice': 'minimax',
        'use_saved_reference': 'true', 'voice_record_id': v_b1['id'],
    }).raise_for_status().json()
    with app.state.Session() as db:
        row_b = db.get(Record, job_b['id'])
        assert row_b.payload['minimax_voice_id'] == v_b1['voice_id']
        assert row_b.payload['minimax_voice_name'] == '王总沉稳声音'

    # Leader A enqueues selecting their SECOND (non-default) voice -> binds v_a2's voice_id
    job_a = leader_a.post('/api/assets/pixel', data={
        'draft_id': draft_a['id'], 'version': str(draft_a['version']),
        'scheme': 'pixel', 'variant': 'arcade', 'voice': 'minimax',
        'use_saved_reference': 'true', 'voice_record_id': v_a2['id'],
    }).raise_for_status().json()
    with app.state.Session() as db:
        row_a = db.get(Record, job_a['id'])
        assert row_a.payload['minimax_voice_id'] == v_a2['voice_id']

    # 8. Admin CAN view ALL users' voices (admin + leader_a + member_b) with owner & team metadata, preview, and delete
    all_voices = admin.get('/api/settings/minimax-tts/voices').raise_for_status().json()['voices']
    by_vid = {item['voice_id']: item for item in all_voices}
    assert set(by_vid.keys()) == {'admin_voice_01', v_a1['voice_id'], v_a2['voice_id'], v_b1['voice_id']}
    assert by_vid[v_a1['voice_id']]['owner_name'] == '李总'
    assert by_vid[v_a1['voice_id']]['team_name'] == '华北获客组'
    assert by_vid[v_b1['voice_id']]['owner_name'] == '王总'
    assert by_vid['admin_voice_01']['is_self'] is True

    # Admin can preview Member B's voice
    preview_admin = admin.post(f"/api/my/voice-clone/{v_b1['id']}/preview", json={})
    assert preview_admin.status_code == 200
    assert synthesized_voice_ids[-1] == v_b1['voice_id']

    # Leader A deletes default v_a1 -> v_a2 automatically promoted to default
    assert leader_a.delete(f"/api/my/voice-clone/{v_a1['id']}").status_code == 200
    after_del = leader_a.get('/api/my/voice-clone').raise_for_status().json()
    assert len(after_del['voices']) == 1
    assert after_del['voices'][0]['id'] == v_a2['id']
    assert after_del['voices'][0]['is_default'] is True

    # Admin deletes Member B's voice -> Member B now has 0 voices
    assert admin.delete(f"/api/my/voice-clone/{v_b1['id']}").status_code == 200
    assert member_b.get('/api/my/voice-clone').raise_for_status().json()['voices'] == []


def test_personal_minimax_api_key_config_parity_and_strict_isolation(tmp_path, monkeypatch):
    from backend.app.minimax_voice import resolve_job_minimax_config

    app = create_app(tmp_path)
    admin = _login(TestClient(app), 'admin', 'admin')

    team = admin.post('/api/teams', json={'name': '华东团队'}).raise_for_status().json()
    ip = admin.post('/api/ips', json={'name': '少儿保单IP', 'team_id': team['id']}).raise_for_status().json()
    admin.put('/api/settings', json={'pixel_media': {'enabled': True}}).raise_for_status()

    admin.post('/api/users', json={
        'username': 'boss_a', 'name': '张总', 'password': 'BossAPassword123!',
        'role': 'leader', 'team_id': team['id'], 'ip_ids': [ip['id']],
    }).raise_for_status()
    admin.post('/api/users', json={
        'username': 'boss_b', 'name': '陈总', 'password': 'BossBPassword123!',
        'role': 'member', 'team_id': team['id'], 'ip_ids': [ip['id']],
    }).raise_for_status()

    boss_a = _login(TestClient(app), 'boss_a', 'BossAPassword123!')
    boss_b = _login(TestClient(app), 'boss_b', 'BossBPassword123!')

    auth_seen: list[tuple[str, str]] = []
    fake_mp3_hex = b'ID3\x03\x00personal-mp3'.hex()

    def handler(request: httpx.Request):
        auth = request.headers.get('Authorization', '')
        auth_seen.append((request.url.path, auth))
        if request.url.path.endswith('/get_voice'):
            if auth == 'Bearer sk-boss-a-key':
                return httpx.Response(200, json={
                    'base_resp': {'status_code': 0, 'status_msg': 'success'},
                    'voice_cloning': [{'voice_id': 'shared_name_voice_01', 'voice_name': '张总云端主声'}],
                })
            if auth == 'Bearer sk-boss-b-key':
                return httpx.Response(200, json={
                    'base_resp': {'status_code': 0, 'status_msg': 'success'},
                    'voice_cloning': [{'voice_id': 'shared_name_voice_01', 'voice_name': '陈总云端主声'}],
                })
            return httpx.Response(401)
        if request.url.path.endswith('/files/upload'):
            return httpx.Response(200, json={
                'base_resp': {'status_code': 0, 'status_msg': 'success'},
                'file': {'file_id': 20002},
            })
        if request.url.path.endswith('/voice_clone'):
            return httpx.Response(200, json={
                'base_resp': {'status_code': 0, 'status_msg': 'success'},
                'input_sensitive': False,
            })
        if request.url.path.endswith('/t2a_v2'):
            return httpx.Response(200, json={
                'base_resp': {'status_code': 0, 'status_msg': 'success'},
                'data': {'audio': fake_mp3_hex, 'status': 2},
            })
        return httpx.Response(404)

    orig_init = minimax_tts.MiniMaxTTSClient.__init__

    def patched_init(self, *args, **kwargs):
        kwargs['transport'] = httpx.MockTransport(handler)
        orig_init(self, *args, **kwargs)

    monkeypatch.setattr(minimax_tts.MiniMaxTTSClient, '__init__', patched_init)
    monkeypatch.setattr('backend.app.pixel_media.render_ready', lambda: True)

    # Validation parity with admin: rejects SSRF base_url & unsupported model
    assert boss_a.put('/api/my/voice-clone/settings', json={
        'base_url': 'http://169.254.169.254/v1',
        'enabled': True,
    }).status_code == 422
    assert boss_a.put('/api/my/voice-clone/settings', json={
        'model': 'unknown-model',
    }).status_code == 422

    # Without own API key, /my/voice-clone/check is strictly blocked (never queries admin or other users)
    assert boss_a.post('/api/my/voice-clone/check', json={}).status_code == 409

    # Boss A saves personal MiniMax config (admin platform audio is completely disabled/unconfigured!)
    saved_a = boss_a.put('/api/my/voice-clone/settings', json={
        'base_url': 'https://api.minimaxi.com/v1',
        'api_key': 'sk-boss-a-key',
        'group_id': 'grp_a',
        'model': 'speech-2.8-turbo',
        'voice_id': 'shared_name_voice_01',
        'voice_name': '张总个人声音',
        'enabled': True,
    })
    assert saved_a.status_code == 200, saved_a.text
    assert 'sk-boss-a-key' not in saved_a.text
    body_a = saved_a.json()
    assert body_a['service_ready'] is True
    assert body_a['credential_source'] == 'personal'
    assert body_a['personal_config']['api_key_configured'] is True
    assert body_a['personal_config']['model'] == 'speech-2.8-turbo'
    assert body_a['personal_config']['group_id'] == 'grp_a'
    assert len(body_a['voices']) == 1
    assert body_a['voices'][0]['credential_scope'] == 'personal'
    voice_a_id = body_a['voices'][0]['id']

    # Boss A tests connection -> calls /get_voice with Boss A's OWN key
    chk_a = boss_a.post('/api/my/voice-clone/check', json={}).raise_for_status().json()
    assert chk_a['ok'] is True
    assert chk_a['cloned_voices'][0]['voice_name'] == '张总云端主声'
    assert auth_seen[-1] == ('/v1/get_voice', 'Bearer sk-boss-a-key')

    # Boss B has NO access to Boss A's API key or voice
    state_b = boss_b.get('/api/my/voice-clone').raise_for_status().json()
    assert state_b['service_ready'] is False
    assert state_b['credential_source'] == 'none'
    assert state_b['personal_config']['api_key_configured'] is False
    assert state_b['voices'] == []
    assert boss_b.post('/api/my/voice-clone/check', json={}).status_code == 409
    assert boss_b.get('/api/assets/pixel/config').raise_for_status().json()['minimax_available'] is False

    # Boss B saves Boss B's OWN separate API key & uses the same voice_id string in their own MiniMax account
    saved_b = boss_b.put('/api/my/voice-clone/settings', json={
        'base_url': 'https://api.minimaxi.com/v1',
        'api_key': 'sk-boss-b-key',
        'model': 'speech-2.8-hd',
        'voice_id': 'shared_name_voice_01',
        'voice_name': '陈总个人声音',
        'enabled': True,
    }).raise_for_status().json()
    assert saved_b['service_ready'] is True
    assert saved_b['credential_source'] == 'personal'
    voice_b_id = saved_b['voices'][0]['id']

    # Preview uses each owner's own API key (including when Admin previews Boss A's voice!)
    assert boss_a.post(f'/api/my/voice-clone/{voice_a_id}/preview', json={}).status_code == 200
    assert auth_seen[-1] == ('/v1/t2a_v2', 'Bearer sk-boss-a-key')
    assert boss_b.post(f'/api/my/voice-clone/{voice_b_id}/preview', json={}).status_code == 200
    assert auth_seen[-1] == ('/v1/t2a_v2', 'Bearer sk-boss-b-key')
    assert admin.post(f'/api/my/voice-clone/{voice_a_id}/preview', json={}).status_code == 200
    assert auth_seen[-1] == ('/v1/t2a_v2', 'Bearer sk-boss-a-key')

    # Enqueue video for Boss A works without platform MiniMax key & resolves Boss A's exact key in worker
    px_a = boss_a.get('/api/assets/pixel/config').raise_for_status().json()
    assert px_a['minimax_available'] is True
    assert px_a['minimax_credential_source'] == 'personal'
    assert px_a['minimax_voice_name'] == '张总个人声音'

    draft_a = _make_approved_draft(boss_a, ip['id'], '张总独立密钥口播')
    job_a = boss_a.post('/api/assets/pixel', data={
        'draft_id': draft_a['id'], 'version': str(draft_a['version']),
        'scheme': 'pixel', 'variant': 'arcade', 'voice': 'minimax',
        'use_saved_reference': 'true', 'voice_record_id': voice_a_id,
    }).raise_for_status().json()
    with app.state.Session() as db:
        row_a = db.get(Record, job_a['id'])
        assert row_a.payload['minimax_credential_scope'] == 'personal'
        resolved = resolve_job_minimax_config(db, row_a.payload['requested_by'], 'personal', app.state.secrets)
        assert minimax_tts.configured_api_key(resolved, app.state.secrets) == 'sk-boss-a-key'

    # Admin sees BOTH Boss A and Boss B personal voices tagged credential_scope='personal'
    admin_all = admin.get('/api/settings/minimax-tts/voices').raise_for_status().json()['voices']
    assert {v['voice_name'] for v in admin_all} == {'张总个人声音', '陈总个人声音'}
    assert all(v['credential_scope'] == 'personal' for v in admin_all)

    # Clearing Boss A's personal API key does NOT affect Boss B's personal API key
    cleared_a = boss_a.delete('/api/my/voice-clone/secret').raise_for_status().json()
    assert cleared_a['personal_config']['api_key_configured'] is False
    assert cleared_a['service_ready'] is False
    still_b = boss_b.get('/api/my/voice-clone').raise_for_status().json()
    assert still_b['personal_config']['api_key_configured'] is True
    assert still_b['service_ready'] is True
