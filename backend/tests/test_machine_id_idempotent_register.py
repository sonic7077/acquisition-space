"""Tests for stable machine_id fingerprinting, idempotent host reuse, and replace_node_id rebinding."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import subprocess
from types import SimpleNamespace
from urllib.parse import urlencode

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend.app.db import (
    AgentCommand,
    AuthChallenge,
    ExecutorNode,
    PlatformAccount,
    PromoterAccount,
    PublishAttempt,
    VcatActionLog,
    uid,
)
from backend.app.operations.node_dedup import reconcile_all_duplicate_nodes
from backend.tests.test_operations import _setup_workspace, start_mock_mcp_server
from executor import vcat_agent
from executor.vcat_agent import (
    VcatAgentRunner,
    detect_system_machine_id,
    handle_protocol_url_on_runner,
    resolve_machine_id,
)


def test_detect_system_machine_id_platforms_and_fallback(tmp_path, monkeypatch):
    # 1. macOS IOPlatformUUID
    monkeypatch.setattr(vcat_agent.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(
        vcat_agent.subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess(
            a[0],
            0,
            stdout='    |   "IOPlatformUUID" = "A1B2C3D4-E5F6-7890-ABCD-1234567890AB"\n',
            stderr="",
        ),
    )
    mac_id_1 = detect_system_machine_id()
    mac_id_2 = resolve_machine_id(tmp_path / "mac_state_1")
    mac_id_3 = resolve_machine_id(tmp_path / "mac_state_2")
    assert mac_id_1 is not None and mac_id_1.startswith("mach_") and len(mac_id_1) == 37
    assert mac_id_1 == mac_id_2 == mac_id_3
    assert (tmp_path / "mac_state_1" / "machine_id").read_text(encoding="utf-8").strip() == mac_id_1

    # 2. Windows MachineGuid via reg query fallback
    monkeypatch.setattr(vcat_agent.platform, "system", lambda: "Windows")
    monkeypatch.setattr(
        vcat_agent.subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess(
            a[0],
            0,
            stdout="HKEY_LOCAL_MACHINE\\SOFTWARE\\Microsoft\\Cryptography\n    MachineGuid    REG_SZ    11223344-5566-7788-99aa-bbccddeeff00\n",
            stderr="",
        ),
    )
    win_id = detect_system_machine_id()
    assert win_id is not None and win_id.startswith("mach_") and win_id != mac_id_1

    # 3. Linux /etc/machine-id
    monkeypatch.setattr(vcat_agent.platform, "system", lambda: "Linux")
    fake_etc = tmp_path / "etc_machine_id"
    fake_etc.write_text("0123456789abcdef0123456789abcdef\n", encoding="utf-8")
    orig_path = vcat_agent.Path

    class FakePath(type(tmp_path)):
        def __new__(cls, *args, **kwargs):
            if args and str(args[0]) == "/etc/machine-id":
                return orig_path(fake_etc)
            return orig_path(*args, **kwargs)

    monkeypatch.setattr(vcat_agent, "Path", FakePath)
    linux_id = detect_system_machine_id()
    monkeypatch.setattr(vcat_agent, "Path", orig_path)
    assert linux_id is not None and linux_id.startswith("mach_") and linux_id not in (mac_id_1, win_id)

    # 4. Hardware UUID unavailable (e.g. all zeros / error) -> fallback persisted in state_dir
    monkeypatch.setattr(vcat_agent.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(
        vcat_agent.subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess(
            a[0],
            0,
            stdout='    |   "IOPlatformUUID" = "00000000-0000-0000-0000-000000000000"\n',
            stderr="",
        ),
    )
    assert detect_system_machine_id() is None
    fb_dir = tmp_path / "fallback_state"
    fb_1 = resolve_machine_id(fb_dir)
    fb_2 = resolve_machine_id(fb_dir)
    assert fb_1.startswith("mach_") and fb_1 == fb_2
    assert (fb_dir / "machine_id").read_text(encoding="utf-8").strip() == fb_1


def test_idempotent_register_by_owner_and_machine_id(tmp_path):
    """Same user re-pairing on the same machine reuses ExecutorNode in-place without duplicates."""
    mcp_srv, mcp_url, _ = start_mock_mcp_server()
    try:
        app, admin, member, _, _, _, _, _ = _setup_workspace(tmp_path)
        same_machine = "mach_same_macbook_air_0001"

        # 1. First registration
        pair1 = admin.post("/api/ops/nodes/pair-code", json={"label": "张伟的MacBook Air"}).json()
        runner1 = VcatAgentRunner(
            server_url="http://testserver",
            mcp_url=mcp_url,
            mcp_token="mock-mcp-token-secret",
            state_dir=tmp_path / "run1",
            machine_id=same_machine,
            local_port=18899,
            min_interval_sec=0.0,
            poll_wait=0.0,
            server_http_client=TestClient(app),
        )
        reg1 = runner1.register(pair1["pair_code"], "张伟的MacBook Air")
        assert reg1["reused"] is False
        assert reg1["machine_id"] == same_machine
        old_secret = runner1.node_secret
        node_id_1 = reg1["node_id"]
        assert runner1.heartbeat_once()["ok"] is True

        # 2. Simulate wiping credentials / re-pairing on the SAME machine with a new port
        pair2 = admin.post("/api/ops/nodes/pair-code", json={"label": "本机执行端"}).json()
        runner2 = VcatAgentRunner(
            server_url="http://testserver",
            mcp_url=mcp_url,
            mcp_token="mock-mcp-token-secret",
            state_dir=tmp_path / "run2_wiped",
            machine_id=same_machine,
            local_port=18900,
            min_interval_sec=0.0,
            poll_wait=0.0,
            server_http_client=TestClient(app),
        )
        reg2 = runner2.register(pair2["pair_code"], "本机执行端")
        assert reg2["reused"] is True
        assert reg2["node_id"] == node_id_1
        assert reg2["node_name"] == "张伟的MacBook Air"  # default generic label preserves custom name
        assert reg2["node_secret"] != old_secret
        assert runner2.heartbeat_once()["ok"] is True

        # Old credential is invalidated immediately (401)
        with pytest.raises(httpx.HTTPStatusError) as old_exc:
            runner1.heartbeat_once()
        assert old_exc.value.response.status_code == 401

        # Total nodes for admin stays 1, with updated local_port
        nodes = admin.get("/api/ops/nodes").json()["nodes"]
        admin_nodes = [n for n in nodes if n["owner_user_id"] == reg1["owner_user_id"]]
        assert len(admin_nodes) == 1
        assert admin_nodes[0]["id"] == node_id_1
        assert admin_nodes[0]["local_port"] == 18900
        assert admin_nodes[0]["machine_id"] == same_machine
        assert admin_nodes[0]["status"] == "online"
        assert admin_nodes[0]["is_default"] is True

        # 3. Revoke node then re-pair on the SAME machine -> reactivates in-place (still 1 row, not revoked)
        assert admin.post(f"/api/ops/nodes/{node_id_1}/revoke").status_code == 200
        pair3 = admin.post("/api/ops/nodes/pair-code", json={"label": "张伟的新名字"}).json()
        reg3 = runner2.register(pair3["pair_code"], "张伟的新名字")
        assert reg3["reused"] is True
        assert reg3["node_id"] == node_id_1
        assert reg3["node_name"] == "张伟的新名字"
        assert reg3["is_default"] is True
        assert runner2.heartbeat_once()["ok"] is True

        nodes_after_revive = [n for n in admin.get("/api/ops/nodes").json()["nodes"] if n["owner_user_id"] == reg1["owner_user_id"]]
        assert len(nodes_after_revive) == 1
        assert nodes_after_revive[0]["status"] == "online"
        assert nodes_after_revive[0]["revoked_at"] is None

        # 4. Different user on the SAME physical machine gets their own separate node (no cross-user hijack)
        pair_member = member.post("/api/ops/nodes/pair-code", json={"label": "队员同机测试"}).json()
        runner_member = VcatAgentRunner(
            server_url="http://testserver",
            mcp_url=mcp_url,
            mcp_token="mock-mcp-token-secret",
            state_dir=tmp_path / "run_member",
            machine_id=same_machine,
            min_interval_sec=0.0,
            poll_wait=0.0,
            server_http_client=TestClient(app),
        )
        reg_member = runner_member.register(pair_member["pair_code"], "队员同机测试", replace_node_id=node_id_1)
        assert reg_member["reused"] is False
        assert reg_member["node_id"] != node_id_1
        # Admin's node remains unaffected and online
        assert runner2.heartbeat_once()["ok"] is True
    finally:
        mcp_srv.shutdown()


def test_explicit_replace_node_id_and_heartbeat_backfill(tmp_path):
    """Legacy nodes without machine_id can be reused via replace_node_id or after heartbeat backfill."""
    mcp_srv, mcp_url, _ = start_mock_mcp_server()
    try:
        app, admin, _, _, _, _, _, _ = _setup_workspace(tmp_path)
        client = TestClient(app)

        # 1. Register a legacy node (no machine_id supplied)
        pair_legacy = admin.post("/api/ops/nodes/pair-code", json={"label": "老版本Mac"}).json()
        reg_legacy = client.post(
            "/internal/agents/register",
            json={"pair_code": pair_legacy["pair_code"], "node_name": "老版本Mac", "agent_version": "3.3.0"},
        )
        assert reg_legacy.status_code == 200
        legacy_id = reg_legacy.json()["node_id"]
        assert reg_legacy.json()["machine_id"] is None

        # 2. Protocol repair carrying replace_node_id reuses the legacy node in-place and backfills machine_id
        pair_repair = admin.post("/api/ops/nodes/pair-code", json={"label": "老版本Mac"}).json()
        runner = VcatAgentRunner(
            server_url="http://testserver",
            mcp_url=mcp_url,
            mcp_token="mock-mcp-token-secret",
            state_dir=tmp_path / "legacy_repaired",
            machine_id="mach_upgraded_mac_9999",
            min_interval_sec=0.0,
            poll_wait=0.0,
            server_http_client=client,
        )
        proto_url = "acq-vcat-agent://repair?" + urlencode(
            {
                "server": "http://testserver",
                "code": pair_repair["pair_code"],
                "name": "老版本Mac",
                "replace_node_id": legacy_id,
                "action": "rebind_pair",
            }
        )
        res = handle_protocol_url_on_runner(runner, proto_url)
        assert res["ok"] is True
        assert res["pair"]["node_id"] == legacy_id
        assert res["pair"]["reused"] is True
        assert runner.node_id == legacy_id

        with app.state.Session() as db:
            node_row = db.get(ExecutorNode, legacy_id)
            assert node_row is not None
            assert node_row.machine_id == "mach_upgraded_mac_9999"

        # 3. Another legacy node without machine_id gets backfilled via heartbeat, then re-pair without replace_node_id reuses it
        pair_hb = admin.post("/api/ops/nodes/pair-code", json={"label": "心跳回填Mac"}).json()
        reg_hb = client.post(
            "/internal/agents/register",
            json={"pair_code": pair_hb["pair_code"], "node_name": "心跳回填Mac"},
        ).json()
        hb_node_id = reg_hb["node_id"]
        hb_secret = reg_hb["node_secret"]
        hb_resp = client.post(
            "/internal/agents/heartbeat",
            headers={"Authorization": f"Bearer {hb_secret}"},
            json={
                "mcp_ready": True,
                "vcat_version": "3.1.0",
                "machine_id": "mach_backfilled_via_hb",
                "capabilities": {"agent_version": "3.6.2"},
            },
        )
        assert hb_resp.status_code == 200
        assert hb_resp.json()["machine_id"] == "mach_backfilled_via_hb"

        pair_hb2 = admin.post("/api/ops/nodes/pair-code", json={"label": "心跳回填Mac"}).json()
        reg_hb2 = client.post(
            "/internal/agents/register",
            json={
                "pair_code": pair_hb2["pair_code"],
                "node_name": "心跳回填Mac",
                "machine_id": "mach_backfilled_via_hb",
            },
        ).json()
        assert reg_hb2["reused"] is True
        assert reg_hb2["node_id"] == hb_node_id

        # 4. Passing replace_node_id belonging to Machine A from Machine B must NOT hijack Machine A's node
        pair_diff = admin.post("/api/ops/nodes/pair-code", json={"label": "另一台新电脑"}).json()
        reg_diff = client.post(
            "/internal/agents/register",
            json={
                "pair_code": pair_diff["pair_code"],
                "node_name": "另一台新电脑",
                "machine_id": "mach_completely_different_pc",
                "replace_node_id": legacy_id,
            },
        ).json()
        assert reg_diff["reused"] is False
        assert reg_diff["node_id"] not in (legacy_id, hb_node_id)
    finally:
        mcp_srv.shutdown()


def test_register_reuses_offline_legacy_node_by_hw_signature_and_backfills_machine_id(tmp_path):
    """Re-pairing v3.7.1 without replace_node_id reuses offline v3.6.1 node (machine_id IS NULL) via hw signature."""
    app, admin, _, _, _, _, _, _ = _setup_workspace(tmp_path)
    client = TestClient(app)
    stale_ts = (datetime.now(timezone.utc) - timedelta(hours=23)).isoformat()
    legacy_id = uid()
    with app.state.Session() as db:
        from backend.app.db import User
        owner_id = db.scalar(select(User.id).where(User.username == "admin"))
        assert owner_id
        db.add(
            ExecutorNode(
                id=legacy_id,
                name="zhangweiar的MacBook Air",
                node_scope="client_local",
                owner_user_id=owner_id,
                machine_id=None,
                transport_mode="agent_relay",
                secret_hash=hashlib.sha256(b"legacy-secret-361").hexdigest(),
                status="online",
                vcat_version="3.1.0",
                capabilities_json={
                    "agent_version": "3.6.1",
                    "hostname": "zhangweiar的MacBook Air",
                    "os_platform": "darwin",
                    "arch": "arm64",
                    "local_port": 18900,
                },
                is_default=True,
                last_heartbeat_at=stale_ts,
            )
        )
        db.commit()

    pair = admin.post("/api/ops/nodes/pair-code", json={"label": "zhangweiar的MacBook Air"}).json()
    reg = client.post(
        "/internal/agents/register",
        json={
            "pair_code": pair["pair_code"],
            "node_name": "zhangweiar的MacBook Air",
            "agent_version": "3.7.1",
            "local_port": 18900,
            "machine_id": "mach_zhangwei_air_001",
            "hostname": "zhangweiar的MacBook Air",
            "os_platform": "darwin",
            "arch": "arm64",
        },
    )
    assert reg.status_code == 200
    body = reg.json()
    assert body["reused"] is True
    assert body["node_id"] == legacy_id
    assert body["machine_id"] == "mach_zhangwei_air_001"
    assert body["is_default"] is True

    nodes = [n for n in admin.get("/api/ops/nodes").json()["nodes"] if n["owner_user_id"] == owner_id]
    assert len(nodes) == 1
    assert nodes[0]["id"] == legacy_id
    assert nodes[0]["machine_id"] == "mach_zhangwei_air_001"
    assert nodes[0]["agent_version"] == "3.7.1"
    assert nodes[0]["is_default"] is True


def test_heartbeat_merges_existing_legacy_and_preserves_safety_guards(tmp_path):
    """Heartbeat on newer node merges offline same-machine legacy row losslessly without touching live or generic rows."""
    app, admin, _, _, _, _, _, _ = _setup_workspace(tmp_path)
    client = TestClient(app)
    from backend.app.db import User
    with app.state.Session() as db:
        owner_id = db.scalar(select(User.id).where(User.username == "admin"))
    assert owner_id
    stale_ts = (datetime.now(timezone.utc) - timedelta(hours=23)).isoformat()
    recent_ts = (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat()

    old_legacy_id = uid()
    live_legacy_id = uid()
    generic_legacy_id = uid()
    new_node_id = uid()
    new_secret = "vcat_node_live_secret_for_merge"
    acc_id = uid()
    promoter_id = uid()
    attempt_id = uid()
    cmd_id = uid()
    challenge_id = uid()

    with app.state.Session() as db:
        db.add_all(
            [
                ExecutorNode(
                    id=old_legacy_id,
                    name="zhangweiar的MacBook Air",
                    node_scope="client_local",
                    owner_user_id=owner_id,
                    machine_id=None,
                    transport_mode="agent_relay",
                    secret_hash=hashlib.sha256(b"old-secret-361").hexdigest(),
                    status="online",
                    vcat_version="3.1.0",
                    capabilities_json={
                        "agent_version": "3.6.1",
                        "hostname": "zhangweiar的MacBook Air",
                        "os_platform": "darwin",
                        "arch": "arm64",
                        "local_port": 18900,
                    },
                    is_default=True,
                    last_heartbeat_at=stale_ts,
                ),
                ExecutorNode(
                    id=live_legacy_id,
                    name="zhangweiar的MacBook Air",
                    node_scope="client_local",
                    owner_user_id=owner_id,
                    machine_id=None,
                    transport_mode="agent_relay",
                    secret_hash=hashlib.sha256(b"live-other-secret").hexdigest(),
                    status="online",
                    vcat_version="3.1.0",
                    capabilities_json={
                        "agent_version": "3.6.1",
                        "hostname": "zhangweiar的MacBook Air",
                        "os_platform": "darwin",
                        "arch": "arm64",
                        "local_port": 18899,
                    },
                    is_default=False,
                    last_heartbeat_at=recent_ts,
                ),
                ExecutorNode(
                    id=generic_legacy_id,
                    name="本机执行端",
                    node_scope="client_local",
                    owner_user_id=owner_id,
                    machine_id=None,
                    transport_mode="agent_relay",
                    secret_hash=hashlib.sha256(b"generic-secret").hexdigest(),
                    status="offline",
                    vcat_version="3.1.0",
                    capabilities_json={
                        "agent_version": "3.6.1",
                        "hostname": "本机执行端",
                        "os_platform": "darwin",
                        "arch": "arm64",
                    },
                    is_default=False,
                    last_heartbeat_at=stale_ts,
                ),
                ExecutorNode(
                    id=new_node_id,
                    name="zhangweiar的MacBook Air",
                    node_scope="client_local",
                    owner_user_id=owner_id,
                    machine_id="mach_zhangwei_air_002",
                    transport_mode="agent_relay",
                    secret_hash=hashlib.sha256(new_secret.encode()).hexdigest(),
                    status="online",
                    vcat_version="3.1.0",
                    capabilities_json={
                        "agent_version": "3.6.3",
                        "hostname": "zhangweiar的MacBook Air",
                        "os_platform": "darwin",
                        "arch": "arm64",
                        "local_port": 18900,
                    },
                    is_default=False,
                    last_heartbeat_at=recent_ts,
                ),
                PromoterAccount(
                    id=promoter_id,
                    node_id=old_legacy_id,
                    owner_user_id=owner_id,
                    nickname="张伟推广器",
                ),
                PlatformAccount(
                    id=acc_id,
                    node_id=old_legacy_id,
                    promoter_account_id=promoter_id,
                    owner_user_id=None,
                    vendor_uid="vuid_merge_test_001",
                    platform="Douyin",
                    nickname="测试抖音号",
                ),
                PublishAttempt(
                    id=attempt_id,
                    target_id="target_merge_test_001",
                    attempt_no=1,
                    idempotency_key=f"idem-{attempt_id}",
                    state="QUEUED",
                    node_id=old_legacy_id,
                ),
                AgentCommand(
                    id=cmd_id,
                    action_id=f"act-{cmd_id}",
                    node_id=old_legacy_id,
                    tool_name="vcat_list_accounts",
                    status="queued",
                ),
                AuthChallenge(
                    id=challenge_id,
                    node_id=old_legacy_id,
                    platform="Douyin",
                    challenge_type="new_account_iframe",
                    status="WAITING_SCAN",
                    expires_at=(datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat(),
                ),
            ]
        )
        db.commit()

    hb = client.post(
        "/internal/agents/heartbeat",
        headers={"Authorization": f"Bearer {new_secret}"},
        json={
            "mcp_ready": True,
            "vcat_version": "3.1.0",
            "machine_id": "mach_zhangwei_air_002",
            "local_port": 18900,
            "capabilities": {
                "agent_version": "3.7.1",
                "hostname": "zhangweiar的MacBook Air",
                "os_platform": "darwin",
                "arch": "arm64",
            },
        },
    )
    assert hb.status_code == 200
    assert hb.json()["merged_old_nodes"] == 1

    with app.state.Session() as db:
        assert db.get(ExecutorNode, old_legacy_id) is None
        kept = db.get(ExecutorNode, new_node_id)
        assert kept is not None
        assert kept.is_default is True
        # Live second legacy node & generic-hostname legacy node must NOT be touched
        assert db.get(ExecutorNode, live_legacy_id) is not None
        assert db.get(ExecutorNode, generic_legacy_id) is not None
        # All references migrated losslessly
        acc = db.get(PlatformAccount, acc_id)
        assert acc is not None and acc.node_id == new_node_id and acc.owner_user_id == owner_id
        pa = db.get(PromoterAccount, promoter_id)
        assert pa is not None and pa.node_id == new_node_id
        att = db.get(PublishAttempt, attempt_id)
        assert att is not None and att.node_id == new_node_id and att.node_name_snapshot == "zhangweiar的MacBook Air"
        cmd = db.get(AgentCommand, cmd_id)
        assert cmd is not None and cmd.status == "expired"
        ch = db.get(AuthChallenge, challenge_id)
        assert ch is not None and ch.node_id == new_node_id
        logs = list(
            db.scalars(
                select(VcatActionLog).where(
                    VcatActionLog.node_id == new_node_id,
                    VcatActionLog.action_type == "merge_duplicate_node",
                )
            )
        )
        assert len(logs) == 1
        assert old_legacy_id in (logs[0].request_summary_json or {}).get("merged_node_ids", [])


def test_startup_reconcile_merges_same_machine_id_and_legacy_duplicates(tmp_path):
    """Startup reconciliation idempotently converges both same-machine_id and legacy offline duplicates per user."""
    app, admin, member, _, _, _, _, _ = _setup_workspace(tmp_path)
    from backend.app.db import User
    with app.state.Session() as db:
        admin_id = db.scalar(select(User.id).where(User.username == "admin"))
        member_id = db.scalar(select(User.id).where(User.username == "member1"))
    assert admin_id and member_id
    stale_ts = (datetime.now(timezone.utc) - timedelta(hours=12)).isoformat()
    recent_ts = (datetime.now(timezone.utc) - timedelta(seconds=10)).isoformat()

    n_mid_new = uid()
    n_mid_old = uid()
    n_leg_new = uid()
    n_leg_old = uid()
    n_member = uid()

    with app.state.Session() as db:
        db.add_all(
            [
                ExecutorNode(
                    id=n_mid_new,
                    name="主机A-新",
                    node_scope="client_local",
                    owner_user_id=admin_id,
                    machine_id="mach_startup_dup_001",
                    transport_mode="agent_relay",
                    secret_hash=hashlib.sha256(b"s1").hexdigest(),
                    status="online",
                    capabilities_json={"hostname": "Admin-MBP-A", "os_platform": "darwin", "arch": "arm64"},
                    is_default=False,
                    last_heartbeat_at=recent_ts,
                ),
                ExecutorNode(
                    id=n_mid_old,
                    name="主机A-旧",
                    node_scope="client_local",
                    owner_user_id=admin_id,
                    machine_id="mach_startup_dup_001",
                    transport_mode="agent_relay",
                    secret_hash=hashlib.sha256(b"s2").hexdigest(),
                    status="offline",
                    capabilities_json={"hostname": "Admin-MBP-A", "os_platform": "darwin", "arch": "arm64"},
                    is_default=True,
                    last_heartbeat_at=stale_ts,
                ),
                ExecutorNode(
                    id=n_leg_new,
                    name="主机B-新",
                    node_scope="client_local",
                    owner_user_id=admin_id,
                    machine_id="mach_startup_dup_002",
                    transport_mode="agent_relay",
                    secret_hash=hashlib.sha256(b"s3").hexdigest(),
                    status="online",
                    capabilities_json={"hostname": "Alice-MacBook-Pro", "os_platform": "darwin", "arch": "arm64"},
                    is_default=False,
                    last_heartbeat_at=recent_ts,
                ),
                ExecutorNode(
                    id=n_leg_old,
                    name="主机B-旧",
                    node_scope="client_local",
                    owner_user_id=admin_id,
                    machine_id=None,
                    transport_mode="agent_relay",
                    secret_hash=hashlib.sha256(b"s4").hexdigest(),
                    status="online",
                    capabilities_json={"hostname": "Alice-MacBook-Pro", "os_platform": "darwin", "arch": "arm64"},
                    is_default=False,
                    last_heartbeat_at=stale_ts,
                ),
                ExecutorNode(
                    id=n_member,
                    name="队员同机",
                    node_scope="client_local",
                    owner_user_id=member_id,
                    machine_id="mach_startup_dup_001",
                    transport_mode="agent_relay",
                    secret_hash=hashlib.sha256(b"s5").hexdigest(),
                    status="online",
                    capabilities_json={"hostname": "Admin-MBP-A", "os_platform": "darwin", "arch": "arm64"},
                    is_default=True,
                    last_heartbeat_at=stale_ts,
                ),
            ]
        )
        db.commit()

    stats = reconcile_all_duplicate_nodes(app.state.Session)
    assert stats["merged_nodes"] == 2
    assert stats["merged_groups"] == 2

    with app.state.Session() as db:
        kept_a = db.get(ExecutorNode, n_mid_new)
        assert kept_a is not None and kept_a.is_default is True
        assert db.get(ExecutorNode, n_mid_old) is None
        assert db.get(ExecutorNode, n_leg_new) is not None
        assert db.get(ExecutorNode, n_leg_old) is None
        assert db.get(ExecutorNode, n_member) is not None

    # Idempotent second run
    stats2 = reconcile_all_duplicate_nodes(app.state.Session)
    assert stats2["merged_nodes"] == 0
