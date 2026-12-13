from fastapi.testclient import TestClient

from backend.app.main import create_app


def _login(client: TestClient, username: str, password: str):
    return client.post('/api/auth/login', json={'username': username, 'password': password})


def test_self_change_password_flow_and_session_rotation(tmp_path):
    app = create_app(tmp_path)
    admin_client = TestClient(app)

    # Unauthenticated -> 401
    assert admin_client.post('/api/auth/change-password', json={
        'current_password': 'OldPassword123',
        'new_password': 'NewPassword123',
    }).status_code == 401

    assert _login(admin_client, 'admin', 'admin').status_code == 200
    assert admin_client.post('/api/users', json={
        'username': 'zhangwei',
        'password': 'InitialPassword123',
        'name': '张伟',
        'role': 'leader',
        'ip_ids': [],
    }).status_code == 200

    # Two devices logged in as the same user
    device_a = TestClient(app)
    device_b = TestClient(app)
    assert _login(device_a, 'zhangwei', 'InitialPassword123').status_code == 200
    assert _login(device_b, 'zhangwei', 'InitialPassword123').status_code == 200
    assert device_b.get('/api/auth/me').status_code == 200

    # Wrong current password -> 400 (does not log out current session)
    bad_cur = device_a.post('/api/auth/change-password', json={
        'current_password': 'WrongPassword999',
        'new_password': 'NewPassword12345',
    })
    assert bad_cur.status_code == 400
    assert '不正确' in bad_cur.json()['detail']
    assert device_a.get('/api/auth/me').status_code == 200

    # New password too short -> 422
    too_short = device_a.post('/api/auth/change-password', json={
        'current_password': 'InitialPassword123',
        'new_password': 'short',
    })
    assert too_short.status_code == 422

    # Same as current password -> 422
    same_pw = device_a.post('/api/auth/change-password', json={
        'current_password': 'InitialPassword123',
        'new_password': 'InitialPassword123',
    })
    assert same_pw.status_code == 422

    # Successful change
    ok = device_a.post('/api/auth/change-password', json={
        'current_password': 'InitialPassword123',
        'new_password': 'UpdatedPassword2026!',
    })
    assert ok.status_code == 200, ok.text
    assert ok.json()['ok'] is True

    # Current device stays logged in with rotated cookie
    assert device_a.get('/api/auth/me').status_code == 200

    # Other device session for same user is revoked
    assert device_b.get('/api/auth/me').status_code == 401

    # Admin's session is unaffected
    assert admin_client.get('/api/auth/me').status_code == 200

    # Old password no longer works, new password works
    fresh_client = TestClient(app)
    assert _login(fresh_client, 'zhangwei', 'InitialPassword123').status_code == 401
    assert _login(fresh_client, 'zhangwei', 'UpdatedPassword2026!').status_code == 200
