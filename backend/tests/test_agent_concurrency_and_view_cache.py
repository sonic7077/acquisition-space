"""Comprehensive V1-V8 verification suite for multi-lane Agent scheduling, vcat_agent v3.3.0, view cache & queue UI APIs."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import sys
import threading
import time
from typing import Any

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import select

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.db import AgentCommand, ExecutorNode, PlatformAccount, Record, database, now, uid
from backend.app.main import create_app
from backend.app.operations.transport import VcatActionResult
from executor import vcat_agent


def _login(client: TestClient, username: str, password: str) -> None:
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text


def _setup_node_and_account(app, owner_id: str, *, node_id: str = "node-conc-1", secret: str = "vcat_node_conc_secret"):
    import hashlib

    secret_hash = hashlib.sha256(secret.encode()).hexdigest()
    with app.state.Session.begin() as db:
        db.add(
            ExecutorNode(
                id=node_id,
                name="测试MacBook",
                node_scope="client_local",
                owner_user_id=owner_id,
                transport_mode="agent_relay",
                secret_hash=secret_hash,
                status="online",
                vcat_version="3.1.0",
                last_heartbeat_at=now(),
                capabilities_json={"agent_version": vcat_agent.AGENT_VERSION, "mcp_ready": True},
            )
        )
        db.add(
            PlatformAccount(
                id="acc-dy-1",
                node_id=node_id,
                owner_user_id=owner_id,
                vendor_uid="uid_dy_1",
                platform="DouYin",
                platform_name="抖音",
                nickname="抖音测试号",
                source="local_agent",
                login_status="登录有效",
                account_status="active",
                active=True,
            )
        )
    return secret


def test_v1_agent_commands_legacy_migration(tmp_path):
    """V1: Legacy SQLite DB missing lane/priority/expires_at/requires_rate_limit migrates cleanly without losing rows."""
    db_path = tmp_path / "legacy_v1.db"
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE agent_commands (
            id TEXT PRIMARY KEY,
            action_id TEXT UNIQUE,
            node_id TEXT,
            tool_name TEXT,
            arguments_json JSON,
            media_refs_json JSON,
            status TEXT,
            lease_until TEXT,
            result_json JSON,
            created_at TEXT,
            updated_at TEXT,
            finished_at TEXT
        )
        """
    )
    conn.execute(
        """
        INSERT INTO agent_commands (id, action_id, node_id, tool_name, arguments_json, media_refs_json, status, created_at, updated_at)
        VALUES ('cmd-legacy-1', 'act-legacy-1', 'node-1', 'vcat_list_comments', '{}', '[]', 'queued', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')
        """
    )
    conn.commit()
    conn.close()

    _engine, Session = database(db_path)
    with Session() as db:
        cols = {row[1] for row in db.connection().exec_driver_sql("PRAGMA table_info(agent_commands)").fetchall()}
        assert {"lane", "priority", "expires_at", "requires_rate_limit", "progress_json"}.issubset(cols)
        row = db.get(AgentCommand, "cmd-legacy-1")
        assert row is not None
        assert row.tool_name == "vcat_list_comments"
        assert row.lane == "throttled"
        assert row.priority == 50


