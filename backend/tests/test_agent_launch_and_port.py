"""Tests for agent launch-session reporting, port conflict diagnosis, anti-hijack, and dynamic port switching."""
from __future__ import annotations

import socket
import threading
import time
from urllib.parse import parse_qs, urlparse

import httpx
from fastapi.testclient import TestClient

from backend.app.main import create_app
from backend.app.manage import reset_password
from executor import vcat_agent as agent_mod
from executor.vcat_agent import (
    VcatAgentRunner,
    find_available_local_port,
    forward_protocol_url_to_running_instance,
    inspect_port_occupier,
    is_same_agent_running_on_port,
    run_agent_forever,
    sign_local_self_ticket,
    start_local_helper_server,
)


def _alloc_free_port(exclude: set[int] | None = None) -> int:
    excl = exclude or set()
    for _ in range(30):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        if port not in excl:
            return port
    raise RuntimeError("unable to allocate free port")


def _login_admin(app) -> TestClient:
    reset_password(app, "admin", "Admin-123456!")
    client = TestClient(app)
    r = client.post("/api/auth/login", json={"username": "admin", "password": "Admin-123456!"})
    assert r.status_code == 200, r.text
    return client


def _create_member(admin: TestClient, app, username: str = "op_launch_user") -> TestClient:
    team = admin.post("/api/teams", json={"name": "测试组"}).json()
    ip = admin.post("/api/ips", json={"name": "测试IP", "team_id": team["id"]}).json()
    r = admin.post(
        "/api/users",
        json={
            "username": username,
            "name": "运营成员",
            "password": "Member-123456!",
            "role": "member",
            "team_id": team["id"],
            "ip_ids": [ip["id"]],
        },
    )
    assert r.status_code == 200, r.text
    member = TestClient(app)
    lr = member.post("/api/auth/login", json={"username": username, "password": "Member-123456!"})
    assert lr.status_code == 200, lr.text
    return member


def test_launch_session_lifecycle_and_auth(tmp_path):
    app = create_app(tmp_path)
    admin = _login_admin(app)
    member = _create_member(admin, app)

    res = admin.post("/api/ops/agent/launch-session", json={"port": 18899, "action": "start"})
    assert res.status_code == 200, res.text
    sess = res.json()
    launch_id = sess["launch_id"]
    assert sess["status"] == "pending"
    assert sess["requested_port"] == 18899
    assert sess["protocol_url"].startswith("acq-vcat-agent://start?")

    parsed = urlparse(sess["protocol_url"])
    qs = parse_qs(parsed.query)
    launch_token = qs["launch_token"][0]
    assert qs["launch_id"][0] == launch_id
    assert qs["port"][0] == "18899"

    # Member cannot inspect admin's launch session
    assert member.get(f"/api/ops/agent/launch-session/{launch_id}").status_code == 403

    # Wrong token is rejected with 401
    bad = TestClient(app).post(
        "/internal/agents/launch-report",
        json={
            "launch_id": launch_id,
            "launch_token": "wrong-token",
            "status": "port_occupied",
            "error_code": "PORT_OCCUPIED",
            "message": "bad",
        },
    )
    assert bad.status_code == 401

    # Valid port_occupied report is recorded and readable by owner
    rep = TestClient(app).post(
        "/internal/agents/launch-report",
        json={
            "launch_id": launch_id,
            "launch_token": launch_token,
            "status": "port_occupied",
            "error_code": "PORT_OCCUPIED",
            "message": "启动失败：服务端口 18899 已被其他服务占用",
            "requested_port": 18899,
            "suggested_port": 18900,
            "occupier": {
                "kind": "other_agent",
                "port": 18899,
                "pid": 8663,
                "server_url": "http://127.0.0.1:18787",
                "summary": "另一套环境的执行端（连向 http://127.0.0.1:18787，PID 8663）",
            },
        },
    )
    assert rep.status_code == 200, rep.text

    polled = admin.get(f"/api/ops/agent/launch-session/{launch_id}").json()
    assert polled["status"] == "port_occupied"
    assert polled["error_code"] == "PORT_OCCUPIED"
    assert polled["suggested_port"] == 18900
    assert polled["occupier"]["kind"] == "other_agent"
    assert polled["occupier"]["pid"] == 8663
    assert "token_hash" not in polled

    # Member can also create their own change_port session and receive started report
    m_sess = member.post("/api/ops/agent/launch-session", json={"port": 18905, "action": "change_port"}).json()
    m_qs = parse_qs(urlparse(m_sess["protocol_url"]).query)
    assert m_qs["change_port"][0] == "1"
    m_rep = TestClient(app).post(
        "/internal/agents/launch-report",
        json={
            "launch_id": m_sess["launch_id"],
            "launch_token": m_qs["launch_token"][0],
            "status": "started",
            "requested_port": 18905,
            "active_port": 18905,
            "message": "本机服务端口已切换为 18905 并立即生效",
        },
    )
    assert m_rep.status_code == 200
    m_polled = member.get(f"/api/ops/agent/launch-session/{m_sess['launch_id']}").json()
    assert m_polled["status"] == "started"
    assert m_polled["active_port"] == 18905


