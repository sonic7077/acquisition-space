"""Regression tests for security, role-permission, data-isolation, and stability hardening."""
from pathlib import Path
import sys

from fastapi.testclient import TestClient
import httpx

from backend.app.db import PublishAttempt, PublishTarget, Record
from backend.app.main import create_app
from backend.app.operations.service import VcatOperationsService
from backend.app.operations.wechat_draft import push_official_account_draft


def login(client, username, password):
    resp = client.post('/api/auth/login', json={'username': username, 'password': password})
    assert resp.status_code == 200, resp.text
    return client


def test_security_headers_and_referer_csrf_guard(tmp_path):
    app = create_app(tmp_path)
    admin = login(TestClient(app), 'admin', 'admin')
    res = admin.get('/api/health')
    assert res.headers['X-Content-Type-Options'] == 'nosniff'
    assert res.headers['X-Frame-Options'] == 'DENY'
    assert 'camera=()' in res.headers['Permissions-Policy']

    # Cross-origin Referer on mutating request without Origin must be rejected
    bad = admin.post('/api/teams', json={'name': '恶意团队'}, headers={'Referer': 'https://evil.example/page'})
    assert bad.status_code == 403


def test_ssrf_settings_validation(tmp_path):
    app = create_app(tmp_path)
    admin = login(TestClient(app), 'admin', 'admin')

    # Model base_url with embedded password or link-local metadata IP rejected
    assert admin.put('/api/settings', json={'model': {'base_url': 'http://:secret@example.com/v1'}}).status_code == 422
    assert admin.put('/api/settings', json={'model': {'base_url': 'http://169.254.169.254/latest/meta-data'}}).status_code == 422
    # Transcription base_url metadata IP rejected
    assert admin.put('/api/settings', json={'transcription': {'base_url': 'http://169.254.169.254/v1'}}).status_code == 422
    # Image generation private IP rejected even when enabled=False
    assert admin.put('/api/settings', json={'image_generation': {'base_url': 'https://127.0.0.1/v1', 'enabled': False}}).status_code == 422


def test_revoked_ip_blocks_record_access_and_reserved_keys_stripped(tmp_path):
    app = create_app(tmp_path)
    admin = login(TestClient(app), 'admin', 'admin')
    team = admin.post('/api/teams', json={'name': '一组'}).json()['id']
    ip = admin.post('/api/ips', json={'name': 'IP1'}).json()['id']
    member_row = admin.post('/api/users', json={
        'username': 'mem_iso', 'name': '隔离队员', 'password': 'Password1234!',
        'role': 'member', 'team_id': team, 'ip_ids': [ip],
    }).json()
    member = login(TestClient(app), 'mem_iso', 'Password1234!')

    # Reserved internal keys stripped on create_record
    created = member.post('/api/records/materials', json={
        'ip_id': ip, 'title': '正常素材', 'deleted_at': '2099-01-01', 'source_type': 'forged',
    })
    assert created.status_code == 200, created.text
    mat_id = created.json()['id']
    assert 'deleted_at' not in created.json()
    assert created.json().get('source_type') == 'manual'
    assert any(r['id'] == mat_id for r in member.get('/api/records/materials').json())

    # Revoke IP from member -> even after fresh login, existing record under that IP is no longer accessible
    rev = admin.patch(f"/api/users/{member_row['id']}", json={'ip_ids': []})
    assert rev.status_code == 200, rev.text
    member = login(TestClient(app), 'mem_iso', 'Password1234!')
    mats = member.get('/api/records/materials')
    assert mats.status_code == 200, mats.text
    assert all(r['id'] != mat_id for r in mats.json())
    assert member.patch(f'/api/records/materials/{mat_id}', json={'title': '越权改'}).status_code == 403


def test_missing_asset_file_returns_404_not_500(tmp_path):
    app = create_app(tmp_path)
    admin = login(TestClient(app), 'admin', 'admin')
    with app.state.Session.begin() as db:
        user_id = db.query(Record).first().owner_id if db.query(Record).first() else None
        db.add(Record(id='missing-asset-1', kind='assets', owner_id=user_id, payload={'filename': 'gone.mp4', 'type': 'video'}))
    resp = admin.get('/api/assets/missing-asset-1/download')
    assert resp.status_code == 404


def test_non_admin_sensitive_words_force_downgraded(tmp_path, monkeypatch):
    app = create_app(tmp_path)
    admin = login(TestClient(app), 'admin', 'admin')
    team = admin.post('/api/teams', json={'name': 'T'}).json()['id']
    admin.post('/api/users', json={
        'username': 'mem_sw', 'name': 'M', 'password': 'Password1234!',
        'role': 'member', 'team_id': team, 'ip_ids': [],
    })
    member = login(TestClient(app), 'mem_sw', 'Password1234!')
    seen = []
    monkeypatch.setattr('backend.app.integrations.feishu_sensitive_words.refresh', lambda a, force=False: (seen.append(force) or {'status': 'disabled'}))

    assert member.post('/api/drafts/sensitive-words/refresh?force=true').status_code == 200
    assert admin.post('/api/drafts/sensitive-words/refresh?force=true').status_code == 200
    assert seen == [False, True]


def test_comment_img_rejects_local_path_and_external_url():
    assert VcatOperationsService._clean_comment({'content': '置顶', 'img': '$ASSET:abc12345'}) == {'content': '置顶', 'img': '$ASSET:abc12345'}
    for bad in ('/etc/passwd', '~/.ssh/id_rsa', 'https://evil.example/a.png'):
        try:
            VcatOperationsService._clean_comment({'content': '置顶', 'img': bad})
            assert False, f'expected 422 for {bad}'
        except Exception as exc:
            assert getattr(exc, 'status_code', None) == 422


def test_wechat_draft_redacts_access_token_and_escapes_html(monkeypatch):
    captured = {}

    def handler(request: httpx.Request):
        if 'stable_token' in str(request.url):
            return httpx.Response(200, json={'access_token': 'TOP_SECRET_WX_TOKEN_999'})
        if 'draft/add' in str(request.url):
            captured['payload'] = request.content.decode('utf-8')
            return httpx.Response(500, text='internal error')
        return httpx.Response(404)

    orig_client = httpx.Client

    def mock_client(*args, **kwargs):
        kwargs['transport'] = httpx.MockTransport(handler)
        return orig_client(*args, **kwargs)

    monkeypatch.setattr('backend.app.operations.wechat_draft.httpx.Client', mock_client)
    res = push_official_account_draft(
        app_id='wx1', app_secret='sec1', title='测试', body='<script>alert(1)</script>', cover_path=None,
    )
    assert res.ok is False
    assert 'TOP_SECRET_WX_TOKEN_999' not in (res.error_message or '')
    assert '&lt;script&gt;alert(1)&lt;/script&gt;' in captured['payload']


def test_vcat_agent_url_and_media_hardening():
    root = Path(__file__).resolve().parents[2]
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    from executor.vcat_agent import _normalize_server_url, VcatAgentRunner

    for bad_url in (
        'https://example.com/$(whoami)',
        'https://example.com/" ; rm -rf /',
        'https://example.com/\necho pwn',
    ):
        try:
            _normalize_server_url(bad_url)
            assert False, f'expected ValueError for {bad_url}'
        except ValueError:
            pass

    runner = object.__new__(VcatAgentRunner)
    for key_name, val in (('img', '/etc/passwd'), ('video', '/etc/passwd')):
        try:
            runner._resolve_media_value('a1', val, {}, is_media_field=True, key_name=key_name)
            assert False, f'expected ValueError for {key_name}={val}'
        except ValueError:
            pass