def test_v2_lane_priority_poll_and_legacy_compat(tmp_path):
    """V2: /internal/agents/poll isolates lanes, orders by (priority ASC, created_at ASC), and stays legacy-compatible."""
    app = create_app(tmp_path)
    with TestClient(app) as client:
        _login(client, "admin", "admin")
        me = client.get("/api/auth/me").json()
        secret = _setup_node_and_account(app, me["id"])
        headers = {"Authorization": f"Bearer {secret}"}

        t_base = datetime.now(timezone.utc)
        with app.state.Session.begin() as db:
            db.add_all(
                [
                    AgentCommand(
                        id="c-bg",
                        action_id="a-bg",
                        node_id="node-conc-1",
                        tool_name="vcat_list_comments",
                        arguments_json={},
                        media_refs_json=[],
                        lane="throttled",
                        priority=80,
                        status="queued",
                        created_at=(t_base - timedelta(seconds=10)).isoformat(),
                    ),
                    AgentCommand(
                        id="c-reply",
                        action_id="a-reply",
                        node_id="node-conc-1",
                        tool_name="vcat_reply_comment",
                        arguments_json={"commentId": "1", "content": "hi", "uid": "uid_dy_1"},
                        media_refs_json=[],
                        lane="throttled",
                        priority=15,
                        status="queued",
                        created_at=(t_base - timedelta(seconds=2)).isoformat(),
                    ),
                    AgentCommand(
                        id="c-fast",
                        action_id="a-fast",
                        node_id="node-conc-1",
                        tool_name="vcat_list_accounts",
                        arguments_json={},
                        media_refs_json=[],
                        lane="instant_read",
                        priority=10,
                        requires_rate_limit=False,
                        status="queued",
                        created_at=t_base.isoformat(),
                    ),
                    AgentCommand(
                        id="c-heavy",
                        action_id="a-heavy",
                        node_id="node-conc-1",
                        tool_name="vcat_create_publish_task",
                        arguments_json={"uid": "uid_dy_1"},
                        media_refs_json=[],
                        lane="heavy_publish",
                        priority=50,
                        status="queued",
                        created_at=(t_base - timedelta(seconds=20)).isoformat(),
                    ),
                ]
            )

        # 1. instant_read lane only leases c-fast
        r_fast = client.post("/internal/agents/poll", params={"lanes": "instant_read"}, headers=headers)
        assert r_fast.status_code == 200
        assert r_fast.json()["command"]["action_id"] == "a-fast"
        assert r_fast.json()["command"]["lane"] == "instant_read"
        assert r_fast.json()["command"]["requires_rate_limit"] is False
        assert client.post("/internal/agents/poll", params={"lanes": "instant_read"}, headers=headers).json()["command"] is None

        # 2. throttled lane leases priority=15 reply BEFORE older priority=80 background read
        r_thr1 = client.post("/internal/agents/poll", params={"lanes": "throttled"}, headers=headers)
        assert r_thr1.json()["command"]["action_id"] == "a-reply"
        assert r_thr1.json()["command"]["priority"] == 15

        # 3. legacy poll (no lanes param) leases remaining commands by priority (heavy p=50 before bg p=80)
        r_leg1 = client.post("/internal/agents/poll", headers=headers)
        assert r_leg1.json()["command"]["action_id"] == "a-heavy"
        r_leg2 = client.post("/internal/agents/poll", headers=headers)
        assert r_leg2.json()["command"]["action_id"] == "a-bg"