def test_inspect_port_occupier_and_anti_hijack(tmp_path):
    port = _alloc_free_port()
    state_a = tmp_path / "state_dev"
    state_b = tmp_path / "state_prod"
    runner_a = VcatAgentRunner(
        server_url="http://127.0.0.1:18787",
        mcp_url="http://127.0.0.1:3199/mcp",
        mcp_token="",
        state_dir=state_a,
        local_port=port,
        vcat_inspector=lambda *_a, **_kw: {"status": "ready", "installed": True, "running": True},
    )
    srv = start_local_helper_server(runner_a, runner_a.server_url, port=port)
    assert srv is not None
    try:
        same_info = inspect_port_occupier(
            port,
            expected_state_dir=state_a,
            expected_server_url="http://127.0.0.1:18787",
        )
        assert same_info["kind"] == "same_agent"
        assert is_same_agent_running_on_port(state_a, port) is True

        other_info = inspect_port_occupier(
            port,
            expected_state_dir=state_b,
            expected_server_url="https://82.157.63.101:18444",
        )
        assert other_info["kind"] == "other_agent"
        assert other_info["server_url"] == "http://127.0.0.1:18787"
        assert "http://127.0.0.1:18787" in other_info["summary"]
        assert is_same_agent_running_on_port(state_b, port) is False

        # Anti-hijack: prod state_dir must NOT forward protocol URL to dev agent sitting on the port
        forwarded = forward_protocol_url_to_running_instance(
            f"acq-vcat-agent://start?server=https://82.157.63.101:18444&port={port}",
            local_port=port,
            state_dir=state_b,
        )
        assert forwarded is False
    finally:
        srv.shutdown()
        srv.server_close()


def test_cold_start_port_occupied_reports_to_server_and_exits_2(tmp_path):
    app = create_app(tmp_path)
    admin = _login_admin(app)

    # Occupy a loopback TCP port with an unrelated listener
    blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    blocker.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    blocker.bind(("127.0.0.1", 0))
    blocker.listen(1)
    occupied_port = blocker.getsockname()[1]

    try:
        sess = admin.post(
            "/api/ops/agent/launch-session",
            json={"port": occupied_port, "server_url": "http://testserver", "action": "start"},
        ).json()
        launch_id = sess["launch_id"]
        proto_url = sess["protocol_url"]

        state_dir = tmp_path / "cold_agent_state"
        runner = VcatAgentRunner(
            server_url="http://testserver",
            mcp_url="http://127.0.0.1:3199/mcp",
            mcp_token="",
            state_dir=state_dir,
            local_port=occupied_port,
            server_http_client=TestClient(app),
            vcat_inspector=lambda *_a, **_kw: {"status": "ready", "installed": True, "running": True},
        )
        rc = run_agent_forever(
            runner,
            state_dir=state_dir,
            poll_wait=0.0,
            stop_event=threading.Event(),
            handle_url=proto_url,
        )
        assert rc == 2

        polled = admin.get(f"/api/ops/agent/launch-session/{launch_id}").json()
        assert polled["status"] == "port_occupied"
        assert polled["error_code"] == "PORT_OCCUPIED"
        assert polled["requested_port"] == occupied_port
        assert polled["suggested_port"] is not None
        assert polled["suggested_port"] != occupied_port
        assert str(occupied_port) in (polled["message"] or "")
    finally:
        blocker.close()


