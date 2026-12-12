from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import threading
import time

from fastapi.testclient import TestClient
from sqlalchemy.pool import NullPool

from backend.app.db import ExecutorNode, PlatformAccount, PublishAttempt, PublishTarget, Record, User, now, uid
from backend.app.main import create_app
from backend.app.manage import reset_password
from backend.app.operations.wechat_draft import WechatDraftResult, WechatVerifyResult


def _login_admin(app, client: TestClient) -> None:
    reset_password(app, 'admin', 'Admin-123456!')
    res = client.post('/api/auth/login', json={'username': 'admin', 'password': 'Admin-123456!'})
    assert res.status_code == 200, res.text


def test_sqlite_uses_nullpool_and_health_reports_pool(tmp_path):
    app = create_app(tmp_path)
    engine = app.state.Session.kw['bind']
    assert isinstance(engine.pool, NullPool)
    with TestClient(app) as client:
        res = client.get('/api/health')
        assert res.status_code == 200
        body = res.json()
        assert body['status'] == 'ok'
        assert body['db_pool'] == 'NullPool'


def test_high_concurrency_exceeds_old_queuepool_limit(tmp_path):
    """30 simultaneous threads (2x old QueuePool 5+10=15 cap) must all complete without TimeoutError."""
    app = create_app(tmp_path)
    with TestClient(app) as seed_client:
        _login_admin(app, seed_client)
        created = seed_client.post(
            '/api/records/materials',
            json={'title': '并发压测母素材', 'body': '正文内容', 'platform': '抖音'},
        )
        assert created.status_code == 200, created.text
        mat_id = created.json()['id']
        cookie = seed_client.cookies.get('session')
        assert cookie

    # Also keep 18 raw DB sessions open simultaneously while API requests run,
    # directly proving the engine no longer caps concurrent connections at 15.
    held_sessions = []
    try:
        for _ in range(18):
            s = app.state.Session()
            s.connection().exec_driver_sql('SELECT 1')
            held_sessions.append(s)

        errors: list[str] = []

        def _worker(idx: int) -> None:
            with TestClient(app, cookies={'session': cookie}) as c:
                r1 = c.get('/api/notifications?limit=20')
                if r1.status_code != 200:
                    errors.append(f'notif:{idx}:{r1.status_code}:{r1.text}')
                r2 = c.get('/api/records/materials')
                if r2.status_code != 200:
                    errors.append(f'mats:{idx}:{r2.status_code}:{r2.text}')
                if idx % 3 == 0:
                    r3 = c.patch(
                        f'/api/records/materials/{mat_id}',
                        json={'note': f'concurrent-update-{idx}'},
                    )
                    if r3.status_code != 200:
                        errors.append(f'patch:{idx}:{r3.status_code}:{r3.text}')

        with ThreadPoolExecutor(max_workers=24) as pool:
            list(pool.map(_worker, range(24)))

        assert errors == []
    finally:
        for s in held_sessions:
            s.close()