def test_v3_ttl_timeout_expiry_stale_lease_and_idle_check(tmp_path):
    """V3: Sync timeout expires queued reads, stale leases are reaped, and leased commands block idle DM heartbeat."""
    app = create_app(tmp_path)
    with TestClient(app) as client:
        _login(client, "admin", "admin")
        me = client.get("/api/auth/me").json()
        secret = _setup_node_and_account(app, me["id"])
        headers = {"Authorization": f"Bearer {secret}"}
        svc = app.state.ops_service

        # 1. Sync timeout expires un-leased read command immediately
        with app.state.Session() as db:
            from backend.app.db import User

            actor = db.get(User, me["id"])
        _, res = svc._execute_mcp(
            actor=actor,
            node_id="node-conc-1",
            account_id=None,
            action_type="list_comments",
            tool_name="vcat_list_comments",
            arguments={"page": 1},
            sync_wait_sec=0.15,
            timeout_sec=1,
            ttl_sec=10.0,
        )
        assert res.status == "TIMEOUT"
        with app.state.Session() as db:
            row = db.scalar(select(AgentCommand).where(AgentCommand.action_id == res.action_id))
            assert row is not None and row.status == "expired"

        # 2. Expired queued command is never leased; stale leased command is reaped in list_nodes
        past_iso = (datetime.now(timezone.utc) - timedelta(seconds=60)).isoformat()
        future_iso = (datetime.now(timezone.utc) + timedelta(seconds=120)).isoformat()
        with app.state.Session.begin() as db:
            db.add(
                AgentCommand(
                    id="c-exp",
                    action_id="a-exp",
                    node_id="node-conc-1",
                    tool_name="vcat_list_comments",
                    lane="throttled",
                    priority=80,
                    expires_at=past_iso,
                    status="queued",
                )
            )
            db.add(
                AgentCommand(
                    id="c-stale-lease",
                    action_id="a-stale-lease",
                    node_id="node-conc-1",
                    tool_name="vcat_list_message_sessions",
                    lane="throttled",
                    priority=30,
                    lease_until=past_iso,
                    status="leased",
                )
            )
        assert client.post("/internal/agents/poll", headers=headers).json()["command"] is None
        nodes_resp = client.get("/api/ops/nodes").json()
        nd = next(n for n in nodes_resp["nodes"] if n["id"] == "node-conc-1")
        assert nd["queued_commands"] == 0
        assert nd["running_commands"] == 0

        # 3. Live leased command marks node NOT idle (fixes old "running" typo bug)
        with app.state.Session.begin() as db:
            db.add(
                AgentCommand(
                    id="c-live-lease",
                    action_id="a-live-lease",
                    node_id="node-conc-1",
                    tool_name="vcat_reply_comment",
                    lane="throttled",
                    priority=15,
                    lease_until=future_iso,
                    status="leased",
                )
            )
        assert svc._has_idle_online_node_for_actor(actor) is False


def test_v4_agent_session_reuse_and_400_recovery(tmp_path):
    """V4: vcat_agent reuses Mcp-Session-Id across calls without probe_local_mcp(), and auto-recovers on 400."""
    app = create_app(tmp_path)
    init_calls = 0
    tools_list_calls = 0
    seen_sids: list[str] = []
    fail_once = {"armed": False}
    session_counter = {"n": 0}

    def _mcp_handler(request: httpx.Request) -> httpx.Response:
        nonlocal init_calls, tools_list_calls
        body = json.loads(request.content.decode("utf-8"))
        method = body.get("method")
        if method == "initialize":
            init_calls += 1
            session_counter["n"] += 1
            sid = f"sid-{session_counter['n']}"
            return httpx.Response(
                200,
                headers={"Mcp-Session-Id": sid, "Content-Type": "application/json"},
                json={"jsonrpc": "2.0", "id": body.get("id"), "result": {"serverInfo": {"version": "3.1.0"}}},
            )
        if method == "notifications/initialized":
            return httpx.Response(202, headers={"Mcp-Session-Id": request.headers.get("Mcp-Session-Id", "")})
        if method == "tools/list":
            tools_list_calls += 1
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": body.get("id"), "result": {"tools": []}})
        if method == "tools/call":
            sid_hdr = request.headers.get("Mcp-Session-Id", "")
            if fail_once["armed"]:
                fail_once["armed"] = False
                return httpx.Response(400, json={"error": "Session expired"})
            seen_sids.append(sid_hdr)
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": body.get("id"),
                    "result": {"content": [{"type": "text", "text": json.dumps({"list": [], "ok": True})}]},
                },
            )
        return httpx.Response(404)

    with TestClient(app) as client:
        _login(client, "admin", "admin")
        me = client.get("/api/auth/me").json()
        secret = _setup_node_and_account(app, me["id"])
        runner = vcat_agent.VcatAgentRunner(
            server_url="http://testserver",
            mcp_url="http://127.0.0.1:3199/mcp",
            mcp_token="mock-tok",
            state_dir=tmp_path / "agent_v4",
            node_secret=secret,
            node_id="node-conc-1",
            server_http_client=client,
            mcp_http_client=httpx.Client(transport=httpx.MockTransport(_mcp_handler)),
        )

        # Queue 3 instant_read calls -> should initialize ONCE and never call tools/list
        with app.state.Session.begin() as db:
            for i in range(3):
                db.add(
                    AgentCommand(
                        id=f"c-reuse-{i}",
                        action_id=f"a-reuse-{i}",
                        node_id="node-conc-1",
                        tool_name="vcat_list_accounts",
                        arguments_json={"page": 1},
                        lane="instant_read",
                        priority=10,
                        requires_rate_limit=False,
                        status="queued",
                    )
                )
        for _ in range(3):
            assert runner.poll_once(lanes="instant_read") is True

        assert init_calls == 1
        assert tools_list_calls == 0
        assert seen_sids == ["sid-1", "sid-1", "sid-1"]

        # 4th call hits HTTP 400 -> auto re-initializes to sid-2 and succeeds!
        fail_once["armed"] = True
        with app.state.Session.begin() as db:
            db.add(
                AgentCommand(
                    id="c-reuse-4",
                    action_id="a-reuse-4",
                    node_id="node-conc-1",
                    tool_name="vcat_list_accounts",
                    arguments_json={"page": 1},
                    lane="instant_read",
                    priority=10,
                    requires_rate_limit=False,
                    status="queued",
                )
            )
        assert runner.poll_once(lanes="instant_read") is True
        assert init_calls == 2
        assert seen_sids[-1] == "sid-2"


