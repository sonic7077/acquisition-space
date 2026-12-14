"""Tests for cross-device interaction fallback, empty-cache TTL, DM latest message sync, and fast thread cache."""
from __future__ import annotations

from datetime import datetime, timezone, timedelta
import time
from typing import Any

from fastapi.testclient import TestClient

from backend.app.db import ExecutorNode, PlatformAccount, Record, now, uid
from backend.app.main import create_app
from backend.app.operations.transport import VcatActionResult


def _login(client: TestClient, username: str, password: str) -> dict:
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return client.get("/api/auth/me").json()


def _seed_two_devices_and_account(app, owner_id: str) -> None:
    ts = now()
    with app.state.Session.begin() as db:
        db.add(ExecutorNode(
            id="node-device-a",
            owner_user_id=owner_id,
            name="设备A-主力机",
            transport_mode="agent_relay",
            node_scope="client_local",
            status="online",
            last_heartbeat_at=ts,
            is_default=True,
        ))
        db.add(ExecutorNode(
            id="node-device-b",
            owner_user_id=owner_id,
            name="设备B-备用机",
            transport_mode="agent_relay",
            node_scope="client_local",
            status="online",
            last_heartbeat_at=ts,
            is_default=False,
        ))
        db.add(PlatformAccount(
            id="acc-xhs-1",
            owner_user_id=owner_id,
            node_id="node-device-a",
            platform="XiaoHongShu",
            platform_name="小红书",
            vendor_uid="vuid-device-a-1",
            nickname="小刺猬先生",
            login_status="logged_in",
            active=True,
        ))


def test_cross_device_unfiltered_uid_fallback_and_home_node_fallback(tmp_path):
    app = create_app(tmp_path)
    now_str = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")

    with TestClient(app) as client:
        me = _login(client, "admin", "admin")
        _seed_two_devices_and_account(app, me["id"])
        svc = app.state.ops_service

        # Case 1: Device B has different local UID so uids=[vuid-device-a-1] returns [],
        # unfiltered fallback on Device B returns rows matched by account nickname!
        seen_calls: list[tuple[str, str, dict[str, Any]]] = []

        def _exec_device_b_nick(**kw):
            nid = kw.get("node_id") or "node-device-b"
            tool = kw["tool_name"]
            args = dict(kw.get("arguments") or {})
            seen_calls.append((nid, tool, args))
            with app.state.Session() as db:
                node = db.get(ExecutorNode, nid)
            if tool == "vcat_list_message_sessions":
                if args.get("uids") or args.get("uid"):
                    return node, VcatActionResult(action_id=uid(), ok=True, status="SUCCEEDED", payload={"list": []})
                return node, VcatActionResult(action_id=uid(), ok=True, status="SUCCEEDED", payload={
                    "list": [{
                        "sessionId": "sess-1",
                        "uid": "vuid-device-b-local",
                        "accountNickname": "小刺猬先生",
                        "platform": "XiaoHongShu",
                        "peerNickname": "dddllll",
                        "lastMessage": "最新咨询消息",
                        "lastTime": now_str,
                        "unreadCount": 1,
                    }]
                })
            return node, VcatActionResult(action_id=uid(), ok=True, status="SUCCEEDED", payload={"list": []})

        svc._execute_mcp = _exec_device_b_nick  # type: ignore[method-assign]
        res = client.get(
            "/api/ops/messages/sessions",
            params={"days": 30, "mode": "live"},
            headers={"X-Local-Node-Id": "node-device-b"},
        )
        assert res.status_code == 200
        body = res.json()
        assert body["total"] == 1
        assert body["list"][0]["peerNickname"] == "dddllll"
        assert body["list"][0]["lastMessage"] == "最新咨询消息"
        assert len(seen_calls) == 2  # filtered -> unfiltered fallback


def test_cross_device_home_node_and_persisted_cache_fallback(tmp_path):
    app = create_app(tmp_path)
    now_str = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")

    with TestClient(app) as client:
        me = _login(client, "admin", "admin")
        _seed_two_devices_and_account(app, me["id"])
        svc = app.state.ops_service

        # Device B has 0 synced comments; Device A (online home node) has 1 comment!
        def _exec_home_fallback(**kw):
            nid = kw.get("node_id") or "node-device-b"
            tool = kw["tool_name"]
            with app.state.Session() as db:
                node = db.get(ExecutorNode, nid)
            if tool == "vcat_list_comments" and nid == "node-device-a":
                return node, VcatActionResult(action_id=uid(), ok=True, status="SUCCEEDED", payload={
                    "list": [{
                        "commentId": "cmt-home-1",
                        "uid": "vuid-device-a-1",
                        "nickname": "咨询客户A",
                        "content": "请问少儿医疗险怎么买？",
                        "createTime": now_str,
                        "replied": False,
                    }]
                })
            return node, VcatActionResult(action_id=uid(), ok=True, status="SUCCEEDED", payload={"list": []})

        svc._execute_mcp = _exec_home_fallback  # type: ignore[method-assign]
        res = client.get(
            "/api/ops/comments",
            params={"days": 30, "mode": "live"},
            headers={"X-Local-Node-Id": "node-device-b"},
        )
        assert res.status_code == 200
        data = res.json()
        assert data["total"] == 1
        assert data["list"][0]["commentId"] == "cmt-home-1"


