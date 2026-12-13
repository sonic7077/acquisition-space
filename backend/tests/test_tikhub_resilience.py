import httpx
from fastapi.testclient import TestClient

from backend.app.db import Record
from backend.app.integrations import common as integ_common, tikhub
from backend.app.integrations.collection import run_collection_job
from backend.app.main import create_app


def _setup_admin(tmp_path):
    app = create_app(tmp_path)
    client = TestClient(app)
    assert client.post('/api/auth/login', json={'username': 'admin', 'password': 'admin'}).status_code == 200
    assert client.put('/api/settings', json={
        'collection': {'api_key': 'test-tikhub-key', 'enabled': True, 'daily_budget': 50},
    }).status_code == 200
    return app, client


def test_tikhub_client_timeout_is_50s_and_base_validation(tmp_path):
    app, client = _setup_admin(tmp_path)
    http = integ_common.client(app)
    try:
        assert http.timeout.read == 50.0
        assert http.timeout.connect == 15.0
    finally:
        http.close()

    assert tikhub.resolve_base({}) == 'https://api.tikhub.dev'
    assert tikhub.resolve_base({'base_url': 'https://api.tikhub.io'}) == 'https://api.tikhub.io'
    assert client.put('/api/settings', json={'collection': {'base_url': 'https://api.tikhub.dev'}}).status_code == 200
    assert client.put('/api/settings', json={'collection': {'base_url': 'https://api.tikhub.io'}}).status_code == 200
    assert client.put('/api/settings', json={'collection': {'base_url': 'https://evil.example.com'}}).status_code == 422


def test_legacy_tikhub_io_auto_migrates_to_dev_once_and_respects_manual_override(tmp_path):
    app1, client1 = _setup_admin(tmp_path)
    # Simulate a legacy database that stored api.tikhub.io before _dev_migrated existed
    with app1.state.Session() as db:
        row = db.get(Record, 'system-settings')
        coll = dict(row.payload['collection'])
        coll['base_url'] = 'https://api.tikhub.io'
        coll.pop('_dev_migrated', None)
        row.payload = {**row.payload, 'collection': coll}
        db.commit()

    # Restarting app auto-migrates legacy .io -> .dev
    app2 = create_app(tmp_path)
    client2 = TestClient(app2)
    assert client2.post('/api/auth/login', json={'username': 'admin', 'password': 'admin'}).status_code == 200
    s2 = client2.get('/api/settings').json()
    assert s2['collection']['base_url'] == 'https://api.tikhub.dev'
    assert '_dev_migrated' not in s2['collection']

    # Admin explicitly switches back to .io -> preserved on subsequent restart
    assert client2.put('/api/settings', json={'collection': {'base_url': 'https://api.tikhub.io'}}).status_code == 200
    app3 = create_app(tmp_path)
    client3 = TestClient(app3)
    assert client3.post('/api/auth/login', json={'username': 'admin', 'password': 'admin'}).status_code == 200
    assert client3.get('/api/settings').json()['collection']['base_url'] == 'https://api.tikhub.io'


def test_read_timeout_refunds_user_daily_quota(tmp_path):
    app, client = _setup_admin(tmp_path)
    seen_hosts = []

    def timeout_handler(req: httpx.Request):
        seen_hosts.append(req.url.host)
        raise httpx.ReadTimeout('upstream read timed out', request=req)

    app.state.integration_transport = httpx.MockTransport(timeout_handler)
    job = client.post('/api/collection/search', json={
        'platforms': ['douyin'],
        'keywords': '老人如何选保险',
        'pages': 1,
        'max_videos': 10,
        'per_word_limit': 10,
        'comment_limit': 0,
        'publish_time': '180',
        'sort_type': '1',
        'douyin_search_mode': 'general',
    }).json()

    run_collection_job(app, job['id'])

    # Must have tried China-accelerated .dev host and refunded local quota on timeout
    assert seen_hosts == ['api.tikhub.dev']
    status = client.get('/api/collection/status').json()
    assert status['today_calls'] == 0

    runs = client.get('/api/collection/runs').json()
    target = next(r for r in runs if r['id'] == job['id'])
    assert target['status'] == 'failed'
    assert target['calls'] == 0
    assert '未扣减今日配额' in (target.get('error') or '')


def test_connect_error_automatically_fails_over_dev_to_io(tmp_path):
    app, client = _setup_admin(tmp_path)
    seen_hosts = []

    def failover_handler(req: httpx.Request):
        seen_hosts.append(req.url.host)
        if req.url.host == 'api.tikhub.dev':
            raise httpx.ConnectError('connect failed', request=req)
        return httpx.Response(200, json={'code': 200, 'data': {'data': [], 'has_more': 0}})

    app.state.integration_transport = httpx.MockTransport(failover_handler)
    job = client.post('/api/collection/search', json={
        'platforms': ['douyin'],
        'keywords': '父母百万医疗险',
        'pages': 1,
        'max_videos': 10,
        'per_word_limit': 10,
        'comment_limit': 0,
        'publish_time': '180',
        'sort_type': '0',
        'douyin_search_mode': 'video',
    }).json()

    run_collection_job(app, job['id'])

    assert seen_hosts == ['api.tikhub.dev', 'api.tikhub.io']
    status = client.get('/api/collection/status').json()
    assert status['today_calls'] == 1
    runs = client.get('/api/collection/runs').json()
    target = next(r for r in runs if r['id'] == job['id'])
    assert target['status'] == 'completed'
    assert target['calls'] == 1