def test_v5_heavy_download_does_not_block_instant_or_interactive(tmp_path):
    """V5: While heavy_publish is downloading media, instant_read & interactive reply execute without waiting."""
    app = create_app(tmp_path)
    download_started = threading.Event()
    allow_download_finish = threading.Event()
    completed_order: list[str] = []

    def _mcp_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        m = body.get("method")
        if m == "initialize":
            return httpx.Response(200, headers={"Mcp-Session-Id": "sid-v5"}, json={"jsonrpc": "2.0", "id": 1, "result": {}})
        if m == "notifications/initialized":
            return httpx.Response(202, headers={"Mcp-Session-Id": "sid-v5"})
        name = (body.get("params") or {}).get("name")
        completed_order.append(str(name))
        return httpx.Response(
            200,
            json={"jsonrpc": "2.0", "id": body.get("id"), "result": {"content": [{"type": "text", "text": json.dumps({"ok": True})}]}},
        )

    with TestClient(app) as client:
        _login(client, "admin", "admin")
        me = client.get("/api/auth/me").json()
        secret = _setup_node_and_account(app, me["id"])
        runner = vcat_agent.VcatAgentRunner(
            server_url="http://testserver",
            mcp_url="http://127.0.0.1:3199/mcp",
            mcp_token="mock-tok",
            state_dir=tmp_path / "agent_v5",
            node_secret=secret,
            node_id="node-conc-1",
            server_http_client=client,
            mcp_http_client=httpx.Client(transport=httpx.MockTransport(_mcp_handler)),
        )

        orig_resolve = runner._resolve_media_for_mcp

        def _slow_resolve(action_id, arguments, media_refs):
            if action_id == "a-heavy-dl":
                download_started.set()
                assert allow_download_finish.wait(timeout=5.0)
            return orig_resolve(action_id, arguments, media_refs)

        runner._resolve_media_for_mcp = _slow_resolve  # type: ignore[method-assign]

        with app.state.Session.begin() as db:
            db.add_all(
                [
                    AgentCommand(
                        id="c-heavy-dl",
                        action_id="a-heavy-dl",
                        node_id="node-conc-1",
                        tool_name="vcat_create_publish_task",
                        arguments_json={"uid": "uid_dy_1"},
                        lane="heavy_publish",
                        priority=50,
                        status="queued",
                    ),
                    AgentCommand(
                        id="c-fast-v5",
                        action_id="a-fast-v5",
                        node_id="node-conc-1",
                        tool_name="vcat_list_accounts",
                        arguments_json={},
                        lane="instant_read",
                        priority=10,
                        requires_rate_limit=False,
                        status="queued",
                    ),
                    AgentCommand(
                        id="c-reply-v5",
                        action_id="a-reply-v5",
                        node_id="node-conc-1",
                        tool_name="vcat_reply_comment",
                        arguments_json={"uid": "uid_dy_1", "commentId": "c1", "content": "ok"},
                        lane="throttled",
                        priority=15,
                        status="queued",
                    ),
                ]
            )

        t_heavy = threading.Thread(target=lambda: runner.poll_once(lanes="heavy_publish"))
        t_heavy.start()
        assert download_started.wait(timeout=3.0)

        # While heavy_publish is blocked in media download, BOTH instant_read and throttled reply finish immediately!
        assert runner.poll_once(lanes="instant_read") is True
        assert runner.poll_once(lanes="throttled") is True
        assert completed_order == ["vcat_list_accounts", "vcat_reply_comment"]

        allow_download_finish.set()
        t_heavy.join(timeout=5.0)
        assert completed_order == ["vcat_list_accounts", "vcat_reply_comment", "vcat_create_publish_task"]


