from fastapi.testclient import TestClient

from backend.app.main import create_app


def _login(client: TestClient, username: str, password: str):
    resp = client.post('/api/auth/login', json={'username': username, 'password': password})
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_system_metrics_access_control(tmp_path):
    app = create_app(tmp_path)
    client = TestClient(app)

    # Unauthenticated -> 401
    assert client.get('/api/system/metrics').status_code == 401

    # Login as admin and create a member + leader
    _login(client, 'admin', 'admin')
    r_leader = client.post('/api/users', json={
        'username': 'lead1', 'password': 'Password123!', 'name': '团队长', 'role': 'leader', 'ip_ids': [],
    })
    assert r_leader.status_code == 200, r_leader.text
    r_member = client.post('/api/users', json={
        'username': 'mem1', 'password': 'Password123!', 'name': '成员', 'role': 'member', 'ip_ids': [],
    })
    assert r_member.status_code == 200, r_member.text

    # Admin -> 200
    metrics = client.get('/api/system/metrics')
    assert metrics.status_code == 200, metrics.text
    body = metrics.json()
    for key in ('timestamp', 'hostname', 'platform', 'process', 'cpu', 'memory', 'disk', 'database', 'http', 'recent_errors'):
        assert key in body
    assert body['process']['pid'] > 0
    assert body['cpu']['cores'] >= 1
    assert body['database']['pool'] == 'NullPool'
    assert body['database']['db_size_mb'] >= 0

    # Leader -> 403
    leader_client = TestClient(app)
    _login(leader_client, 'lead1', 'Password123!')
    assert leader_client.get('/api/system/metrics').status_code == 403

    # Member -> 403
    member_client = TestClient(app)
    _login(member_client, 'mem1', 'Password123!')
    assert member_client.get('/api/system/metrics').status_code == 403


def test_system_metrics_window_reset_and_error_tracking(tmp_path):
    app = create_app(tmp_path)

    @app.get('/api/test-boom/{item_id}')
    def _boom(item_id: str):
        raise RuntimeError(f'boom for {item_id} with Bearer secret_token_xyz123')

    client = TestClient(app, raise_server_exceptions=False)
    _login(client, 'admin', 'admin')

    # Reset window before issuing measured requests
    reset_resp = client.get('/api/system/metrics?reset_window=true')
    assert reset_resp.status_code == 200
    assert reset_resp.json()['http']['window_reset'] is True
    assert reset_resp.json()['http']['window_requests'] == 0

    # Issue two normal requests and one unhandled crash
    assert client.get('/api/health').status_code == 200
    assert client.get('/api/dashboard').status_code == 200
    boom_resp = client.get('/api/test-boom/0123456789abcdef0123')
    assert boom_resp.status_code == 500

    # Polling /api/system/metrics itself should NOT increment window_requests
    snap1 = client.get('/api/system/metrics').json()
    snap2 = client.get('/api/system/metrics').json()
    assert snap1['http']['window_requests'] == 3
    assert snap2['http']['window_requests'] == 3
    assert snap2['http']['window_status_counts']['2xx'] == 2
    assert snap2['http']['window_status_counts']['5xx'] == 1
    assert snap2['http']['window_unhandled_exceptions'] == 1

    errors = snap2['recent_errors']
    assert len(errors) == 1
    err = errors[0]
    assert err['path'] == '/api/test-boom/{id}'
    assert err['status_code'] == 500
    assert err['unhandled'] is True
    assert err['error_type'] == 'RuntimeError'
    assert 'secret_token_xyz123' not in err['error_message']
    assert '[REDACTED]' in err['error_message']