def test_slow_external_http_does_not_hold_sqlite_write_lock(tmp_path, monkeypatch):
    """Slow external HTTP inside POST routes must release BEGIN IMMEDIATE before I/O."""
    app = create_app(tmp_path)
    entered_http = threading.Event()
    release_http = threading.Event()

    def _slow_verify(*, app_id: str, app_secret: str) -> WechatVerifyResult:
        entered_http.set()
        release_http.wait(timeout=5.0)
        return WechatVerifyResult(ok=True, draft_count=2)

    monkeypatch.setattr('backend.app.operations.wechat_draft.verify_official_account', _slow_verify)

    with TestClient(app) as client:
        _login_admin(app, client)
        cookie = client.cookies.get('session')
        mat = client.post(
            '/api/records/materials',
            json={'title': '锁隔离验证素材', 'body': '正文', 'platform': '抖音'},
        ).json()

        slow_result: dict[str, int] = {}

        def _run_slow_post():
            with TestClient(app, cookies={'session': cookie}) as c:
                r = c.post(
                    '/api/settings/wechat/check',
                    json={'app_id': 'wx1234567890abcdef', 'app_secret': 'secret-123'},
                )
                slow_result['status'] = r.status_code

        t = threading.Thread(target=_run_slow_post, daemon=True)
        t.start()
        assert entered_http.wait(timeout=3.0), 'slow verify_official_account was not entered'

        # While the slow POST is blocked inside external HTTP, a concurrent write must finish immediately.
        started = time.monotonic()
        patch_res = client.patch(
            f'/api/records/materials/{mat["id"]}',
            json={'status': 'pending_rewrite'},
        )
        elapsed = time.monotonic() - started
        release_http.set()
        t.join(timeout=5.0)

        assert patch_res.status_code == 200, patch_res.text
        assert elapsed < 1.0, f'concurrent write was blocked for {elapsed:.2f}s by slow external HTTP'
        assert slow_result.get('status') == 200


def test_notifications_reuses_request_db_without_nested_session(tmp_path, monkeypatch):
    app = create_app(tmp_path)
    ops_service = app.state.ops_service

    with app.state.Session() as db:
        admin = db.query(User).filter(User.username == 'admin').first()
        assert admin is not None
        db.add(ExecutorNode(
            id=uid(),
            owner_user_id=admin.id,
            name='local-mac',
            node_scope='client_local',
            transport_mode='agent_relay',
            status='online',
            secret_hash='test-hash',
            created_at=now(),
            updated_at=now(),
        ))
        db.commit()

    nested_calls: list[str] = []
    orig_session = ops_service.Session

    def _forbid_nested_session():
        nested_calls.append('opened_nested_session')
        return orig_session()

    # Force trigger_idle_dm_heartbeat to actually check node availability (bypass pytest env skip)
    orig_trigger = ops_service.trigger_idle_dm_heartbeat

    def _forced_trigger(actor, *, interval_sec=90.0, force=False, db=None):
        assert db is not None, 'GET /api/notifications must pass its db session into trigger_idle_dm_heartbeat'
        monkeypatch.setattr(ops_service, 'Session', _forbid_nested_session)
        try:
            # Verify the helper itself queries using the passed db without calling ops_service.Session()
            assert ops_service._has_idle_online_node_for_actor(actor, db=db) is True
        finally:
            monkeypatch.setattr(ops_service, 'Session', orig_session)
        return orig_trigger(actor, interval_sec=interval_sec, force=False, db=db)

    monkeypatch.setattr(ops_service, 'trigger_idle_dm_heartbeat', _forced_trigger)

    with TestClient(app) as client:
        _login_admin(app, client)
        res = client.get('/api/notifications?limit=20')
        assert res.status_code == 200, res.text
        assert nested_calls == []