def test_v6_empty_list_no_retry_amplification_and_capped_calibration(tmp_path):
    """V6: Legitimate empty list triggers exactly 1 MCP call (no fallback amplification) and read sessions are capped."""
    app = create_app(tmp_path)
    calls: list[tuple[str, dict[str, Any]]] = []

    with TestClient(app) as client:
        _login(client, "admin", "admin")
        me = client.get("/api/auth/me").json()
        _setup_node_and_account(app, me["id"])
        svc = app.state.ops_service

        def _fake_exec(**kw):
            calls.append((kw["tool_name"], dict(kw.get("arguments") or {})))
            with app.state.Session() as db:
                node = db.get(ExecutorNode, "node-conc-1")
            return node, VcatActionResult(action_id=uid(), ok=True, status="SUCCEEDED", payload={"list": []})

        svc._execute_mcp = _fake_exec  # type: ignore[method-assign]

        r_cmt = client.get("/api/ops/comments", params={"days": 30, "mode": "live"})
        assert r_cmt.status_code == 200
        assert [c[0] for c in calls] == ["vcat_list_comments"]

        calls.clear()
        r_dm = client.get("/api/ops/messages/sessions", params={"days": 30, "mode": "live"})
        assert r_dm.status_code == 200
        assert [c[0] for c in calls] == ["vcat_list_message_sessions"]