def test_rebind_local_port_runtime_and_conflict_409(tmp_path):
    app = create_app(tmp_path)
    admin = _login_admin(app)

    port_a = _alloc_free_port()
    port_c = _alloc_free_port(exclude={port_a})
    blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    blocker.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    blocker.bind(("127.0.0.1", 0))
    blocker.listen(1)
    port_b = blocker.getsockname()[1]

    pair = admin.post("/api/ops/nodes/pair-code", json={"label": "PortSwitchNode"}).json()
    state_dir = tmp_path / "rebind_agent_state"
    runner = VcatAgentRunner(
        server_url="http://testserver",
        mcp_url="http://127.0.0.1:3199/mcp",
        mcp_token="",
        state_dir=state_dir,
        local_port=port_a,
        server_http_client=TestClient(app),
        vcat_inspector=lambda *_a, **_kw: {"status": "ready", "installed": True, "running": True},
    )
    runner.register(pair["pair_code"], "PortSwitchNode")
    srv_a = start_local_helper_server(runner, runner.server_url, port=port_a)
    assert srv_a is not None
    runner._helper_server = srv_a

    try:
        ticket = sign_local_self_ticket(state_dir)
        assert ticket

        # Switching to occupied port_b fails with 409 PORT_OCCUPIED and keeps port_a running
        with httpx.Client(timeout=5.0, trust_env=False) as c:
            r_conflict = c.post(
                f"http://127.0.0.1:{port_a}/local/repair",
                headers={"X-Local-Ticket": ticket},
                json={"action": "change_port", "local_port": port_b, "server_url": "http://testserver"},
            )
            assert r_conflict.status_code == 409, r_conflict.text
            body_c = r_conflict.json()
            assert body_c["code"] == "PORT_OCCUPIED"
            assert body_c["port"] == port_b
            assert body_c["suggested_port"] is not None

            # Original port_a is still healthy
            assert c.get(f"http://127.0.0.1:{port_a}/health").status_code == 200

            # Switching to free port_c succeeds, persists env, serves on port_c, and updates server node local_port
            r_ok = c.post(
                f"http://127.0.0.1:{port_a}/local/repair",
                headers={"X-Local-Ticket": ticket},
                json={"action": "change_port", "local_port": port_c, "server_url": "http://testserver"},
            )
            assert r_ok.status_code == 200, r_ok.text
            assert r_ok.json()["local_port"] == port_c

            h_new = c.get(f"http://127.0.0.1:{port_c}/health")
            assert h_new.status_code == 200
            assert h_new.json()["local_port"] == port_c
            assert h_new.json()["supports_port_change"] is True

        env_text = (state_dir / "vcat_agent.env").read_text(encoding="utf-8")
        assert f"VCAT_LOCAL_PORT={port_c}" in env_text

        nodes = admin.get("/api/ops/nodes").json()["nodes"]
        nd = next(n for n in nodes if n["id"] == runner.node_id)
        assert nd["local_port"] == port_c

        # Verify find_available_local_port skips occupied port_b
        avail = find_available_local_port(port_b, exclude=port_b)
        assert avail is not None and avail != port_b
    finally:
        blocker.close()
        time.sleep(0.45)
        if runner._helper_server is not None:
            runner._helper_server.shutdown()
            runner._helper_server.server_close()