def test_dm_thread_updates_latest_message_and_fast_cache_and_empty_ttl(tmp_path):
    app = create_app(tmp_path)
    tz_bj = timezone(timedelta(hours=8))
    now_bj = datetime.now(tz_bj)
    old_str = (now_bj - timedelta(hours=2)).strftime("%Y-%m-%d %H:%M")
    new_str = now_bj.strftime("%Y-%m-%d %H:%M")

    with TestClient(app) as client:
        me = _login(client, "admin", "admin")
        _seed_two_devices_and_account(app, me["id"])
        svc = app.state.ops_service
        mcp_calls: list[tuple[str, dict[str, Any]]] = []

        def _exec_dm(**kw):
            nid = kw.get("node_id") or "node-device-a"
            tool = kw["tool_name"]
            args = dict(kw.get("arguments") or {})
            mcp_calls.append((tool, args))
            with app.state.Session() as db:
                node = db.get(ExecutorNode, nid)
            if tool == "vcat_list_message_sessions":
                return node, VcatActionResult(action_id=uid(), ok=True, status="SUCCEEDED", payload={
                    "list": [{
                        "sessionId": "sess-ddd",
                        "uid": "vuid-device-a-1",
                        "peerNickname": "dddllll",
                        "lastMessage": "你好",
                        "lastSelfSend": True,
                        "lastTime": old_str,
                        "unreadCount": 0,
                    }]
                })
            if tool == "vcat_get_session_messages":
                return node, VcatActionResult(action_id=uid(), ok=True, status="SUCCEEDED", payload={
                    "list": [
                        {"id": "m1", "text": "你好", "isSelf": True, "createTime": old_str},
                        {"id": "m2", "text": "请问产品价格是多少？", "isSelf": False, "createTime": new_str},
                    ]
                })
            if tool == "vcat_get_unread_messages":
                return node, VcatActionResult(action_id=uid(), ok=True, status="SUCCEEDED", payload={"list": []})
            return node, VcatActionResult(action_id=uid(), ok=True, status="SUCCEEDED", payload={"list": []})

        svc._execute_mcp = _exec_dm  # type: ignore[method-assign]

        # 1. Load initial session list -> shows stale "你好"
        s0 = client.get("/api/ops/messages/sessions", params={"days": 30, "mode": "live"}, headers={"X-Local-Node-Id": "node-device-a"}).json()
        assert s0["list"][0]["lastMessage"] == "你好"

        # 2. Open thread -> returns latestMessage and patches session list cache!
        mcp_calls.clear()
        t1 = client.get("/api/ops/messages/sessions/sess-ddd/messages", params={"account_id": "acc-xhs-1", "refresh": False}).json()
        assert t1["latestMessage"] == "请问产品价格是多少？"
        assert t1["lastSelfSend"] is False
        assert len(mcp_calls) == 1

        # 3. Second fast refresh=False hits in-memory thread cache (0 MCP calls!)
        mcp_calls.clear()
        t2 = client.get("/api/ops/messages/sessions/sess-ddd/messages", params={"account_id": "acc-xhs-1", "refresh": False}).json()
        assert t2["latestMessage"] == "请问产品价格是多少？"
        assert mcp_calls == []

        # 4. Session list cache now immediately shows the updated latest message and direction!
        s1 = client.get("/api/ops/messages/sessions", params={"days": 30, "mode": "cache_first"}, headers={"X-Local-Node-Id": "node-device-a"}).json()
        assert s1["list"][0]["lastMessage"] == "请问产品价格是多少？"
        assert s1["list"][0]["lastDirection"] == "in"

        # 5. Unread-zero incremental heartbeat skips when fresh, but forces refresh once cache_age > 45s!
        vk = svc._interaction_view_key({"node-device-a": ["vuid-device-a-1"]}, None, 30)
        entry = svc._get_interaction_view_cache(me["id"], "dm_sessions", vk)
        assert entry is not None
        entry["cached_ts"] = time.time() - 60.0
        svc._save_interaction_view_cache(me["id"], "dm_sessions", vk, entry)

        mcp_calls.clear()
        s_inc = client.get("/api/ops/messages/sessions", params={"days": 30, "mode": "incremental"}, headers={"X-Local-Node-Id": "node-device-a"}).json()
        assert s_inc["from_cache"] is False
        assert [c[0] for c in mcp_calls] == ["vcat_get_unread_messages", "vcat_list_message_sessions"]