def test_wechat_publish_attempt_releases_session_before_external_upload(tmp_path, monkeypatch):
    """Both WeChat verify (upsert_wechat_account) and draft push (_execute_draft_or_publish_attempt)
    must close their DB session and release SQLite write lock before external HTTP I/O."""
    from datetime import datetime, timezone
    from backend.app.publish_worker import run_once as run_publish_worker_once

    app = create_app(tmp_path)
    ops_service = app.state.ops_service
    orig_session = ops_service.Session
    open_sessions = {'count': 0}

    class _TrackedSession:
        def __init__(self, inner):
            self._inner = inner

        def __enter__(self):
            open_sessions['count'] += 1
            return self._inner.__enter__()

        def __exit__(self, exc_type, exc, tb):
            try:
                return self._inner.__exit__(exc_type, exc, tb)
            finally:
                open_sessions['count'] -= 1

    monkeypatch.setattr(ops_service, 'Session', lambda: _TrackedSession(orig_session()))

    observed_open_during_verify: list[int] = []
    observed_open_during_upload: list[int] = []
    concurrent_writes_ok: list[bool] = []

    def _probe_no_write_lock() -> None:
        with orig_session() as probe_db:
            probe_db.connection().exec_driver_sql('BEGIN IMMEDIATE')
            probe_db.rollback()
            concurrent_writes_ok.append(True)

    def _fake_verify(*, app_id: str, app_secret: str) -> WechatVerifyResult:
        observed_open_during_verify.append(open_sessions['count'])
        _probe_no_write_lock()
        return WechatVerifyResult(ok=True, draft_count=3)

    def _fake_push(**kwargs) -> WechatDraftResult:
        observed_open_during_upload.append(open_sessions['count'])
        _probe_no_write_lock()
        return WechatDraftResult(ok=True, media_id='wx-media-123', mode='official_api', uploaded_body_images=0)

    monkeypatch.setattr('backend.app.operations.service.verify_official_account', _fake_verify)
    monkeypatch.setattr('backend.app.operations.service.push_official_account_draft', _fake_push)

    with TestClient(app) as client:
        _login_admin(app, client)
        team = client.post('/api/teams', json={'name': '稳定性测试组'}).json()
        ip = client.post('/api/ips', json={'name': '测试IP', 'team_id': team['id']}).json()

        acc_res = client.post('/api/ops/accounts/wechat', json={
            'nickname': '稳定性测试公众号',
            'app_id': 'wx1234567890abcdef',
            'app_secret': 'secret-xyz',
            'author': '测试',
            'certified': False,
            'verify': True,
        })
        assert acc_res.status_code == 200, acc_res.text
        acc_id = acc_res.json()['id']

        draft_res = client.post('/api/drafts', json={
            'ip_id': ip['id'],
            'skill': 'gzh-writer',
            'title': '公众号稳定性验证',
            'body': '一、核心问题\n测试正文内容足够长度，确保可以正常通过审稿校验并推送草稿。',
            'fact_status': 'none',
        })
        assert draft_res.status_code in (200, 201), draft_res.text
        draft_id = draft_res.json()['id']
        assert client.post(f'/api/drafts/{draft_id}/approve', json={'version': 1}).status_code == 200

        sched_res = client.post('/api/schedules', json={
            'draft_id': draft_id,
            'draft_version': 1,
            'platform': '公众号',
            'account_id': acc_id,
            'mode': 'draft',
            'schedule_mode': 'immediate_draft',
            'schedule_owner': 'server',
            'content_type': 'wechat_draft',
            'planned_at': datetime.now(timezone.utc).isoformat(),
        })
        assert sched_res.status_code in (200, 201), sched_res.text
        assert run_publish_worker_once(app) is True

    assert observed_open_during_verify == [0], f'Expected 0 open sessions during verify, got {observed_open_during_verify}'
    assert observed_open_during_upload == [0], f'Expected 0 open sessions during upload, got {observed_open_during_upload}'
    assert concurrent_writes_ok == [True, True]


def test_nullpool_keeps_wal_shm_alive_for_readonly_snapshot(tmp_path):
    """External read-only SQLite backups (?mode=ro in a read-only dir) must succeed even when NullPool is idle."""
    import os
    import sqlite3

    app = create_app(tmp_path)
    db_path = tmp_path / 'system.db'
    shm_path = tmp_path / 'system.db-shm'
    with app.state.Session() as db:
        assert db.query(User).count() >= 1
    # All request sessions are now closed under NullPool, yet WAL -shm must remain initialized.
    assert shm_path.exists()

    os.chmod(tmp_path, 0o555)
    try:
        ro = sqlite3.connect(f'file:{db_path}?mode=ro', uri=True)
        try:
            cnt = ro.execute('SELECT count(*) FROM users').fetchone()[0]
            assert cnt >= 1
        finally:
            ro.close()
    finally:
        os.chmod(tmp_path, 0o755)
        app.state.Session.kw['bind'].dispose()
