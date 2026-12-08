from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import hashlib
import time

from fastapi.testclient import TestClient
import pytest

from backend.app.db import AgentPairCode, ExecutorNode, LoginSession, PublishAttempt, PublishTarget
from backend.app.main import create_app
from backend.app.operations.transport import RelayEventBus
from backend.app.publish_service.scheduler import run_once
from backend.app.security import SecretStore
from executor.vcat_agent import VcatAgentRunner


def test_secret_store_concurrent_initialization_uses_same_key(tmp_path):
    def _init_store(_idx: int) -> bytes:
        store = SecretStore(tmp_path)
        return store.encrypt("hello-secret").encode("utf-8")

    with ThreadPoolExecutor(max_workers=8) as pool:
        tokens = list(pool.map(_init_store, range(8)))

    final_store = SecretStore(tmp_path)
    for token in tokens:
        assert final_store.decrypt(token.decode("utf-8")) == "hello-secret"
    assert not list(tmp_path.glob(".master.key.*.tmp"))


def test_relay_event_bus_prunes_expired_ready_results_and_wakes_async():
    bus = RelayEventBus()
    bus._RESULT_TTL_SEC = 0.05
    bus.notify_result("stale-action")
    assert "stale-action" in bus._ready_results
    time.sleep(0.08)
    bus.notify_result("fresh-action")
    assert "stale-action" not in bus._ready_results
    assert "fresh-action" in bus._ready_results

    async def _verify_async_wakeup() -> bool:
        loop = asyncio.get_running_loop()
        ev = asyncio.Event()
        bus.subscribe_command("node-1", loop, ev)
        try:
            loop.call_later(0.02, bus.notify_command, "node-1")
            await asyncio.wait_for(ev.wait(), timeout=1.0)
            return True
        finally:
            bus.unsubscribe_command("node-1", loop, ev)

    assert asyncio.run(_verify_async_wakeup()) is True
    assert "node-1" not in bus._async_cmd_waiters


@pytest.mark.parametrize(
    "bad_url",
    [
        "file:///etc/passwd",
        "ftp://example.com/a.mp4",
        "http://user:pass@example.com/a.mp4",
        "http://127.0.0.1:8080/video.mp4",
        "http://localhost/video.mp4",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/internal.mp4",
        "http://192.168.1.10/lan.mp4",
        "http://[::1]/loopback.mp4",
    ],
)
def test_agent_external_url_validator_blocks_ssrf(bad_url: str):
    with pytest.raises(ValueError):
        VcatAgentRunner._validate_external_url(bad_url)


def test_scheduler_isolates_single_attempt_failure(tmp_path, monkeypatch):
    app = create_app(tmp_path)
    past_due = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat()
    with app.state.Session() as db:
        t1 = PublishTarget(
            id="t-fail",
            schedule_id="sched-fail",
            draft_id="d1",
            draft_version=1,
            platform="Douyin",
            account_id="acc1",
            execution_mode="publish",
            schedule_mode="auto_publish",
            schedule_owner="server",
            planned_at_utc=past_due,
            approved_snapshot_json={"title": "first"},
            snapshot_hash="snap-fail",
        )
        t2 = PublishTarget(
            id="t-ok",
            schedule_id="sched-ok",
            draft_id="d2",
            draft_version=1,
            platform="Douyin",
            account_id="acc1",
            execution_mode="publish",
            schedule_mode="auto_publish",
            schedule_owner="server",
            planned_at_utc=past_due,
            approved_snapshot_json={"title": "second"},
            snapshot_hash="snap-ok",
        )
        a1 = PublishAttempt(
            id="att-fail",
            target_id="t-fail",
            attempt_no=1,
            idempotency_key="idem-fail",
            state="QUEUED",
        )
        a2 = PublishAttempt(
            id="att-ok",
            target_id="t-ok",
            attempt_no=1,
            idempotency_key="idem-ok",
            state="QUEUED",
        )
        db.add_all([t1, t2, a1, a2])
        db.commit()

    executed: list[str] = []
    reconciled = {"called": False}

    def fake_execute_attempt(self, att_id: str, actor=None):
        executed.append(att_id)
        if att_id == "att-fail":
            raise RuntimeError("boom")

    def fake_reconcile(self, actor=None, min_interval_sec=5.0, limit=15):
        reconciled["called"] = True
        return {"reconciled": 1}

    monkeypatch.setattr("backend.app.operations.service.VcatOperationsService.execute_attempt", fake_execute_attempt)
    monkeypatch.setattr("backend.app.operations.service.VcatOperationsService.reconcile_active_attempts", fake_reconcile)

    worked = run_once(app)
    assert worked is True
    assert executed == ["att-fail", "att-ok"]
    assert reconciled["called"] is True


def test_login_purges_expired_sessions_and_preserves_pair_node_scope(tmp_path):
    app = create_app(tmp_path)
    client = TestClient(app)
    expired_ts = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()

    with app.state.Session() as db:
        db.add(LoginSession(id="expired-session-1", user_id="u-old", expires_at=expired_ts))
        db.commit()

    res = client.post("/api/auth/login", json={"username": "admin", "password": "admin"})
    assert res.status_code == 200

    with app.state.Session() as db:
        assert db.get(LoginSession, "expired-session-1") is None

        # Seed a non-client_local pair code and an existing client_local node for admin
        admin_user = db.query(ExecutorNode).first()
        assert admin_user is None
        existing_local = ExecutorNode(
            id="node-local-1",
            name="Admin Local",
            node_scope="client_local",
            owner_user_id="admin-owner",
            transport_mode="agent_relay",
            secret_hash=hashlib.sha256(b"secret1").hexdigest(),
            status="online",
        )
        code = "PAIR-HOSTED-123"
        pair = AgentPairCode(
            id="pair-hosted-1",
            code_hash=hashlib.sha256(code.encode()).hexdigest(),
            label="Hosted Node",
            node_scope="server_hosted",
            owner_user_id="admin-owner",
            created_by="admin-owner",
            expires_at=(datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat(),
        )
        db.add_all([existing_local, pair])
        db.commit()

    reg = client.post("/internal/agents/register", json={"pair_code": "PAIR-HOSTED-123", "node_name": "Hosted Worker"})
    assert reg.status_code == 200
    body = reg.json()
    assert body["node_scope"] == "server_hosted"
    assert body["revoked_old_nodes"] == 0

    with app.state.Session() as db:
        local_after = db.get(ExecutorNode, "node-local-1")
        assert local_after is not None
        assert local_after.status == "online"