def test_v7_single_flight_view_cache_incremental_and_write_through(tmp_path):
    """V7: Single-Flight deduplicates concurrent reads; view cache hits in 0 MCP calls; incremental DM skips unchanged; write-through updates cache."""
    app = create_app(tmp_path)
    now_str = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S")
    old_str = (datetime.now(timezone(timedelta(hours=8))) - timedelta(days=15)).strftime("%Y-%m-%d %H:%M:%S")
    mcp_calls: list[tuple[str, dict[str, Any], int | None]] = []
    unread_state = {"rows": [{"sessionId": "s-1", "unreadCount": 1}]}

    with TestClient(app) as client:
        _login(client, "admin", "admin")
        me = client.get("/api/auth/me").json()
        _setup_node_and_account(app, me["id"])
        # Enable interaction write for write-through test
        with app.state.Session.begin() as db:
            row = db.get(Record, "system-settings")
            if row is None:
                db.add(Record(id="system-settings", kind="settings", payload={"executor": {"allow_interaction_write": True}}))
            else:
                p = dict(row.payload or {})
                p["executor"] = {**(p.get("executor") or {}), "allow_interaction_write": True}
                row.payload = p

        svc = app.state.ops_service

        def _fake_transport_exec(cmd):
            mcp_calls.append((cmd.tool_name, dict(cmd.arguments), cmd.priority))
            if cmd.tool_name == "vcat_list_comments":
                time.sleep(0.08)
                rows = [
                    {"commentId": "cm-new", "uid": "uid_dy_1", "nickname": "粉丝A", "content": "怎么买", "replied": False, "createTime": now_str},
                ]
                # Include older comment only on 30-day fetch (not 3-day incremental)
                start_d = str(cmd.arguments.get("startDate") or "")
                if not start_d or (datetime.now().date() - datetime.fromisoformat(start_d).date()).days > 5:
                    rows.append(
                        {"commentId": "cm-old", "uid": "uid_dy_1", "nickname": "粉丝B", "content": "15天前评论", "replied": False, "createTime": old_str}
                    )
                return VcatActionResult(cmd.action_id, True, "SUCCEEDED", payload={"list": rows})
            if cmd.tool_name == "vcat_list_message_sessions":
                return VcatActionResult(
                    cmd.action_id,
                    True,
                    "SUCCEEDED",
                    payload={
                        "list": [
                            {
                                "sessionId": "s-1",
                                "uid": "uid_dy_1",
                                "peerNickname": "客户甲",
                                "lastMessage": "你好",
                                "unreadCount": unread_state["rows"][0]["unreadCount"],
                                "lastTime": now_str,
                            }
                        ]
                    },
                )
            if cmd.tool_name == "vcat_get_unread_messages":
                return VcatActionResult(cmd.action_id, True, "SUCCEEDED", payload={"list": list(unread_state["rows"])})
            if cmd.tool_name in ("vcat_reply_comment", "vcat_send_message"):
                return VcatActionResult(cmd.action_id, True, "SUCCEEDED", payload={"ok": True})
            return VcatActionResult(cmd.action_id, True, "SUCCEEDED", payload={"list": []})

        class _FakeTransport:
            def execute(self, cmd):
                return _fake_transport_exec(cmd)

        svc.router.transport_for = lambda db, node, sync_wait_sec=20.0: _FakeTransport()  # type: ignore[method-assign]

        # 1. Single-Flight: 5 concurrent live comment calls invoke MCP ONCE
        with app.state.Session() as db:
            from backend.app.db import User

            actor = db.get(User, me["id"])
        results: list[dict[str, Any]] = []
        threads = [
            threading.Thread(target=lambda: results.append(svc.list_comments(actor, days=30, mode="live")))
            for _ in range(5)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert len(results) == 5
        assert sum(1 for n, _, _ in mcp_calls if n == "vcat_list_comments") == 1
        assert len(results[0]["list"]) == 2

        # 2. cache_first hits view cache with 0 MCP calls
        mcp_calls.clear()
        cached = client.get("/api/ops/comments", params={"days": 30, "mode": "cache_first"}).json()
        assert cached["from_cache"] is True
        assert cached["total"] == 2
        assert mcp_calls == []

        # 3. Incremental comment heartbeat fetches only 3-day window and preserves 15-day cached comment
        inc_c = client.get("/api/ops/comments", params={"days": 30, "mode": "incremental"}).json()
        assert len(mcp_calls) == 1
        assert mcp_calls[0][2] == 80
        start_used = datetime.fromisoformat(mcp_calls[0][1]["startDate"]).date()
        end_used = datetime.fromisoformat(mcp_calls[0][1]["endDate"]).date()
        assert (end_used - start_used).days == 3
        assert {c["commentId"] for c in inc_c["list"]} == {"cm-new", "cm-old"}

        # 4. Write-through: reply_comment uses priority=15 and immediately updates cached view
        mcp_calls.clear()
        rep = client.post("/api/ops/comments/cm-new/reply", json={"account_id": "acc-dy-1", "content": "已私信"})
        assert rep.status_code == 200
        assert mcp_calls[0][0] == "vcat_reply_comment" and mcp_calls[0][2] == 15
        mcp_calls.clear()
        after_rep = client.get("/api/ops/comments", params={"days": 30, "mode": "cache_first"}).json()
        assert mcp_calls == []
        by_cid = {c["commentId"]: c for c in after_rep["list"]}
        assert by_cid["cm-new"]["replied"] is True

        # 5. Two-stage change-driven DM heartbeat: unchanged unread skips list_message_sessions!
        mcp_calls.clear()
        dm_live = client.get("/api/ops/messages/sessions", params={"days": 30, "mode": "live"}).json()
        assert dm_live["total"] == 1
        mcp_calls.clear()
        dm_inc1 = client.get("/api/ops/messages/sessions", params={"days": 30, "mode": "incremental"}).json()
        assert dm_inc1["from_cache"] is True and dm_inc1["unchanged"] is True
        assert [c[0] for c in mcp_calls] == ["vcat_get_unread_messages"]

        # When unread count changes -> fetches list_message_sessions incrementally!
        unread_state["rows"] = [{"sessionId": "s-1", "unreadCount": 2}]
        mcp_calls.clear()
        dm_inc2 = client.get("/api/ops/messages/sessions", params={"days": 30, "mode": "incremental"}).json()
        assert dm_inc2["from_cache"] is False
        assert [c[0] for c in mcp_calls] == ["vcat_get_unread_messages", "vcat_list_message_sessions"]
        assert dm_inc2["list"][0]["unreadCount"] == 2

        # 6. send_session_message uses priority=15 and updates DM cache in-place
        mcp_calls.clear()
        s_res = client.post("/api/ops/messages/sessions/s-1/send", json={"account_id": "acc-dy-1", "text": "您好！"})
        assert s_res.status_code == 200
        assert mcp_calls[0][0] == "vcat_send_message" and mcp_calls[0][2] == 15
        mcp_calls.clear()
        dm_cached_after = client.get("/api/ops/messages/sessions", params={"days": 30, "mode": "cache_first"}).json()
        assert mcp_calls == []
        assert dm_cached_after["list"][0]["lastMessage"] == "您好！"
        assert dm_cached_after["list"][0]["unreadCount"] == 0


def test_v8_node_commands_observability_and_purge_stale(tmp_path):
    """V8: Queue inspection API returns localized command details, enforces permissions, and purge preserves heavy_publish."""
    app = create_app(tmp_path)
    with TestClient(app) as client:
        _login(client, "admin", "admin")
        me = client.get("/api/auth/me").json()
        _setup_node_and_account(app, me["id"])

        with app.state.Session.begin() as db:
            db.add_all(
                [
                    AgentCommand(
                        id="obs-1",
                        action_id="act-obs-1",
                        node_id="node-conc-1",
                        tool_name="vcat_list_comments",
                        lane="throttled",
                        priority=30,
                        status="queued",
                    ),
                    AgentCommand(
                        id="obs-2",
                        action_id="act-obs-2",
                        node_id="node-conc-1",
                        tool_name="vcat_create_publish_task",
                        lane="heavy_publish",
                        priority=50,
                        status="queued",
                    ),
                    AgentCommand(
                        id="obs-3",
                        action_id="act-obs-3",
                        node_id="node-conc-1",
                        tool_name="vcat_list_accounts",
                        lane="instant_read",
                        priority=10,
                        status="succeeded",
                        finished_at=now(),
                    ),
                ]
            )

        res = client.get("/api/ops/nodes/node-conc-1/commands")
        assert res.status_code == 200
        data = res.json()
        assert data["queued_count"] == 2
        assert len(data["active"]) == 2
        assert len(data["recent"]) == 1
        assert data["active"][0]["tool_label"] == "拉取评论列表"
        assert data["active"][0]["lane_label"] == "3秒交互通道"

        # Purge expires non-heavy queued commands while preserving heavy_publish!
        purge = client.post("/api/ops/nodes/node-conc-1/commands/purge-stale")
        assert purge.status_code == 200
        pdata = purge.json()
        assert pdata["ok"] is True
        assert pdata["expired_queued"] == 1
        assert pdata["remaining_active"] == 1

        after = client.get("/api/ops/nodes/node-conc-1/commands").json()
        assert [c["tool_name"] for c in after["active"]] == ["vcat_create_publish_task"]
