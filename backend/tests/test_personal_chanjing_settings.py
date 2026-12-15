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
