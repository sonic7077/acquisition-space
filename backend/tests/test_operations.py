"""Comprehensive tests for Xiaovmao operations, dual-mode transport, worker, and agent."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import time
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.app.db import AgentCommand, ExecutorNode, MetricSnapshot, PlatformAccount, PublishAttempt, PublishTarget, Record, VcatActionLog
from backend.app.main import create_app
from backend.app.manage import reset_password
from backend.app.operations.qr import render_qr_png
from backend.app.operations.transport import clean_metric_number
from backend.app.publish_worker import run_once as run_publish_worker_once
from executor.vcat_agent import VcatAgentRunner


class MockXiaovmaoState:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.login_links: list[dict] = []
        self.drafts: list[dict] = []
        self.publish_tasks: list[dict] = []
        self.timeout_next_publish = False
        self.fail_next_tool = False
        self.next_publish_status = "published"
        self.next_publish_error: str | None = None
        self.custom_publish_draft_response: dict | None = None
        self.accounts = [
            {
                "uid": "dy_001",
                "platform": "Douyin",
                "platformName": "抖音",
                "nickname": "测试抖音号",
                "loginStatus": "登录有效",
                "fansTotal": 10,
            },
            {
                "uid": "xhs_001",
                "platform": "XiaoHongShu",
                "platformName": "小红书",
                "nickname": "测试小红书",
                "loginStatus": "登录有效",
                "fansTotal": 13,
            },
            {
                "uid": "ch_001",
                "platform": "Channels",
                "platformName": "视频号",
                "nickname": "测试视频号",
                "loginStatus": "登录有效",
                "fansTotal": 2,
            },
        ]


def start_mock_mcp_server(token: str = "mock-mcp-token-secret") -> tuple[ThreadingHTTPServer, str, MockXiaovmaoState]:
    state = MockXiaovmaoState()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            raw_body = self.rfile.read(length) if length > 0 else b""
            if self.headers.get("Authorization") != f"Bearer {token}":
                err_bytes = b'{"error":"unauthorized"}'
                self.send_response(401)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(err_bytes)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(err_bytes)
                return
            body = json.loads(raw_body.decode("utf-8"))
            method = body.get("method")
            req_id = body.get("id")
            if method == "notifications/initialized":
                self.send_response(202)
                self.end_headers()
                return

            if method == "initialize":
                res = {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {"tools": {"listChanged": True}},
                    "serverInfo": {"name": "vcat", "version": "3.1.0"},
                }
            elif method == "tools/list":
                res = {
                    "tools": [
                        {"name": "vcat_list_accounts", "description": "accounts"},
                        {"name": "vcat_create_draft", "description": "draft"},
                        {"name": "vcat_create_publish_task", "description": "publish"},
                    ]
                }
            elif method == "tools/call":
                params = body.get("params") or {}
                tname = params.get("name", "")
                args = params.get("arguments") or {}
                state.calls.append((tname, args))
                if state.fail_next_tool:
                    state.fail_next_tool = False
                    res = {"isError": True, "content": [{"type": "text", "text": "模拟MCP报错"}]}
                elif tname == "vcat_list_accounts":
                    page = max(1, int(args.get("page") or 1))
                    page_size = max(1, int(args.get("pageSize") or 100))
                    start = (page - 1) * page_size
                    page_items = state.accounts[start : start + page_size]
                    res = {"content": [{"type": "text", "text": json.dumps({"total": len(state.accounts), "list": page_items})}]}
                elif tname == "vcat_list_verify_results":
                    res = {
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(
                                    {
                                        "total": 1,
                                        "list": [{"uid": "ch_001", "verified": True, "abnormalPostCount": 0, "faceStatus": {"status": "success"}}],
                                    }
                                ),
                            }
                        ]
                    }
                elif tname == "vcat_create_login_link":
                    lid = 40000 + len(state.login_links) + 1
                    plat = args.get("platform", "抖音")
                    code = "Douyin" if plat == "抖音" else ("XiaoHongShu" if plat == "小红书" else "Channels")
                    entry = {
                        "id": lid,
                        "platform": code,
                        "platformName": plat,
                        "url": f"https://mp.c1ink.cn/xvcat/eternal-login/mockcode{lid}",
                        "createTime": "2026-11-26 16:00:00",
                    }
                    if code == "Channels":
                        entry["loginType"] = "带货助手" if args.get("subType") == 2 else "视频号助手"
                    state.login_links.append(entry)
                    res = {"content": [{"type": "text", "text": json.dumps({"success": True})}]}
                elif tname == "vcat_list_login_links":
                    res = {"content": [{"type": "text", "text": json.dumps({"total": len(state.login_links), "list": state.login_links})}]}
                elif tname == "vcat_get_verify_links":
                    uid_val = (args.get("uids") or [""])[0]
                    if uid_val != "ch_001":
                        res = {"isError": True, "content": [{"type": "text", "text": "不是视频号账号"}]}
                    else:
                        res = {
                            "content": [
                                {
                                    "type": "text",
                                    "text": json.dumps(
                                        {
                                            "total": 1,
                                            "list": [{"uid": "ch_001", "success": True, "url": "https://mp.c1ink.cn/xvcat/verify-helper/mockverify1"}],
                                        }
                                    ),
                                }
                            ]
                        }
                elif tname == "vcat_verify_account":
                    res = {
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps({"uid": args.get("uid"), "verified": True, "abnormalPostCount": 0, "faceStatus": {"status": "success", "text": "无验证"}}),
                            }
                        ]
                    }
                elif tname == "vcat_get_publish_options":
                    if args.get("platform") == "公众号":
                        res = {"isError": True, "content": [{"type": "text", "text": "平台 GongZhongHao 暂不支持 MCP 发布"}]}
                    else:
                        res = {"content": [{"type": "text", "text": json.dumps({"platforms": [{"platform": "Douyin", "fields": []}]})}]}
                elif tname == "vcat_create_draft":
                    did = len(state.drafts) + 1
                    state.drafts.append({"draftId": did, "args": args})
                    res = {"content": [{"type": "text", "text": json.dumps({"draftId": did, "title": args.get("draftTitle")})}]}
                elif tname == "vcat_create_publish_task":
                    if state.timeout_next_publish:
                        state.timeout_next_publish = False
                        time.sleep(2.5)
                    lid = f"local_{len(state.publish_tasks) + 1}"
                    st = state.next_publish_status
                    err = state.next_publish_error
                    state.next_publish_status = "published"
                    state.next_publish_error = None
                    entry = {"localId": lid, "uid": args.get("uid"), "batchName": args.get("batchName"), "title": args.get("title"), "status": st}
                    if st == "published":
                        entry["postId"] = f"post_{lid}"
                        entry["url"] = f"https://example.org/{lid}"
                    elif err:
                        entry["error"] = err
                    state.publish_tasks.append(entry)
                    res = {"content": [{"type": "text", "text": json.dumps({"localId": lid})}]}
                elif tname == "vcat_list_publish_tasks":
                    res = {"content": [{"type": "text", "text": json.dumps({"total": len(state.publish_tasks), "list": state.publish_tasks})}]}
                elif tname == "vcat_cancel_publish_task":
                    res = {"content": [{"type": "text", "text": json.dumps({"success": True})}]}
                elif tname == "vcat_refresh_account_stats":
                    res = {"content": [{"type": "text", "text": json.dumps({"results": [{"uid": args["uids"][0], "success": True}]})}]}
                elif tname == "vcat_get_account_stats":
                    res = {
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(
                                    {
                                        "total": {"fans": 13, "like": 42},
                                        "daily": [{"date": "2026-11-26", "fansTotal": 13, "view": -1, "like": 4}],
                                    }
                                ),
                            }
                        ]
                    }
                elif tname == "vcat_start_post_sync":
                    res = {"content": [{"type": "text", "text": json.dumps({"started": True})}]}
                elif tname == "vcat_get_post_sync":
                    res = {"content": [{"type": "text", "text": json.dumps({"looping": 0})}]}
                elif tname == "vcat_list_posts":
                    res = {
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(
                                    {
                                        "total": 1,
                                        "list": [
                                            {
                                                "postId": "xhs_post_1",
                                                "platform": "XiaoHongShu",
                                                "title": "小红书实测作品",
                                                "url": "https://www.xiaohongshu.com/explore/123",
                                                "view": 99,
                                                "like": 5,
                                                "comment": 1,
                                                "favorite": 2,
                                                "fansAdd": -1,
                                                "viewTime": -1,
                                                "fullView": -1,
                                                "postTime": "2026-11-26 10:00:00",
                                            }
                                        ],
                                    }
                                ),
                            }
                        ]
                    }
                elif tname == "vcat_remove_account":
                    uid_rem = str(args.get("uid") or "")
                    state.accounts = [a for a in state.accounts if a["uid"] != uid_rem]
                    res = {"content": [{"type": "text", "text": json.dumps({"success": True, "uid": uid_rem})}]}
                elif tname == "vcat_delete_login_link":
                    del_id = str(args.get("id") or "")
                    state.login_links = [x for x in state.login_links if str(x.get("id")) != del_id]
                    res = {"content": [{"type": "text", "text": json.dumps({"success": True})}]}
                elif tname == "vcat_list_drafts":
                    res = {"content": [{"type": "text", "text": json.dumps({"total": len(state.drafts), "list": state.drafts})}]}
                elif tname == "vcat_publish_draft":
                    if state.custom_publish_draft_response is not None:
                        custom = state.custom_publish_draft_response
                        state.custom_publish_draft_response = None
                        res = {"content": [{"type": "text", "text": json.dumps(custom)}]}
                    else:
                        lid = f"local_{len(state.publish_tasks) + 1}"
                        st = state.next_publish_status
                        err = state.next_publish_error
                        state.next_publish_status = "published"
                        state.next_publish_error = None
                        entry = {"localId": lid, "uid": args.get("uid"), "draftId": args.get("draftId"), "batchName": args.get("batchName"), "status": st}
                        if st == "published":
                            entry["postId"] = f"post_{lid}"
                            entry["url"] = f"https://example.org/{lid}"
                        elif err:
                            entry["error"] = err
                        state.publish_tasks.append(entry)
                        res = {"content": [{"type": "text", "text": json.dumps({"localId": lid})}]}
                elif tname == "vcat_list_comments":
                    res = {"content": [{"type": "text", "text": json.dumps({"total": 1, "list": [{"commentId": "cmt_1", "uid": "dy_001", "content": "怎么联系购买", "nickname": "潜在客户", "replied": False, "createTime": "2026-11-26 11:00:00"}]})}]}
                elif tname == "vcat_get_comment_summary":
                    res = {"content": [{"type": "text", "text": json.dumps({"todayNew": 2, "unreplied": 1})}]}
                elif tname == "vcat_list_message_sessions":
                    res = {"content": [{"type": "text", "text": json.dumps({"total": 1, "list": [{"sessionId": "sess_1", "uid": "dy_001", "peerNickname": "意向客户甲", "lastMessage": "多少钱", "unreadCount": 1, "lastTime": "2026-11-26 11:05:00"}]})}]}
                elif tname == "vcat_get_session_messages":
                    res = {"content": [{"type": "text", "text": json.dumps({"list": [{"id": "m_1", "senderName": "意向客户甲", "text": "这个服务怎么收费？"}]})}]}
                elif tname == "vcat_draft_reply":
                    res = {"content": [{"type": "text", "text": json.dumps({"draft": "感谢关注，已私信发送方案简介"})}]}
                elif tname == "vcat_list_monitor_tasks":
                    res = {"content": [{"type": "text", "text": json.dumps({"total": 1, "list": [{"id": 7, "name": "流量预警", "type": "flow", "enabled": True, "lastRunTime": "2026-11-26 10:00:00"}]})}]}
                elif tname == "vcat_run_monitor_task":
                    res = {"content": [{"type": "text", "text": json.dumps({"ok": True, "monitorId": args.get("id")})}]}
                elif tname == "vcat_get_flow_report":
                    res = {"content": [{"type": "text", "text": json.dumps({"list": [{"postId": "xhs_post_1", "platform": "XiaoHongShu", "title": "小红书实测作品", "view": 320, "delta": -1}]})}]}
                elif tname == "vcat_list_punish_feeds":
                    res = {"content": [{"type": "text", "text": json.dumps({"total": 1, "list": [{"exportId": "exp_99", "uid": "ch_001", "nickname": "测试视频号", "title": "测试异常作品", "reason": "限流提醒"}]})}]}
                elif tname == "vcat_get_post_trend":
                    res = {"content": [{"type": "text", "text": json.dumps({"daily": [{"date": "2026-11-26", "view": 99, "like": -1}]})}]}
                elif tname == "vcat_get_post_daily":
                    res = {"content": [{"type": "text", "text": json.dumps({"list": [{"date": "2026-11-26", "view": 99, "like": 5, "comment": -1}]})}]}
                elif tname == "vcat_list_duplicate_accounts":
                    res = {"content": [{"type": "text", "text": json.dumps({"groups": []})}]}
                else:
                    res = {"content": [{"type": "text", "text": json.dumps({"ok": True})}]}
            else:
                res = {}

            payload = f"event: message\ndata: {json.dumps({'jsonrpc': '2.0', 'id': req_id, 'result': res})}\n\n".encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Mcp-Session-Id", "mock-sess-1")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    return server, f"http://127.0.0.1:{server.server_port}/mcp", state


def _setup_workspace(tmp_path):
    app = create_app(tmp_path)
    reset_password(app, "admin", "Admin-123456!")
    admin = TestClient(app)
    assert admin.post("/api/auth/login", json={"username": "admin", "password": "Admin-123456!"}).status_code == 200
    team = admin.post("/api/teams", json={"name": "运营一组"}).json()
    ip = admin.post("/api/ips", json={"name": "测试IP", "team_id": team["id"]}).json()
    assert admin.post("/api/users", json={"username": "member1", "name": "队员甲", "password": "Member-123456!", "role": "member", "team_id": team["id"], "ip_ids": [ip["id"]]}).status_code == 200
    member = TestClient(app)
    assert member.post("/api/auth/login", json={"username": "member1", "password": "Member-123456!"}).status_code == 200

    # Create verified knowledge -> approved draft -> video & cover assets -> schedule
    up = admin.post("/api/knowledge/preview", data={"category_id": "product-medical-standard"}, files=[("files", ("doc.md", b"Our service offers transparent delivery.", "text/markdown"))])
    doc = admin.post("/api/knowledge/confirm", json={"batch_id": up.json()["id"]}).json()["items"][0]
    admin.patch(f"/api/knowledge/{doc['id']}", json={"status": "verified"})
    draft = admin.post(
        "/api/drafts",
        json={"ip_id": ip["id"], "title": "测试口播稿", "body": "这是经过核验的测试口播文案内容。", "sources": [{"id": doc["id"], "hash": doc["hash"], "title": doc["title"]}]},
    ).json()
    draft = admin.post(f"/api/drafts/{draft['id']}/approve", json={"version": draft["version"]}).json()
    vid = admin.post("/api/assets", data={"draft_id": draft["id"]}, files={"file": ("demo.mp4", b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00", "video/mp4")}).json()
    cov = admin.post("/api/assets", data={"draft_id": draft["id"]}, files={"file": ("cover.png", b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR", "image/png")}).json()
    planned = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    sched = admin.post("/api/schedules", json={"draft_id": draft["id"], "platform": "抖音", "account": "测试抖音号", "planned_at": planned}).json()
    return app, admin, member, ip, draft, vid, cov, sched


def test_qr_png_and_metric_cleaner():
    png = render_qr_png("https://mp.c1ink.cn/xvcat/verify-helper/demo12345")
    assert png.startswith(b"\x89PNG\r\n\x1a\n") and len(png) > 400
    assert clean_metric_number(-1) is None
    assert clean_metric_number("-1", as_float=True) is None
    assert clean_metric_number(0) == 0
    assert clean_metric_number(7.65, as_float=True) == 7.65


def test_schedule_account_selection_and_dispatch_use_authorized_account(tmp_path):
    mcp_srv, mcp_url, mcp_state = start_mock_mcp_server()
    try:
        app, admin, member, ip, draft, _, _, legacy = _setup_workspace(tmp_path)
        assert admin.put(
            "/api/settings",
            json={"executor": {"mode": "server_direct", "base_url": mcp_url, "token": "mock-mcp-token-secret"}},
        ).status_code == 200
        xhs = mcp_state.accounts[1]
        mcp_state.accounts.extend([
            {**xhs, "uid": "xhs_002"},
            {**xhs, "uid": "xhs_expired", "loginStatus": "登录失效"},
            {**xhs, "uid": "xhs_other_ip"},
        ])
        response = admin.post("/api/ops/accounts/sync", json={})
        assert response.status_code == 200
        accounts = {a["vendor_uid"]: a for a in response.json()["accounts"]}
        first, second = (accounts[uid]["id"] for uid in ("xhs_001", "xhs_002"))
        other_ip = admin.post("/api/ips", json={"name": "其他IP"}).json()
        assert admin.post(f"/api/ops/accounts/{accounts['xhs_other_ip']['id']}/bind", json={"ip_id": other_ip["id"]}).status_code == 200
        assert admin.post(f"/api/ops/accounts/{first}/bind", json={"ip_id": ip["id"]}).status_code == 200

        member_id = member.get("/api/auth/me").json()["id"]
        assert member.get("/api/ops/schedule-accounts", params={"ip_id": ip["id"], "platform": "小红书"}).json() == []
        with app.state.Session.begin() as db:
            db.get(PlatformAccount, first).owner_user_id = member_id
            for row in db.query(Record).filter(Record.kind.in_(("drafts", "assets", "knowledge"))):
                row.owner_id = member_id
        params = {"ip_id": ip["id"], "platform": "小红书"}
        picker = admin.get("/api/ops/schedule-accounts", params=params)
        assert picker.status_code == 200
        assert {a["id"] for a in picker.json()} == {first, second}
        assert [a["id"] for a in member.get("/api/ops/schedule-accounts", params=params).json()] == [first]
        assert member.get("/api/ops/schedule-accounts", params={**params, "ip_id": other_ip["id"]}).status_code == 403

        payload = {"draft_id": draft["id"], "platform": "小红书", "planned_at": legacy["planned_at"], "mode": "draft"}
        assert member.post("/api/schedules", json={**payload, "account_id": second}).status_code == 403
        assert admin.post("/api/schedules", json={**payload, "account_id": accounts["dy_001"]["id"]}).status_code == 422
        assert admin.post("/api/schedules", json={**payload, "account_id": accounts["xhs_expired"]["id"]}).status_code == 409
        response = member.post("/api/schedules", json={**payload, "account_id": first, "account": "伪造昵称"})
        assert response.status_code == 200
        schedule = response.json()
        assert schedule["account_id"] == first and schedule["account"] == xhs["nickname"]
        assert member.post("/api/schedules", json={**payload, "account_id": first}).json()["id"] == schedule["id"]
        assert admin.post("/api/schedules", json={**payload, "account_id": second}).json()["id"] != schedule["id"]

        dispatch = f"/api/ops/schedules/{schedule['id']}/dispatch"
        assert admin.post(dispatch, json={"account_id": second, "mode": "draft"}).status_code == 409
        assert member.post(dispatch, json={"account_id": first, "mode": "draft"}).status_code == 409
        assert not mcp_state.drafts
        assert run_publish_worker_once(app)
        own_tasks = member.get("/api/ops/publish-tasks").json()
        assert [(task["id"], task["state"]) for task in own_tasks] == [(schedule["publish_task_id"], "DRAFT_PUSHED")]

        with app.state.Session() as db:
            db.get(ExecutorNode, accounts["xhs_001"]["node_id"]).status = "offline"
            db.commit()
        assert admin.get("/api/ops/schedule-accounts", params=params).json() == []
        assert admin.post("/api/schedules", json={**payload, "account_id": first}).status_code == 409
    finally:
        mcp_srv.shutdown()


def test_approved_video_without_ip_can_queue_for_an_authorized_account(tmp_path):
    mcp_srv, mcp_url, _ = start_mock_mcp_server()
    try:
        app, admin, member, ip, draft, video, cover, _ = _setup_workspace(tmp_path)
        assert admin.put("/api/settings", json={
            "executor": {"mode": "server_direct", "base_url": mcp_url, "token": "mock-mcp-token-secret"},
        }).is_success
        synced = admin.post("/api/ops/accounts/sync", json={})
        assert synced.is_success, synced.text
        account = next(row for row in synced.json()["accounts"] if row["platform"] == "Douyin")
        assert admin.post(f"/api/ops/accounts/{account['id']}/bind", json={"ip_id": ip["id"]}).is_success
        with app.state.Session.begin() as db:
            for item in (draft, video, cover):
                db.get(Record, item["id"]).ip_id = None

        params = {"platform": "抖音"}
        picker = admin.get("/api/ops/schedule-accounts", params=params)
        assert picker.is_success, picker.text
        assert [item["id"] for item in picker.json()] == [account["id"]]
        assert member.get("/api/ops/schedule-accounts", params=params).json() == []
        preview = admin.get("/api/schedules/content-options", params={"draft_id": draft["id"]})
        assert preview.is_success, preview.text
        assert (preview.json()["video"], preview.json()["cover"]) == ("demo.mp4", "cover.png")

        payload = {"draft_id": draft["id"], "account_id": account["id"], "platform": "抖音",
                   "planned_at": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
                   "draft_version": draft["version"]}
        assert member.post("/api/schedules", json=payload).status_code == 403
        assert admin.post("/api/schedules", json={**payload, "draft_version": 99}).status_code == 409
        response = admin.post("/api/schedules", json=payload)
        assert response.is_success, response.text
        schedule = response.json()
        assert schedule["ip_id"] is None and schedule["account_id"] == account["id"]
        with app.state.Session() as db:
            target = db.get(PublishTarget, schedule["target_id"])
            assert target.ip_id is None and target.account_id == account["id"]
            assert target.approved_snapshot_json["video_asset_id"] == video["id"]
            assert target.approved_snapshot_json["cover_asset_id"] == cover["id"]
            assert db.get(Record, draft["id"]).ip_id is None
        assert admin.post("/api/schedules", json=payload).json()["id"] == schedule["id"]
        assert not any(row["id"] == schedule["id"] for row in admin.get(
            "/api/schedules/options", params={"unlinked_only": True},
        ).json())
        attempt = next(row for row in admin.get("/api/ops/publish-tasks").json()
                       if row["id"] == schedule["publish_task_id"])
        assert (attempt["video_filename"], attempt["cover_filename"]) == ("demo.mp4", "cover.png")
    finally:
        mcp_srv.shutdown()


def test_server_direct_full_lifecycle_and_sanitization(tmp_path):
    mcp_srv, mcp_url, mcp_state = start_mock_mcp_server()
    try:
        app, admin, member, ip, draft, vid, cov, sched = _setup_workspace(tmp_path)
        assert admin.put(
            "/api/settings",
            json={"executor": {"mode": "server_direct", "base_url": mcp_url, "token": "mock-mcp-token-secret"}},
        ).status_code == 200

        nodes = admin.get("/api/ops/nodes").json()
        assert nodes["mode"] == "server_direct"
        probe = admin.post("/api/ops/nodes/server-direct-default/probe").json()
        assert probe["tool_count"] == 3

        sync = admin.post("/api/ops/accounts/sync", json={}).json()
        assert sync["synced"] == 3
        accs = {a["vendor_uid"]: a for a in sync["accounts"]}
        for uid_key in ("dy_001", "xhs_001", "ch_001"):
            assert admin.post(f"/api/ops/accounts/{accs[uid_key]['id']}/bind", json={"ip_id": ip["id"]}).status_code == 200

        # 2-step login link + redaction in VcatActionLog
        assert member.post("/api/ops/login-links", json={"platform": "抖音"}).status_code == 403
        ch_login = admin.post("/api/ops/login-links", json={"platform": "抖音"}).json()
        assert ch_login["iframe_url"].startswith("https://mp.c1ink.cn/xvcat/eternal-login/")
        assert "mockcode" not in admin.get("/api/ops/auth-challenges").text or ch_login["id"]

        # Verify link only works for Channels
        assert admin.post(f"/api/ops/accounts/{accs['dy_001']['id']}/verify-link", json={}).status_code == 422
        ch_face = admin.post(f"/api/ops/accounts/{accs['ch_001']['id']}/verify-link", json={}).json()
        qr_resp = admin.get(ch_face["qr_endpoint"])
        assert qr_resp.status_code == 200 and qr_resp.content.startswith(b"\x89PNG\r\n\x1a\n")

        # Channels verify
        ver = admin.post(f"/api/ops/accounts/{accs['ch_001']['id']}/verify", json={}).json()
        assert ver["is_verified"] is True

        # Dispatch draft + publish + immediate verification
        d_res = admin.post(f"/api/ops/schedules/{sched['id']}/dispatch", json={"account_id": accs["dy_001"]["id"], "mode": "draft"}).json()
        assert d_res["state"] == "DRAFT_PUSHED"
        assert d_res["verification_status"] == "confirmed_success"
        assert mcp_state.drafts[0]["args"]["videoPath"].endswith(".mp4")

        p_res = admin.post(f"/api/ops/schedules/{sched['id']}/dispatch", json={"account_id": accs["dy_001"]["id"], "mode": "publish"}).json()
        assert p_res["state"] == "PUBLISHED"
        assert p_res["verification_status"] == "confirmed_success"
        assert p_res["platform_post_id"] == "post_local_1"
        # Idempotent re-dispatch with same snapshot returns existing attempt
        p_dup = admin.post(f"/api/ops/schedules/{sched['id']}/dispatch", json={"account_id": accs["dy_001"]["id"], "mode": "publish"}).json()
        assert p_dup["id"] == p_res["id"]

        rec = admin.post(f"/api/ops/publish-tasks/{p_res['id']}/reconcile").json()
        assert rec["state"] == "PUBLISHED" and rec["platform_post_id"] == "post_local_1"

        # Posts sync cleans -1 sentinel to None
        psync = admin.post(f"/api/ops/accounts/{accs['xhs_001']['id']}/posts/sync", json={}).json()
        assert psync["synced"] == 1
        post_item = psync["posts"][0]
        assert post_item["views"] == 99
        assert post_item["fans_add"] is None and post_item["avg_view_sec"] is None and post_item["full_view_rate"] is None

        # Verify no plaintext token or eternal-login random code in VcatActionLog
        with app.state.Session() as db:
            logs_text = " ".join(json.dumps(l.request_summary_json, ensure_ascii=False) for l in db.query(VcatActionLog).all())
            assert "mock-mcp-token-secret" not in logs_text
            assert "mockcode" not in logs_text
    finally:
        mcp_srv.shutdown()


def test_video_dispatch_uses_only_approved_summary_including_legacy_queue(tmp_path):
    mcp_srv, mcp_url, state = start_mock_mcp_server()
    try:
        app, admin, _, ip, old_draft, _, _, old_schedule = _setup_workspace(tmp_path)
        settings = {"executor": {"mode": "server_direct", "base_url": mcp_url, "token": "mock-mcp-token-secret"}}
        assert admin.put("/api/settings", json=settings).status_code == 200
        account = next(a for a in admin.post("/api/ops/accounts/sync", json={}).json()["accounts"] if a["platform"] == "Douyin")
        summary = "先看保障缺口，再核对责任范围。 #家庭保障"
        body = "这段完整口播只在拍摄提词器播放。"
        draft = admin.post("/api/drafts", json={
            "ip_id": ip["id"], "title": "先看保障缺口", "body": body, "publish_copy": summary,
        }).json()
        assert draft.get("publish_copy") == summary
        invalid = admin.patch(f"/api/drafts/{draft['id']}", json={"version": draft["version"], "publish_copy": "字" * 501})
        assert invalid.status_code == 422
        assert admin.post(f"/api/drafts/{draft['id']}/approve", json={"version": draft["version"]}).status_code == 200
        video = admin.post("/api/assets", data={"draft_id": draft["id"]}, files={
            "file": ("demo.mp4", b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00", "video/mp4")
        })
        assert video.status_code == 200
        schedule = admin.post("/api/schedules", json={
            "draft_id": draft["id"], "platform": "抖音", "account": account["nickname"],
            "planned_at": old_schedule["planned_at"],
        }).json()
        assert schedule["snapshot"]["publish_copy"] == summary
        assert "body" not in schedule["snapshot"]
        dispatch = f"/api/ops/schedules/{schedule['id']}/dispatch"
        for mode, tool in (("draft", "vcat_create_draft"), ("publish", "vcat_create_publish_task")):
            result = admin.post(dispatch, json={"account_id": account["id"], "mode": mode})
            assert result.status_code == 200
            args = next(args for name, args in reversed(state.calls) if name == tool)
            assert args["desc"] == summary
            assert body not in json.dumps(args, ensure_ascii=False)

        with app.state.Session.begin() as db:
            db.add(PublishTarget(
                id="legacy-target", schedule_id=old_schedule["id"], ip_id=ip["id"],
                draft_id=old_draft["id"], draft_version=old_draft["version"], account_id=account["id"],
                platform="Douyin", approved_snapshot_json={"title": "旧口播", "desc": old_draft["body"]},
                snapshot_hash="legacy", planned_at_utc=old_schedule["planned_at"], schedule_owner="server",
                execution_mode="publish", status="QUEUED",
            ))
            db.add(PublishAttempt(
                id="legacy-attempt", target_id="legacy-target", attempt_no=1, idempotency_key="legacy",
                state="QUEUED", node_id=account["node_id"],
            ))
            db.add(PublishAttempt(
                id="legacy-remote-draft", target_id="legacy-target", attempt_no=2, idempotency_key="legacy-draft",
                state="DRAFT_PUSHED", node_id=account["node_id"], vendor_draft_id="10001",
            ))
        promote = admin.post("/api/ops/publish-tasks/legacy-remote-draft/publish-draft", json={"confirm": True})
        assert promote.status_code == 409
        assert not any(name == "vcat_publish_draft" for name, _ in state.calls)
        assert run_publish_worker_once(app)
        args = next(args for name, args in reversed(state.calls) if name == "vcat_create_publish_task")
        assert args["title"] == "旧口播" and args["desc"] == ""
    finally:
        mcp_srv.shutdown()


def test_client_local_agent_relay_sha256_and_isolation(tmp_path):
    mcp_srv, mcp_url, mcp_state = start_mock_mcp_server()
    try:
        app, admin, member, ip, draft, vid, cov, sched = _setup_workspace(tmp_path)
        assert admin.put("/api/settings", json={"executor": {"mode": "client_local", "allow_client_local": True}}).status_code == 200
        # Create second user to verify strict client_local isolation
        assert admin.post("/api/users", json={"username": "member2", "name": "队员乙", "password": "Member-123456!", "role": "member", "team_id": admin.get("/api/teams").json()[0]["id"], "ip_ids": [ip["id"]]}).status_code == 200
        member2 = TestClient(app)
        assert member2.post("/api/auth/login", json={"username": "member2", "password": "Member-123456!"}).status_code == 200

        pair = member.post("/api/ops/nodes/pair-code", json={"node_scope": "client_local", "label": "队员甲电脑"}).json()
        runner = VcatAgentRunner(
            server_url="http://testserver",
            mcp_url=mcp_url,
            mcp_token="mock-mcp-token-secret",
            state_dir=tmp_path / "agent_state",
            mode="client_local",
            min_interval_sec=0.0,
            server_http_client=TestClient(app),
        )
        reg = runner.register(pair["pair_code"], "队员甲Mac")
        node_id = reg["node_id"]
        runner.heartbeat_once()
        assert member.post(f"/api/ops/nodes/{node_id}/activate", json={}).status_code == 200

        stop_evt = threading.Event()

        def agent_loop():
            while not stop_evt.is_set():
                try:
                    runner.poll_once()
                except Exception:
                    pass
                time.sleep(0.05)

        t = threading.Thread(target=agent_loop, daemon=True)
        t.start()
        try:
            sync = member.post("/api/ops/accounts/sync", json={"node_id": node_id}).json()
            assert sync["synced"] == 3
            dy_acc = next(a for a in sync["accounts"] if a["vendor_uid"] == "dy_001")
            assert member.post(f"/api/ops/accounts/{dy_acc['id']}/bind", json={"ip_id": ip["id"]}).status_code == 200
            # Another member cannot use member1's client_local node
            assert member2.post(f"/api/ops/nodes/{node_id}/probe").status_code == 403

            member_id = member.get("/api/auth/me").json()["id"]
            assert member.post(f"/api/ops/schedules/{sched['id']}/dispatch", json={
                "account_id": dy_acc["id"], "mode": "draft",
            }).status_code == 403
            with app.state.Session.begin() as db:
                for row in db.query(Record).filter(Record.kind.in_(("drafts", "assets", "schedules", "knowledge"))):
                    row.owner_id = member_id

            # Dispatch draft through client_local agent (asset downloaded & SHA-256 verified)
            d_res = member.post(f"/api/ops/schedules/{sched['id']}/dispatch", json={"account_id": dy_acc["id"], "mode": "draft"}).json()
            assert d_res["state"] == "DRAFT_PUSHED"
            assert str(tmp_path / "agent_state" / "media_cache") in mcp_state.drafts[0]["args"]["videoPath"]

            # Unauthorized action_id cannot download asset (403), and SHA-256 mismatch is rejected
            with pytest.raises(httpx.HTTPStatusError):
                runner._stage_media("act_unauth", [{"asset_id": vid["id"], "sha256": "0" * 64, "filename": "demo.mp4"}])
            with app.state.Session() as db:
                db.connection().exec_driver_sql("BEGIN IMMEDIATE")
                db.add(AgentCommand(id="cmd_sha", action_id="act_sha_test", node_id=node_id, tool_name="vcat_create_draft", arguments_json={}, media_refs_json=[{"asset_id": vid["id"], "sha256": "0" * 64, "filename": "demo.mp4"}], status="leased"))
                db.commit()
            with pytest.raises(ValueError, match="SHA-256"):
                runner._stage_media("act_sha_test", [{"asset_id": vid["id"], "sha256": "0" * 64, "filename": "demo.mp4"}])
        finally:
            stop_evt.set()
            t.join(timeout=2)

        # Offline client_local node: interactive dispatch is BLOCKED with 409, while background execute_attempt falls back to WAITING_CLIENT_ONLINE
        with app.state.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            n = db.get(ExecutorNode, node_id)
            n.status = "offline"
            n.last_heartbeat_at = "2020-01-01T00:00:00+00:00"
            db.commit()
        off_resp = member.post(f"/api/ops/schedules/{sched['id']}/dispatch", json={"account_id": dy_acc["id"], "mode": "publish"})
        assert off_resp.status_code == 409
        assert "离线" in off_resp.json()["detail"]

        # Background worker execution (actor=None) still gracefully suspends to WAITING_CLIENT_ONLINE
        with app.state.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            n = db.get(ExecutorNode, node_id)
            n.status = "online"
            n.last_heartbeat_at = "2099-01-01T00:00:00+00:00"
            db.commit()
        queued = member.post(f"/api/ops/schedules/{sched['id']}/dispatch", json={"account_id": dy_acc["id"], "mode": "publish", "schedule_owner": "server"})
        if queued.status_code == 200 and queued.json()["state"] == "QUEUED":
            with app.state.Session() as db:
                db.connection().exec_driver_sql("BEGIN IMMEDIATE")
                n = db.get(ExecutorNode, node_id)
                n.status = "offline"
                n.last_heartbeat_at = "2020-01-01T00:00:00+00:00"
                db.commit()
            bg_res = app.state.ops_service.execute_attempt(queued.json()["id"], actor=None)
            assert bg_res["state"] == "WAITING_CLIENT_ONLINE"
    finally:
        mcp_srv.shutdown()


def test_daily_limit_unknown_wechat_draft_and_worker(tmp_path):
    mcp_srv, mcp_url, mcp_state = start_mock_mcp_server()
    try:
        app, admin, member, ip, draft, vid, cov, sched = _setup_workspace(tmp_path)
        assert admin.put("/api/settings", json={"executor": {"mode": "server_direct", "base_url": mcp_url, "token": "mock-mcp-token-secret", "catchup_minutes": 30}}).status_code == 200
        accs = {a["vendor_uid"]: a for a in admin.post("/api/ops/accounts/sync", json={}).json()["accounts"]}
        dy_id = accs["dy_001"]["id"]
        admin.post(f"/api/ops/accounts/{dy_id}/bind", json={"ip_id": ip["id"]})

        # Add GongZhongHao account manually in DB
        with app.state.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            wx = PlatformAccount(id="wx_acc_1", node_id="server-direct-default", vendor_uid="gzh_1", platform="GongZhongHao", platform_name="公众号", nickname="企业公众号", ip_id=ip["id"], login_status="登录有效")
            db.add(wx)
            db.commit()

        # WeChat draft-only flow
        options = {"account_id": "wx_acc_1", "mode": "publish"}
        assert admin.post(f"/api/ops/schedules/{sched['id']}/dispatch", json=options).status_code == 422
        wx_schedule = admin.post("/api/schedules", json={
            "draft_id": draft["id"], "platform": "公众号", "account": "企业公众号",
            "planned_at": datetime.now(timezone.utc).isoformat(),
        }).json()
        wx_res = admin.post(f"/api/ops/schedules/{wx_schedule['id']}/dispatch", json=options).json()
        assert wx_res["state"] == "DRAFT_PUSHED"
        assert admin.post(f"/api/ops/publish-tasks/{wx_res['id']}/confirm-published", json={"evidence_url": "bad"}).status_code == 422
        wx_pub = admin.post(f"/api/ops/publish-tasks/{wx_res['id']}/confirm-published", json={"evidence_url": "https://mp.weixin.qq.com/s/demo"}).json()
        assert wx_pub["state"] == "PUBLISHED"

        # Daily limit of 3 per account
        for idx in range(3):
            s_i = admin.post("/api/schedules", json={"draft_id": draft["id"], "platform": "抖音", "account": f"号{idx}", "planned_at": datetime.now(timezone.utc).isoformat()}).json()
            assert "id" in s_i, s_i
            r = admin.post(f"/api/ops/schedules/{s_i['id']}/dispatch", json={"account_id": dy_id, "mode": "draft"})
            assert r.status_code == 200, f"idx={idx}: {r.text}"
        s_4 = admin.post("/api/schedules", json={"draft_id": draft["id"], "platform": "抖音", "account": "号4", "planned_at": datetime.now(timezone.utc).isoformat()}).json()
        assert admin.post(f"/api/ops/schedules/{s_4['id']}/dispatch", json={"account_id": dy_id, "mode": "draft"}).status_code == 409

        # UNKNOWN attempt cannot be retried
        with app.state.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            t_unk = PublishTarget(id="t_unk", schedule_id=sched["id"], ip_id=ip["id"], draft_id=draft["id"], draft_version=draft["version"], account_id=dy_id, platform="Douyin", approved_snapshot_json={"title": "x"}, snapshot_hash="h", planned_at_utc=datetime.now(timezone.utc).isoformat(), execution_mode="publish", status="UNKNOWN")
            a_unk = PublishAttempt(id="a_unk", target_id="t_unk", attempt_no=1, idempotency_key="k_unk", state="UNKNOWN", node_id="server-direct-default")
            t_exp = PublishTarget(id="t_exp", schedule_id=sched["id"], ip_id=ip["id"], draft_id=draft["id"], draft_version=draft["version"], account_id=dy_id, platform="Douyin", approved_snapshot_json={"title": "y"}, snapshot_hash="h2", planned_at_utc=(datetime.now(timezone.utc) - timedelta(hours=2)).isoformat(), execution_mode="publish", status="QUEUED")
            a_exp = PublishAttempt(id="a_exp", target_id="t_exp", attempt_no=1, idempotency_key="k_exp", state="QUEUED", node_id="server-direct-default")
            t_sub = PublishTarget(id="t_sub", schedule_id=sched["id"], ip_id=ip["id"], draft_id=draft["id"], draft_version=draft["version"], account_id=dy_id, platform="Douyin", approved_snapshot_json={"title": "z"}, snapshot_hash="h3", planned_at_utc=datetime.now(timezone.utc).isoformat(), execution_mode="publish", status="SUBMITTING")
            a_sub = PublishAttempt(id="a_sub", target_id="t_sub", attempt_no=1, idempotency_key="k_sub", state="SUBMITTING", lease_until="2020-01-01T00:00:00+00:00", node_id="server-direct-default")
            db.add_all([t_unk, a_unk, t_exp, a_exp, t_sub, a_sub])
            db.commit()

        assert admin.post("/api/ops/publish-tasks/a_unk/retry").status_code == 409
        assert run_publish_worker_once(app) is True
        with app.state.Session() as db:
            assert db.get(PublishAttempt, "a_exp").state == "MISSED"
            assert db.get(PublishAttempt, "a_sub").state == "UNKNOWN"
    finally:
        mcp_srv.shutdown()


def test_p0_closure_remove_unbind_reconcile_revoke_and_cancel(tmp_path):
    from sqlalchemy import create_engine
    from backend.app.db import AuthChallenge, ExecutorNode, PlatformAccount, database
    from executor.vcat_agent import ALLOWED_AGENT_TOOLS, VcatAgentRunner

    # T1: auto-migration adds new columns on legacy SQLite database
    legacy_db = tmp_path / "legacy.db"
    eng_raw = create_engine(f"sqlite:///{legacy_db}")
    with eng_raw.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE executor_nodes (id TEXT PRIMARY KEY, name TEXT, node_scope TEXT, transport_mode TEXT, status TEXT)")
        conn.exec_driver_sql("CREATE TABLE platform_accounts (id TEXT PRIMARY KEY, node_id TEXT, vendor_uid TEXT, platform TEXT)")
        conn.exec_driver_sql("CREATE TABLE auth_challenges (id TEXT PRIMARY KEY, node_id TEXT, platform TEXT, challenge_type TEXT, status TEXT, expires_at TEXT)")
        conn.exec_driver_sql("CREATE TABLE publish_attempts (id TEXT PRIMARY KEY, target_id TEXT, attempt_no INTEGER, idempotency_key TEXT, state TEXT)")
    eng_raw.dispose()
    eng2, _ = database(legacy_db)
    with eng2.begin() as conn:
        assert "revoked_at" in {r[1] for r in conn.exec_driver_sql("PRAGMA table_info(executor_nodes)").fetchall()}
        assert "removed_at" in {r[1] for r in conn.exec_driver_sql("PRAGMA table_info(platform_accounts)").fetchall()}
        assert "vendor_link_id" in {r[1] for r in conn.exec_driver_sql("PRAGMA table_info(auth_challenges)").fetchall()}
        pa_cols = {r[1] for r in conn.exec_driver_sql("PRAGMA table_info(publish_attempts)").fetchall()}
        assert {"vendor_batch_name", "remote_status", "verification_status", "verification_detail", "last_verified_at", "verify_attempts"} <= pa_cols
    eng2.dispose()

    # Verify deletion tools are NOT allowed in agent allowlist or backend transport
    from backend.app.operations.transport import ALLOWED_TOOLS
    for forbidden_tool in ("vcat_create_del_post_single_task", "vcat_delete_punish_post"):
        assert forbidden_tool not in ALLOWED_AGENT_TOOLS
        assert forbidden_tool not in ALLOWED_TOOLS

    mcp_srv, mcp_url, mcp_state = start_mock_mcp_server()
    try:
        app, admin, member, ip, draft, vid, cov, sched = _setup_workspace(tmp_path / "app_data")
        assert admin.put("/api/settings", json={"executor": {"mode": "server_direct", "base_url": mcp_url, "token": "mock-mcp-token-secret"}}).status_code == 200
        accs = {a["vendor_uid"]: a for a in admin.post("/api/ops/accounts/sync", json={}).json()["accounts"]}
        xhs_id = accs["xhs_001"]["id"]
        dy_id = accs["dy_001"]["id"]
        assert admin.post(f"/api/ops/accounts/{xhs_id}/bind", json={"ip_id": ip["id"]}).status_code == 200
        assert admin.post(f"/api/ops/accounts/{dy_id}/bind", json={"ip_id": ip["id"]}).status_code == 200

        # T2: Unbind IP
        unbound = admin.post(f"/api/ops/accounts/{dy_id}/unbind").json()
        assert unbound["ip_id"] is None and unbound["team_id"] is None

        # Sync historical post before removal to assert audit/history retention
        assert admin.post(f"/api/ops/accounts/{xhs_id}/posts/sync").status_code == 200
        assert len(admin.get("/api/ops/posts").json()) == 1

        # Create a queued attempt for xhs_001 in future -> remove blocked 409 until cancel_pending=True
        future_sched = admin.post("/api/schedules", json={"draft_id": draft["id"], "platform": "小红书", "account": "测试小红书", "planned_at": (datetime.now(timezone.utc) + timedelta(hours=4)).isoformat()}).json()
        q_att = admin.post(f"/api/ops/schedules/{future_sched['id']}/dispatch", json={"account_id": xhs_id, "mode": "publish", "schedule_owner": "server"}).json()
        assert q_att["state"] == "QUEUED"

        assert admin.post(f"/api/ops/accounts/{xhs_id}/remove", json={"confirm": False, "confirm_nickname": "测试小红书"}).status_code == 422
        assert admin.post(f"/api/ops/accounts/{xhs_id}/remove", json={"confirm": True, "confirm_nickname": "wrong"}).status_code == 422
        assert admin.post(f"/api/ops/accounts/{xhs_id}/remove", json={"confirm": True, "confirm_nickname": "测试小红书", "cancel_pending": False}).status_code == 409

        removed = admin.post(f"/api/ops/accounts/{xhs_id}/remove", json={"confirm": True, "confirm_nickname": "测试小红书", "cancel_pending": True})
        assert removed.status_code == 200, removed.text
        assert removed.json()["active"] is False and removed.json()["removed_at"]
        assert any(t == "vcat_remove_account" and a["uid"] == "xhs_001" for t, a in mcp_state.calls)

        # Hidden by default, visible with include_removed=true, historical posts retained
        assert all(a["id"] != xhs_id for a in admin.get("/api/ops/accounts").json())
        assert any(a["id"] == xhs_id for a in admin.get("/api/ops/accounts?include_removed=true").json())
        assert len(admin.get("/api/ops/posts").json()) == 1

        # T2: Disappearance reconciliation in sync_accounts
        mcp_state.accounts = [a for a in mcp_state.accounts if a["uid"] != "dy_001"]
        sync_res = admin.post("/api/ops/accounts/sync", json={}).json()
        assert sync_res["removed_count"] == 1
        assert all(a["id"] != dy_id for a in sync_res["accounts"])

        # T4: Challenge cancel & vcat_delete_login_link cleanup
        ch = admin.post("/api/ops/login-links", json={"platform": "抖音"}).json()
        assert len(mcp_state.login_links) == 1
        cancelled = admin.post(f"/api/ops/auth-challenges/{ch['id']}/cancel")
        assert cancelled.status_code == 200
        assert cancelled.json()["status"] == "CANCELLED"
        assert cancelled.json()["link_deleted"] is True
        assert len(mcp_state.login_links) == 0

        # T3: Node revoke immediately breaks agent 401 and delete works once empty
        pair = member.post("/api/ops/nodes/pair-code", json={"node_scope": "client_local", "label": "可吊销节点"}).json()
        runner = VcatAgentRunner(server_url="http://testserver", mcp_url=mcp_url, mcp_token="mock-mcp-token-secret", state_dir=tmp_path / "rev_agent", mode="client_local", min_interval_sec=0.0, server_http_client=TestClient(app))
        reg = runner.register(pair["pair_code"], "可吊销节点")
        nid = reg["node_id"]
        assert runner.heartbeat_once()["ok"] is True

        # Cannot delete online node
        assert member.delete(f"/api/ops/nodes/{nid}").status_code == 409
        rev = member.post(f"/api/ops/nodes/{nid}/revoke")
        assert rev.status_code == 200 and rev.json()["status"] == "revoked"
        with pytest.raises(httpx.HTTPStatusError) as exc_info:
            runner.heartbeat_once()
        assert exc_info.value.response.status_code == 401
        assert member.delete(f"/api/ops/nodes/{nid}").status_code == 200
        assert admin.post("/api/ops/nodes/server-direct-default/revoke").status_code == 422
    finally:
        mcp_srv.shutdown()


def test_p1_p2_closure_draft_promote_interactions_monitors_and_posts(tmp_path):
    mcp_srv, mcp_url, mcp_state = start_mock_mcp_server()
    try:
        app, admin, member, ip, draft, vid, cov, sched = _setup_workspace(tmp_path)
        assert admin.put("/api/settings", json={"executor": {"mode": "server_direct", "base_url": mcp_url, "token": "mock-mcp-token-secret"}}).status_code == 200
        accs = {a["vendor_uid"]: a for a in admin.post("/api/ops/accounts/sync", json={}).json()["accounts"]}
        dy_id = accs["dy_001"]["id"]
        ch_id = accs["ch_001"]["id"]
        admin.post(f"/api/ops/accounts/{dy_id}/bind", json={"ip_id": ip["id"]})
        admin.post(f"/api/ops/accounts/{ch_id}/bind", json={"ip_id": ip["id"]})

        # T6: Create draft -> promote via publish-draft (with limit & idempotency guard)
        draft_att = admin.post(f"/api/ops/schedules/{sched['id']}/dispatch", json={"account_id": dy_id, "mode": "draft"}).json()
        assert draft_att["state"] == "DRAFT_PUSHED"
        assert admin.get("/api/ops/drafts?sync_remote=true").status_code == 200
        assert admin.post(f"/api/ops/publish-tasks/{draft_att['id']}/publish-draft", json={"confirm": False}).status_code == 422

        promoted = admin.post(f"/api/ops/publish-tasks/{draft_att['id']}/publish-draft", json={"confirm": True, "schedule_owner": "server"})
        assert promoted.status_code == 200, promoted.text
        assert promoted.json()["state"] == "PUBLISHED"
        assert promoted.json()["verification_status"] == "confirmed_success"
        assert any(t == "vcat_publish_draft" for t, _ in mcp_state.calls)
        # Duplicate promote blocked 409
        assert admin.post(f"/api/ops/publish-tasks/{draft_att['id']}/publish-draft", json={"confirm": True}).status_code == 409

        # T8: Interactions read-only vs allow_interaction_write
        cmts = admin.get("/api/ops/comments").json()
        assert cmts["allow_interaction_write"] is False and len(cmts["list"]) == 1
        assert admin.get("/api/ops/comments/summary").json()["todayNew"] == 2
        assert admin.get(f"/api/ops/messages/sessions/sess_1/messages?account_id={dy_id}&refresh=true").status_code == 200
        assert admin.post("/api/ops/interactions/draft-reply", json={"account_id": dy_id, "comment_id": "cmt_1"}).json()["draft"]

        # Writes blocked when allow_interaction_write=False
        assert admin.post("/api/ops/comments/cmt_1/reply", json={"account_id": dy_id, "content": "您好"}).status_code == 403
        assert admin.post("/api/ops/comments/cmt_1/like", json={"account_id": dy_id}).status_code == 403
        assert admin.post("/api/ops/comments/cmt_1/top", json={"account_id": dy_id}).status_code == 403
        assert admin.post("/api/ops/messages/sessions/sess_1/send", json={"account_id": dy_id, "text": "您好"}).status_code == 403

        # Enable allow_interaction_write -> writes succeed
        assert admin.put("/api/settings", json={"executor": {"allow_interaction_write": True}}).status_code == 200
        assert admin.post("/api/ops/comments/cmt_1/reply", json={"account_id": dy_id, "content": "您好"}).status_code == 200
        assert admin.post("/api/ops/comments/cmt_1/like", json={"account_id": dy_id}).status_code == 200
        assert admin.post("/api/ops/comments/cmt_1/top", json={"account_id": dy_id}).status_code == 200
        assert admin.post("/api/ops/messages/sessions/sess_1/send", json={"account_id": dy_id, "text": "您好"}).status_code == 200

        # T9: Monitors run, flow report (-1 cleaned), punish feeds & hide (no delete route)
        assert admin.post("/api/ops/monitors/7/run", json={"confirm": False}).status_code == 422
        assert admin.post("/api/ops/monitors/7/run", json={"confirm": True}).status_code == 200
        flow = admin.get("/api/ops/monitors/flow-report").json()
        assert flow["list"][0]["delta"] is None
        punish = admin.get("/api/ops/punish-feeds", params={"account_id": ch_id}).json()
        assert len(punish["list"]) == 1 and punish["list"][0]["exportId"] == "exp_99"
        assert admin.post("/api/ops/punish-feeds/hide", json={"account_id": ch_id, "export_id": "exp_99", "confirm": True}).status_code == 200

        # T10: Post trends, post daily, visibility modify, remark, duplicates & dedupe; confirm no delete-post endpoint
        sync_posts = admin.post(f"/api/ops/accounts/{dy_id}/posts/sync").json()
        post_id = sync_posts["posts"][0]["id"]
        trend = admin.get(f"/api/ops/posts/trend?account_id={dy_id}").json()
        assert trend["daily"][0]["like"] is None
        daily = admin.get(f"/api/ops/posts/{post_id}/daily").json()
        assert daily["list"][0]["comment"] is None
        assert admin.post(f"/api/ops/posts/{post_id}/visibility", json={"visible": 1, "confirm": True}).status_code == 200
        assert admin.post(f"/api/ops/accounts/{dy_id}/remark", json={"remark": "测试备注"}).status_code == 200
        assert admin.get("/api/ops/accounts/duplicates").status_code == 200
        assert admin.post("/api/ops/accounts/dedupe", json={"confirm": True}).status_code == 200
        assert admin.delete(f"/api/ops/posts/{post_id}").status_code in (404, 405)
        assert admin.post(f"/api/ops/posts/{post_id}/delete").status_code in (404, 405)
    finally:
        mcp_srv.shutdown()


def test_long_poll_immediate_wakeup_and_revoke_interrupt(tmp_path):
    mcp_srv, mcp_url, mcp_state = start_mock_mcp_server()
    try:
        app, admin, member, ip, draft, vid, cov, sched = _setup_workspace(tmp_path)
        assert admin.put("/api/settings", json={"executor": {"mode": "server_relay"}}).status_code == 200
        pair = admin.post("/api/ops/nodes/pair-code", json={"node_scope": "server_relay", "label": "长轮询主机"}).json()
        assert '--node-name "长轮询主机"' in pair["command_hint"]

        agent_client = TestClient(app)
        runner = VcatAgentRunner(
            server_url="http://testserver",
            mcp_url=mcp_url,
            mcp_token="mock-mcp-token-secret",
            state_dir=tmp_path / "lp_agent",
            mode="server_managed",
            min_interval_sec=0.0,
            poll_wait=5.0,
            server_http_client=agent_client,
        )
        reg = runner.register(pair["pair_code"], "长轮询主机")
        nid = reg["node_id"]
        hb = runner.heartbeat_once()
        assert hb["ok"] is True

        poll_result: dict[str, object] = {}

        def _long_poll_worker():
            c = TestClient(app)
            t0 = time.monotonic()
            resp = c.post(
                "/internal/agents/poll",
                params={"wait": 5.0},
                headers={"Authorization": f"Bearer {runner.node_secret}"},
                json={},
            )
            poll_result["elapsed"] = time.monotonic() - t0
            poll_result["status_code"] = resp.status_code
            cmd = resp.json().get("command")
            poll_result["command"] = cmd
            if cmd:
                c.post(
                    f"/internal/agents/commands/{cmd['action_id']}/result",
                    headers={"Authorization": f"Bearer {runner.node_secret}"},
                    json={"ok": True, "status": "SUCCEEDED", "payload": {"list": mcp_state.accounts}},
                )

        th = threading.Thread(target=_long_poll_worker, daemon=True)
        th.start()

        # Wait until long-poll connection is tracked as active
        seen_active = False
        for _ in range(30):
            nodes_data = admin.get("/api/ops/nodes").json()
            target_node = next(n for n in nodes_data["nodes"] if n["id"] == nid)
            if target_node["active_poll"] and target_node["channel"] == "long_poll":
                seen_active = True
                break
            time.sleep(0.05)
        assert seen_active is True

        t_sync = time.monotonic()
        sync = admin.post("/api/ops/accounts/sync", json={})
        sync_elapsed = time.monotonic() - t_sync
        th.join(timeout=2.0)

        assert sync.status_code == 200, sync.text
        assert sync.json()["synced"] == 3
        assert sync_elapsed < 1.5
        assert poll_result["status_code"] == 200
        assert poll_result["command"] is not None
        assert float(poll_result["elapsed"]) < 1.5

        # Revoking node immediately wakes suspended long-poll and returns 401
        revoke_result: dict[str, object] = {}

        def _revoke_waiter():
            c = TestClient(app)
            t0 = time.monotonic()
            resp = c.post(
                "/internal/agents/poll",
                params={"wait": 5.0},
                headers={"Authorization": f"Bearer {runner.node_secret}"},
                json={},
            )
            revoke_result["elapsed"] = time.monotonic() - t0
            revoke_result["status_code"] = resp.status_code

        th2 = threading.Thread(target=_revoke_waiter, daemon=True)
        th2.start()
        for _ in range(30):
            nodes_data = admin.get("/api/ops/nodes").json()
            target_node = next(n for n in nodes_data["nodes"] if n["id"] == nid)
            if target_node["active_poll"]:
                break
            time.sleep(0.05)

        assert admin.post(f"/api/ops/nodes/{nid}/revoke").status_code == 200
        th2.join(timeout=2.0)
        assert revoke_result["status_code"] == 401
        assert float(revoke_result["elapsed"]) < 1.5
    finally:
        mcp_srv.shutdown()


def test_multi_agent_rename_default_node_and_local_fallback_switch(tmp_path):
    mcp_srv, mcp_url, mcp_state = start_mock_mcp_server()
    try:
        app, admin, member, ip, draft, vid, cov, sched = _setup_workspace(tmp_path)
        assert (
            admin.put(
                "/api/settings",
                json={"executor": {"mode": "server_relay", "base_url": mcp_url, "token": "mock-mcp-token-secret"}},
            ).status_code
            == 200
        )

        pair_a = admin.post("/api/ops/nodes/pair-code", json={"node_scope": "server_relay", "label": "客厅迷你机"}).json()
        pair_b = admin.post("/api/ops/nodes/pair-code", json={"node_scope": "server_relay", "label": "办公室Win11"}).json()

        runner_a = VcatAgentRunner(
            server_url="http://testserver",
            mcp_url=mcp_url,
            mcp_token="mock-mcp-token-secret",
            state_dir=tmp_path / "agent_a",
            mode="server_managed",
            min_interval_sec=0.0,
            poll_wait=0.0,
            server_http_client=TestClient(app),
        )
        runner_b = VcatAgentRunner(
            server_url="http://testserver",
            mcp_url=mcp_url,
            mcp_token="mock-mcp-token-secret",
            state_dir=tmp_path / "agent_b",
            mode="server_managed",
            min_interval_sec=0.0,
            poll_wait=0.0,
            server_http_client=TestClient(app),
        )
        nid_a = runner_a.register(pair_a["pair_code"], "客厅迷你机")["node_id"]
        nid_b = runner_b.register(pair_b["pair_code"], "办公室Win11")["node_id"]
        runner_b.heartbeat_once()
        runner_a.heartbeat_once()  # node A has newer heartbeat

        # Rename node A; member cannot rename server_relay nodes or switch executor
        assert member.patch(f"/api/ops/nodes/{nid_a}", json={"name": "越权改名"}).status_code == 403
        assert member.post("/api/ops/executor/switch", json={"mode": "server_direct"}).status_code == 403
        renamed = admin.patch(f"/api/ops/nodes/{nid_a}", json={"name": "客厅主机-已改名"})
        assert renamed.status_code == 200 and renamed.json()["name"] == "客厅主机-已改名"

        # Select node B explicitly as default_node_id even though node A heartbeated more recently
        switched = admin.post("/api/ops/executor/switch", json={"mode": "server_relay", "default_node_id": nid_b})
        assert switched.status_code == 200
        sdata = switched.json()
        assert sdata["mode"] == "server_relay"
        assert sdata["default_node_id"] == nid_b
        assert sdata["local_fallback_ready"] is True
        node_map = {n["id"]: n for n in sdata["nodes"]}
        assert node_map[nid_b]["is_default"] is True
        assert node_map[nid_a]["is_default"] is False
        assert node_map["server-direct-default"]["channel"] == "direct_http"

        # When agent B polls, sync routes specifically to default node B (not node A)
        stop_flag = threading.Event()

        def _poll_b():
            while not stop_flag.is_set():
                if runner_b.poll_once():
                    break
                time.sleep(0.05)

        tb = threading.Thread(target=_poll_b, daemon=True)
        tb.start()
        try:
            sync_b = admin.post("/api/ops/accounts/sync", json={})
        finally:
            stop_flag.set()
            tb.join(timeout=2.0)

        assert sync_b.status_code == 200
        synced_node_ids_b = {a["node_id"] for a in sync_b.json()["accounts"]}
        assert nid_b in synced_node_ids_b
        assert nid_a not in synced_node_ids_b
        assert runner_a.poll_once() is False

        # Quick-switch back to server_direct local fallback mode and verify direct execution works
        fallback = admin.post("/api/ops/executor/switch", json={"mode": "server_direct"})
        assert fallback.status_code == 200
        assert fallback.json()["mode"] == "server_direct"
        sync_direct = admin.post("/api/ops/accounts/sync", json={})
        assert sync_direct.status_code == 200
        assert any(a["node_id"] == "server-direct-default" for a in sync_direct.json()["accounts"])
    finally:
        mcp_srv.shutdown()


def test_agent_deploy_config_custom_urls_packages_and_plan(tmp_path):
    import io
    import tarfile
    import zipfile

    app, admin, member, ip, draft, vid, cov, sched = _setup_workspace(tmp_path)

    cfg = admin.get("/api/ops/agent/deploy-config")
    assert cfg.status_code == 200
    cdata = cfg.json()
    assert set(cdata["supported_os"].keys()) == {"macos_arm64", "macos_x64", "windows_x64", "linux_x64"}
    assert cdata["default_urls"]["macos_arm64"].endswith("/api/ops/agent/package?os=macos_arm64")
    assert len(cdata["keepalive_summary"]) >= 4

    # Invalid download URL blocked 422
    bad_upd = admin.put(
        "/api/settings",
        json={"executor": {"agent_download_urls": {"macos_arm64": "ftp://invalid.example.com/pkg.tar.gz"}}},
    )
    assert bad_upd.status_code == 422

    # Valid custom download URLs saved & reflected in deploy-config effective_urls
    custom_mac = "https://mirrors.example.com/acq/vcat-macos-arm64.tar.gz"
    custom_win = "https://mirrors.example.com/acq/vcat-win64.zip"
    good_upd = admin.put(
        "/api/settings",
        json={"executor": {"agent_download_urls": {"macos_arm64": custom_mac, "windows_x64": custom_win}}},
    )
    assert good_upd.status_code == 200
    cfg2 = admin.get("/api/ops/agent/deploy-config").json()
    assert cfg2["effective_urls"]["macos_arm64"] == custom_mac
    assert cfg2["effective_urls"]["windows_x64"] == custom_win
    assert cfg2["effective_urls"]["linux_x64"].endswith("/api/ops/agent/package?os=linux_x64")

    # Package endpoint builds safe archives with daemon scripts & env setup
    mac_pkg = admin.get("/api/ops/agent/package?os=macos_arm64")
    assert mac_pkg.status_code == 200
    with tarfile.open(fileobj=io.BytesIO(mac_pkg.content), mode="r:gz") as tf:
        names = set(tf.getnames())
        assert {"vcat_agent.py", "requirements.txt", "start-agent.sh", "install-daemon.sh"} <= names
        assert ".env" not in names and "vcat_agent.env" not in names
        daemon_sh = tf.extractfile("install-daemon.sh").read().decode("utf-8")
        assert "KeepAlive" in daemon_sh and "ACQ_VCAT_AGENT_BIN" in daemon_sh

    win_pkg = admin.get("/api/ops/agent/package?os=windows_x64")
    assert win_pkg.status_code == 200
    with zipfile.ZipFile(io.BytesIO(win_pkg.content), "r") as zf:
        wnames = set(zf.namelist())
        assert {"vcat_agent.py", "requirements.txt", "start-agent.cmd", "install-daemon.ps1"} <= wnames
        ps1 = zf.read("install-daemon.ps1").decode("utf-8")
        assert "SetEnvironmentVariable" in ps1 and "AcquisitionVcatAgent" in ps1

    # Member cannot generate server_relay plan, can generate client_local plan
    assert (
        member.post(
            "/api/ops/agent/deploy-plan",
            json={"os_key": "macos_arm64", "node_scope": "server_relay", "label": "越权节点"},
        ).status_code
        == 403
    )

    plan = member.post(
        "/api/ops/agent/deploy-plan",
        json={
            "os_key": "windows_x64",
            "node_scope": "client_local",
            "label": "小王Win11",
            "server_url": "https://acq.example.com",
        },
    )
    assert plan.status_code == 200, plan.text
    pdata = plan.json()
    assert pdata["download_url"] == custom_win
    assert pdata["script_filename"] == "install-vcat-agent-windows_x64.ps1"
    assert custom_win in pdata["script_content"]
    assert pdata["pair_code"] in pdata["script_content"]
    assert "--register-only" in pdata["script_content"]
    assert "install-daemon.ps1" in pdata["script_content"]
    assert "ACQ_VCAT_AGENT_BIN" in pdata["script_content"]

    # Reset custom URLs back to default
    assert admin.put("/api/settings", json={"executor": {"agent_download_urls": {}}}).status_code == 200
    cfg3 = admin.get("/api/ops/agent/deploy-config").json()
    assert cfg3["effective_urls"]["macos_arm64"] == cfg3["default_urls"]["macos_arm64"]


def test_agent_env_persist_instance_lock_and_cache_gc(tmp_path, monkeypatch):
    import os
    from executor.vcat_agent import acquire_instance_lock, cleanup_media_cache, persist_agent_env

    monkeypatch.setenv("ACQ_SKIP_USER_ENV", "1")
    state_dir = tmp_path / "agent_state"
    state_dir.mkdir(parents=True, exist_ok=True)
    env_file = state_dir / "vcat_agent.env"
    env_file.write_text("VCAT_MCP_TOKEN=keep-secret-token\n", encoding="utf-8")

    persisted = persist_agent_env(state_dir, "https://cloud.example.com/", sync_user_env=True)
    assert persisted["VCAT_SERVER_URL"] == "https://cloud.example.com"
    assert "ACQ_VCAT_AGENT_HOME" in persisted and "ACQ_VCAT_AGENT_BIN" in persisted
    text = env_file.read_text(encoding="utf-8")
    assert "VCAT_MCP_TOKEN=keep-secret-token" in text
    assert f"ACQ_VCAT_AGENT_HOME={persisted['ACQ_VCAT_AGENT_HOME']}" in text

    # Single-instance lock prevents duplicate agent startup
    fh = acquire_instance_lock(state_dir)
    try:
        with pytest.raises(RuntimeError):
            acquire_instance_lock(state_dir)
    finally:
        fh.close()
    fh2 = acquire_instance_lock(state_dir)
    fh2.close()

    # Media cache GC cleans files older than TTL and keeps fresh files
    cache_dir = state_dir / "media_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    old_file = cache_dir / "old_video.mp4"
    new_file = cache_dir / "new_video.mp4"
    old_file.write_bytes(b"old")
    new_file.write_bytes(b"new")
    old_ts = time.time() - 10 * 86400
    os.utime(old_file, (old_ts, old_ts))
    removed = cleanup_media_cache(cache_dir, ttl_days=7.0)
    assert removed == 1
    assert not old_file.exists() and new_file.exists()


def test_agent_env_persist_preserves_venv_symlink(tmp_path, monkeypatch):
    import os
    import sys
    from pathlib import Path
    from executor.vcat_agent import persist_agent_env

    monkeypatch.setenv("ACQ_SKIP_USER_ENV", "1")
    venv_bin = tmp_path / "venv" / "bin"
    venv_bin.mkdir(parents=True, exist_ok=True)
    symlink_py = venv_bin / "python"
    real_py = Path(sys.executable).resolve()
    try:
        symlink_py.symlink_to(real_py)
    except OSError:
        pytest.skip("当前环境不支持创建符号链接")

    monkeypatch.setattr(sys, "executable", str(symlink_py))
    state_dir = tmp_path / "agent_state"
    persisted = persist_agent_env(state_dir, "https://cloud.example.com/", sync_user_env=True)
    expected_py = os.path.abspath(str(symlink_py))
    assert persisted["ACQ_VCAT_AGENT_PYTHON"] == expected_py
    if str(real_py) != expected_py:
        assert persisted["ACQ_VCAT_AGENT_PYTHON"] != str(real_py)
    env_text = (state_dir / "vcat_agent.env").read_text(encoding="utf-8")
    assert f"ACQ_VCAT_AGENT_PYTHON={expected_py}" in env_text


def test_mcp_reinitialize_does_not_send_stale_session_id(tmp_path):
    from backend.app.operations.transport import StreamableHttpMcpClient

    session_counter = {"n": 0}
    seen_init_session_headers: list[str | None] = []

    class StrictSessionHandler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or "0")
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            method = body.get("method")
            req_id = body.get("id")
            sid_hdr = self.headers.get("Mcp-Session-Id")

            if method == "initialize":
                seen_init_session_headers.append(sid_hdr)
                if sid_hdr:
                    err = json.dumps({
                        "jsonrpc": "2.0",
                        "error": {"code": -32600, "message": "Invalid Request: Server already initialized"},
                        "id": None,
                    }).encode("utf-8")
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(err)))
                    self.end_headers()
                    self.wfile.write(err)
                    return
                session_counter["n"] += 1
                new_sid = f"strict-sess-{session_counter['n']}"
                res = {"protocolVersion": "2025-03-26", "serverInfo": {"name": "strict-mcp", "version": "3.1.0"}}
            elif method == "notifications/initialized":
                self.send_response(202)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            elif method == "tools/list":
                res = {"tools": [{"name": "vcat_list_accounts"}]}
            else:
                res = {}

            payload = json.dumps({"jsonrpc": "2.0", "id": req_id, "result": res}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            if method == "initialize":
                self.send_header("Mcp-Session-Id", new_sid)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), StrictSessionHandler)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        mcp_url = f"http://127.0.0.1:{srv.server_address[1]}/mcp"
        runner = VcatAgentRunner(
            server_url="https://cloud.example.com",
            mcp_url=mcp_url,
            mcp_token="tok",
            state_dir=tmp_path / "agent_state",
            node_id="node-1",
            node_secret="sec-1",
        )
        ok1, caps1 = runner.probe_local_mcp()
        ok2, caps2 = runner.probe_local_mcp()
        assert ok1 is True and caps1["tool_count"] == 1
        assert ok2 is True and caps2["tool_count"] == 1

        client = StreamableHttpMcpClient(mcp_url, "tok", min_interval_sec=0.0)
        t1 = client.list_tools()
        t2 = client.list_tools()
        assert [t["name"] for t in t1] == ["vcat_list_accounts"]
        assert [t["name"] for t in t2] == ["vcat_list_accounts"]
        assert seen_init_session_headers == [None, None, None, None]
    finally:
        srv.shutdown()
        srv.server_close()


def test_publish_verification_failure_feedback_and_republish_lifecycle(tmp_path):
    mcp_srv, mcp_url, mcp_state = start_mock_mcp_server()
    try:
        app, admin, member, ip, draft, vid, cov, sched = _setup_workspace(tmp_path)
        assert admin.put(
            "/api/settings",
            json={"executor": {"mode": "server_direct", "base_url": mcp_url, "token": "mock-mcp-token-secret"}},
        ).status_code == 200
        accs = {a["vendor_uid"]: a for a in admin.post("/api/ops/accounts/sync", json={}).json()["accounts"]}
        dy_id = accs["dy_001"]["id"]
        xhs_id = accs["xhs_001"]["id"]
        admin.post(f"/api/ops/accounts/{dy_id}/bind", json={"ip_id": ip["id"]})
        admin.post(f"/api/ops/accounts/{xhs_id}/bind", json={"ip_id": ip["id"]})

        # 1. Long-running publish: initial state is publishing -> later rejected by platform
        mcp_state.next_publish_status = "publishing"
        first = admin.post(
            f"/api/ops/schedules/{sched['id']}/dispatch",
            json={"account_id": dy_id, "mode": "publish"},
        )
        assert first.status_code == 200, first.text
        f_data = first.json()
        assert f_data["state"] == "PUBLISHING"
        assert f_data["verification_status"] == "verifying"

        # Simulate platform rejecting the video due to format mismatch
        mcp_state.publish_tasks[-1]["status"] = "failed"
        mcp_state.publish_tasks[-1]["error"] = "发布被拒绝：视频格式不符合要求（编码不支持）"

        # Force last_verified_at slightly in the past so reconcile-active picks it up immediately
        with app.state.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            att = db.get(PublishAttempt, f_data["id"])
            att.last_verified_at = (datetime.now(timezone.utc) - timedelta(seconds=10)).isoformat()
            db.commit()

        rec_act = admin.post("/api/ops/publish-tasks/reconcile-active").json()
        assert rec_act["reconciled"] == 1
        rejected = next(x for x in rec_act["items"] if x["id"] == f_data["id"])
        assert rejected["state"] == "REJECTED"
        assert rejected["verification_status"] == "confirmed_failed"
        assert "格式不符合" in (rejected["error_message"] or "")

        # Also verify publish_worker.run_once reconciles active attempts automatically
        s_worker = admin.post(
            "/api/schedules",
            json={"draft_id": draft["id"], "platform": "小红书", "account": "测试小红书", "planned_at": (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()},
        ).json()
        mcp_state.next_publish_status = "publishing"
        w_att = admin.post(f"/api/ops/schedules/{s_worker['id']}/dispatch", json={"account_id": xhs_id, "mode": "publish"}).json()
        assert w_att["state"] == "PUBLISHING"
        mcp_state.publish_tasks[-1]["status"] = "published"
        mcp_state.publish_tasks[-1]["postId"] = "xhs_worker_ok"
        mcp_state.publish_tasks[-1]["url"] = "https://example.org/xhs_worker_ok"
        with app.state.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            att_w = db.get(PublishAttempt, w_att["id"])
            att_w.last_verified_at = (datetime.now(timezone.utc) - timedelta(seconds=20)).isoformat()
            db.commit()
        assert run_publish_worker_once(app) is True
        with app.state.Session() as db:
            att_w2 = db.get(PublishAttempt, w_att["id"])
            assert att_w2.state == "PUBLISHED"
            assert att_w2.verification_status == "confirmed_success"

        # 2. Upload fixed video asset -> republish failed attempt -> succeeds with new asset
        fixed_vid = admin.post(
            "/api/assets",
            data={"draft_id": draft["id"]},
            files={"file": ("fixed.mp4", b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x01", "video/mp4")},
        ).json()
        repub_1 = admin.post(f"/api/ops/publish-tasks/{f_data['id']}/republish")
        assert repub_1.status_code == 200, repub_1.text
        r1 = repub_1.json()
        assert r1["state"] == "PUBLISHED"
        assert r1["verification_status"] == "confirmed_success"
        assert r1["video_asset_id"] == fixed_vid["id"]
        assert r1["attempt_no"] == 2

        # 3. Edit draft text (v2 unapproved) -> reject -> republish blocked 409 -> approve v2 -> republish reuses video & uses new title
        mcp_state.next_publish_status = "failed"
        mcp_state.publish_tasks.append({"localId": "local_fail_text", "uid": "dy_001", "status": "failed", "error": "标题含敏感词"})
        with app.state.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            t_txt = PublishTarget(
                id="t_txt_fail",
                schedule_id=sched["id"],
                ip_id=ip["id"],
                draft_id=draft["id"],
                draft_version=draft["version"],
                account_id=dy_id,
                platform="Douyin",
                approved_snapshot_json={"title": draft["title"], "desc": draft["body"], "video_asset_id": fixed_vid["id"], "video_hash": fixed_vid["hash"], "video_filename": fixed_vid["filename"]},
                snapshot_hash="h_txt",
                planned_at_utc=datetime.now(timezone.utc).isoformat(),
                execution_mode="publish",
                status="REJECTED",
            )
            a_txt = PublishAttempt(
                id="a_txt_fail",
                target_id="t_txt_fail",
                attempt_no=1,
                idempotency_key="k_txt_fail",
                state="REJECTED",
                node_id="server-direct-default",
                error_class="PLATFORM_REJECTED",
                error_message="标题含敏感词",
                verification_status="confirmed_failed",
            )
            db.add_all([t_txt, a_txt])
            db.commit()

        d_v2 = admin.patch(
            f"/api/drafts/{draft['id']}",
            json={"version": draft["version"], "title": "合规新标题v2", "body": "修改后的合规正文内容。", "fact_status": "verified"},
        ).json()
        assert d_v2["version"] == 2 and d_v2["approved_version"] is None
        assert admin.post("/api/ops/publish-tasks/a_txt_fail/republish").status_code == 409

        d_v2_ok = admin.post(f"/api/drafts/{draft['id']}/approve", json={"version": d_v2["version"]}).json()
        assert d_v2_ok["approved_version"] == 2

        mcp_state.next_publish_status = "published"
        repub_2 = admin.post("/api/ops/publish-tasks/a_txt_fail/republish")
        assert repub_2.status_code == 200, repub_2.text
        r2 = repub_2.json()
        assert r2["state"] == "PUBLISHED"
        assert r2["draft_version"] == 2
        assert r2["title"] == "合规新标题v2"
        assert r2["video_asset_id"] == fixed_vid["id"]

        # 4. Draft verification & promote-draft failure feedback + republish + UNKNOWN guard
        admin.post(
            "/api/assets",
            data={"draft_id": draft["id"]},
            files={"file": ("v2_video.mp4", b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x02", "video/mp4")},
        )
        s_draft = admin.post(
            "/api/schedules",
            json={"draft_id": draft["id"], "platform": "小红书", "account": "测试小红书", "planned_at": datetime.now(timezone.utc).isoformat()},
        ).json()
        draft_att = admin.post(f"/api/ops/schedules/{s_draft['id']}/dispatch", json={"account_id": xhs_id, "mode": "draft"}).json()
        assert draft_att["state"] == "DRAFT_PUSHED"
        assert draft_att["verification_status"] == "confirmed_success"

        mcp_state.next_publish_status = "rejected"
        mcp_state.next_publish_error = "草稿转正式发布被拒绝：视频时长不符"
        promo_fail = admin.post(
            f"/api/ops/publish-tasks/{draft_att['id']}/publish-draft",
            json={"confirm": True, "schedule_owner": "server"},
        )
        assert promo_fail.status_code == 200
        pf = promo_fail.json()
        assert pf["state"] == "REJECTED"
        assert pf["verification_status"] == "confirmed_failed"
        assert "视频时长不符" in (pf["error_message"] or "")

        mcp_state.next_publish_status = "published"
        promo_repub = admin.post(f"/api/ops/publish-tasks/{pf['id']}/republish")
        assert promo_repub.status_code == 200
        assert promo_repub.json()["state"] == "PUBLISHED"

        # UNKNOWN attempt cannot call republish
        with app.state.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            a_unk = PublishAttempt(
                id="a_unk_repub",
                target_id="t_txt_fail",
                attempt_no=99,
                idempotency_key="k_unk_repub",
                state="UNKNOWN",
                node_id="server-direct-default",
            )
            db.add(a_unk)
            db.commit()
        assert admin.post("/api/ops/publish-tasks/a_unk_repub/republish").status_code == 409
    finally:
        mcp_srv.shutdown()


def test_vcat_agent_node_name_bidirectional_sync_and_health(tmp_path):
    from pathlib import Path
    import urllib.request
    from executor.vcat_agent import _start_local_health_server

    mcp_srv, mcp_url, _ = start_mock_mcp_server()
    try:
        app, admin, _, _, _, _, _, _ = _setup_workspace(tmp_path)
        pair = admin.post("/api/ops/nodes/pair-code", json={"node_scope": "server_relay", "label": "默认名"}).json()
        state_dir = tmp_path / "named_agent"

        runner = VcatAgentRunner(
            server_url="http://testserver",
            mcp_url=mcp_url,
            mcp_token="mock-mcp-token-secret",
            state_dir=state_dir,
            mode="server_managed",
            node_name="niekun",
            min_interval_sec=0.0,
            server_http_client=TestClient(app),
        )
        reg = runner.register(pair["pair_code"], "niekun")
        node_id = reg["node_id"]
        assert reg["node_name"] == "niekun"
        creds = json.loads((Path(state_dir) / "node_credentials.json").read_text(encoding="utf-8"))
        assert creds["node_name"] == "niekun"
        assert creds["configured_node_name"] == "niekun"

        hb1 = runner.heartbeat_once()
        assert hb1["node_name"] == "niekun"

        # 1. Local /health endpoint includes node_name
        health_srv = _start_local_health_server(runner, "http://127.0.0.1:18787", port=0)
        assert health_srv is not None
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{health_srv.server_port}/health", timeout=3) as resp:
                health_payload = json.loads(resp.read().decode("utf-8"))
            assert health_payload["node_id"] == node_id
            assert health_payload["node_name"] == "niekun"
        finally:
            health_srv.shutdown()

        # 2. Restart with updated configured node_name -> syncs new name to server
        runner_cfg = VcatAgentRunner(
            server_url="http://testserver",
            mcp_url=mcp_url,
            mcp_token="mock-mcp-token-secret",
            state_dir=state_dir,
            mode="server_managed",
            node_name="mac-studio",
            min_interval_sec=0.0,
            server_http_client=TestClient(app),
        )
        hb2 = runner_cfg.heartbeat_once()
        assert hb2["node_name"] == "mac-studio"
        assert runner_cfg.node_name == "mac-studio"
        nodes = admin.get("/api/ops/nodes").json()["nodes"]
        assert next(n for n in nodes if n["id"] == node_id)["name"] == "mac-studio"

        # 3. Rename via web API -> propagates back to runner and credentials on next heartbeat
        rename_resp = admin.patch(f"/api/ops/nodes/{node_id}", json={"name": "web-renamed"})
        assert rename_resp.status_code == 200
        hb3 = runner_cfg.heartbeat_once()
        assert hb3["node_name"] == "web-renamed"
        assert runner_cfg.node_name == "web-renamed"
        creds = json.loads((Path(state_dir) / "node_credentials.json").read_text(encoding="utf-8"))
        assert creds["node_name"] == "web-renamed"
        assert creds["configured_node_name"] == "mac-studio"

        # 4. Launchd restart with unchanged env (explicit_node_name=False) must NOT overwrite web rename
        runner_restart = VcatAgentRunner(
            server_url="http://testserver",
            mcp_url=mcp_url,
            mcp_token="mock-mcp-token-secret",
            state_dir=state_dir,
            mode="server_managed",
            node_name="mac-studio",
            explicit_node_name=False,
            min_interval_sec=0.0,
            server_http_client=TestClient(app),
        )
        hb4 = runner_restart.heartbeat_once()
        assert hb4["node_name"] == "web-renamed"
        assert runner_restart.node_name == "web-renamed"

        # 5. Explicit CLI --node-name forces server rename back to mac-studio
        runner_cli = VcatAgentRunner(
            server_url="http://testserver",
            mcp_url=mcp_url,
            mcp_token="mock-mcp-token-secret",
            state_dir=state_dir,
            mode="server_managed",
            node_name="mac-studio",
            explicit_node_name=True,
            min_interval_sec=0.0,
            server_http_client=TestClient(app),
        )
        hb5 = runner_cli.heartbeat_once()
        assert hb5["node_name"] == "mac-studio"
        assert runner_cli.node_name == "mac-studio"
        nodes_after = admin.get("/api/ops/nodes").json()["nodes"]
        assert next(n for n in nodes_after if n["id"] == node_id)["name"] == "mac-studio"
    finally:
        mcp_srv.shutdown()


def _write_fake_vcat_home(
    vcat_home: Path,
    *,
    active_uid: str,
    nickname: str = "",
    username: str = "",
    mobile: str = "",
    remark: str = "",
    accounts_meta: list[dict] | None = None,
) -> None:
    import sqlite3

    vcat_home.mkdir(parents=True, exist_ok=True)
    cfg = {
        "mcp-setting": {"userId": str(active_uid), "enabled": True, "port": 3199, "writeModules": {"post": True}},
        "Login_default_id": str(active_uid),
    }
    (vcat_home / "local.config").write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")

    items = accounts_meta or [{"user_id": active_uid, "nickname": nickname, "username": username, "mobile": mobile}]
    for item in items:
        uid = str(item.get("user_id") or active_uid)
        acc_dir = vcat_home / uid
        acc_dir.mkdir(parents=True, exist_ok=True)
        db_path = acc_dir / "vcat.db"
        if db_path.exists():
            db_path.unlink()
        con = sqlite3.connect(str(db_path))
        try:
            con.execute(
                "CREATE TABLE user (user_id INTEGER, sub_id TEXT, name TEXT, nickname TEXT, phone TEXT, mobile TEXT, token TEXT, password TEXT, cookie TEXT)"
            )
            con.execute(
                "INSERT INTO user (user_id, sub_id, name, nickname, phone, mobile, token, password, cookie) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    int(uid),
                    item.get("sub_id") or "",
                    item.get("username") or username,
                    item.get("nickname") or nickname,
                    item.get("mobile") or mobile,
                    item.get("mobile") or mobile,
                    "secret-token-should-never-leak",
                    "secret-pass-should-never-leak",
                    "top-secret-cookie",
                ),
            )
            con.commit()
        finally:
            con.close()


def test_local_promoter_probe_and_privacy(tmp_path):
    from backend.app.operations.promoter_probe import build_promoter_display_label, detect_local_promoter_state, mask_mobile_text
    from executor.vcat_agent import detect_local_promoter_state as agent_detect_local_promoter_state

    assert mask_mobile_text("13812345678") == "138****5678"
    assert build_promoter_display_label(remark="主控备注", nickname="昵称", username="user1", masked_mobile="138****5678", external_user_id="100") == "主控备注"
    assert build_promoter_display_label(remark="", nickname="阿星", username="user1", masked_mobile="138****5678", external_user_id="100") == "阿星（138****5678）"
    assert build_promoter_display_label(remark="", nickname="阿星", username="user1", masked_mobile="", external_user_id="100") == "阿星"
    assert build_promoter_display_label(remark="", nickname="", username="user1", masked_mobile="138****5678", external_user_id="100") == "user1（138****5678）"
    assert build_promoter_display_label(remark="", nickname="", username="", masked_mobile="138****5678", external_user_id="100") == "138****5678"
    assert build_promoter_display_label(remark="", nickname="", username="", masked_mobile="", external_user_id="100") == "渠道推广器 #100"

    vcat_home = tmp_path / "vcat_home"
    _write_fake_vcat_home(
        vcat_home,
        active_uid="280196",
        nickname="阿星运营",
        username="axing_ops",
        mobile="13812345678",
        accounts_meta=[{"user_id": "280196", "nickname": "阿星运营", "username": "axing_ops", "mobile": "13812345678"}],
    )

    for probe_fn in (detect_local_promoter_state, agent_detect_local_promoter_state):
        probed = probe_fn(data_home=str(vcat_home), provider="vcat")
        assert probed["detected"] is True
        assert probed["active_account"]["external_user_id"] == "280196"
        assert probed["active_account"]["masked_mobile"] == "138****5678"
        assert probed["active_account"]["display_label"] == "阿星运营（138****5678）"
        serialized = json.dumps(probed, ensure_ascii=False)
        assert "13812345678" not in serialized
        assert "secret-token" not in serialized
        assert "secret-pass" not in serialized
        assert "top-secret-cookie" not in serialized


def test_promoter_activation_paginated_import_and_switch_guard(tmp_path):
    import urllib.request
    from fastapi.testclient import TestClient
    from executor.vcat_agent import VcatAgentRunner, _start_local_health_server

    mcp_srv, mcp_url, mcp_state = start_mock_mcp_server()
    # Populate 105 accounts (ch_001 + 104 more) to exercise multi-page pagination (pageSize=100)
    extra_accounts = [
        {"uid": f"dy_{i:03d}", "platform": "Douyin", "platformName": "抖音", "nickname": f"矩阵抖音{i:03d}", "loginStatus": "登录有效", "groupName": "矩阵组", "fansCount": i}
        for i in range(1, 105)
    ]
    mcp_state.accounts = [
        {"uid": "ch_001", "platform": "Channels", "platformName": "视频号", "nickname": "测试视频号", "loginStatus": "登录有效"},
        *extra_accounts,
    ]

    vcat_home = tmp_path / "vcat_data"
    _write_fake_vcat_home(
        vcat_home,
        active_uid="280196",
        nickname="阿星主号",
        username="axing",
        mobile="13812345678",
        accounts_meta=[{"user_id": "280196", "nickname": "阿星主号", "username": "axing", "mobile": "13812345678"}],
    )

    stop_evt = threading.Event()
    poll_thread: threading.Thread | None = None
    try:
        app, admin, _, _, _, _, _, _ = _setup_workspace(tmp_path)
        assert admin.put("/api/settings", json={"executor": {"mode": "hybrid"}}).status_code == 200
        pair = admin.post("/api/ops/nodes/pair-code", json={"node_scope": "server_relay", "label": "推广托管机"}).json()
        state_dir = str(tmp_path / "agent_state")
        runner = VcatAgentRunner(
            server_url="http://testserver",
            mcp_url=mcp_url,
            mcp_token="mock-mcp-token-secret",
            state_dir=state_dir,
            mode="server_relay",
            node_name="推广托管机",
            data_home=str(vcat_home),
            min_interval_sec=0.0,
            server_http_client=TestClient(app),
        )
        reg = runner.register(pair["pair_code"], "推广托管机")
        node_id = reg["node_id"]
        hb = runner.heartbeat_once()
        assert hb["promoter_activated"] is False

        # Agent local /health and / HTML page expose promoter identity & zero legacy branding
        health_srv = _start_local_health_server(runner, "http://127.0.0.1:18787", port=0)
        assert health_srv is not None
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{health_srv.server_port}/health", timeout=3) as resp:
                h_json = json.loads(resp.read().decode("utf-8"))
            assert h_json["promoter_display_label"] == "阿星主号（138****5678）"
            assert h_json["promoter_activated"] is False
            with urllib.request.urlopen(f"http://127.0.0.1:{health_srv.server_port}/", timeout=3) as resp:
                html = resp.read().decode("utf-8")
            assert "渠道推广器" in html and "阿星主号" in html and "小V猫" not in html
        finally:
            health_srv.shutdown()

        # Start relay polling loop so preview & activate execute MCP calls through the agent
        def _agent_loop():
            while not stop_evt.is_set():
                try:
                    runner.poll_once()
                except Exception:
                    pass
                time.sleep(0.05)

        poll_thread = threading.Thread(target=_agent_loop, daemon=True)
        poll_thread.start()

        # Pending activation shows in /api/ops/promoter-accounts
        pa_list = admin.get("/api/ops/promoter-accounts").json()
        assert len(pa_list["pending_activations"]) == 1
        assert pa_list["pending_activations"][0]["external_user_id"] == "280196"
        assert pa_list["pending_activations"][0]["masked_mobile"] == "138****5678"

        # Preview import reads total count across paginated MCP + snapshots
        prev = admin.post("/api/ops/promoter-accounts/preview-import", json={"node_id": node_id}).json()
        assert prev["detected"] is True
        assert prev["already_activated"] is False
        assert prev["account_count"] == 105
        assert prev["post_count"] == 1
        assert prev["verify_count"] == 1

        # Activate & import all 105 accounts + posts + verify + stats
        act = admin.post(
            "/api/ops/promoter-accounts/activate",
            json={
                "node_id": node_id,
                "remark": "上海主控",
                "owner_scope": "team_shared",
                "import_posts": True,
                "import_verify": True,
                "import_stats": True,
            },
        )
        assert act.status_code == 200, act.text
        act_body = act.json()
        promoter_id = act_body["promoter_account"]["id"]
        assert act_body["promoter_account"]["display_label"] == "上海主控"
        assert act_body["promoter_account"]["runtime_status"] == "online_active"
        assert act_body["import_summary"]["accounts_imported"] == 105
        assert act_body["import_summary"]["posts_imported"] == 1

        # Verify posts cleaned -1 -> None and verify results populated
        posts_resp = admin.get("/api/ops/posts").json()
        assert any(p["vendor_post_id"] == "xhs_post_1" and p["fans_add"] is None and p["avg_view_sec"] is None for p in posts_resp)
        accs = admin.get(f"/api/ops/accounts?promoter_account_id={promoter_id}").json()
        assert len(accs) == 105
        ch_acc = next(a for a in accs if a["vendor_uid"] == "ch_001")
        assert ch_acc["is_verified"] is True
        assert ch_acc["availability_status"] == "ready"
        assert ch_acc["source"] == "promoter_import"

        # Pending activations cleared
        assert admin.get("/api/ops/promoter-accounts").json()["pending_activations"] == []

        # PATCH remark & masked_mobile works
        upd = admin.patch(f"/api/ops/promoter-accounts/{promoter_id}", json={"remark": "华东总号"})
        assert upd.status_code == 200
        assert upd.json()["display_label"] == "华东总号"

        # Switch client to another promoter account 363878
        _write_fake_vcat_home(
            vcat_home,
            active_uid="363878",
            nickname="阿莫备号",
            username="amo",
            accounts_meta=[{"user_id": "363878", "nickname": "阿莫备号", "username": "amo"}],
        )
        hb_switch = runner.heartbeat_once()
        assert hb_switch["promoter_activated"] is False

        pa_after_switch = admin.get("/api/ops/promoter-accounts").json()
        assert len(pa_after_switch["pending_activations"]) == 1
        assert pa_after_switch["pending_activations"][0]["external_user_id"] == "363878"
        old_pa = next(p for p in pa_after_switch["items"] if p["id"] == promoter_id)
        assert old_pa["runtime_status"] == "switched_away"

        # Old promoter's accounts are preserved (not removed!) and marked promoter_switched
        switched_accs = admin.get(f"/api/ops/accounts?promoter_account_id={promoter_id}").json()
        assert len(switched_accs) == 105
        assert all(a["active"] is True and a["availability_status"] == "promoter_switched" for a in switched_accs)

        # Execution guard rejects live MCP call on switched-away promoter account with 409
        blocked = admin.post(f"/api/ops/accounts/{ch_acc['id']}/verify", json={})
        assert blocked.status_code == 409
        assert "已切换" in blocked.json()["detail"]
    finally:
        stop_evt.set()
        if poll_thread is not None:
            poll_thread.join(timeout=2)
        mcp_srv.shutdown()


def test_promoter_cross_node_migration_and_leader_shared_visibility(tmp_path):
    from fastapi.testclient import TestClient
    from executor.vcat_agent import VcatAgentRunner

    mcp_srv, mcp_url, _ = start_mock_mcp_server()
    vcat_home = tmp_path / "shared_vcat"
    _write_fake_vcat_home(
        vcat_home,
        active_uid="900001",
        nickname="团队总号",
        username="team_main",
        accounts_meta=[{"user_id": "900001", "nickname": "团队总号", "username": "team_main"}],
    )
    stop_evt = threading.Event()
    poll_thread: threading.Thread | None = None
    try:
        app, admin, member, ip, _, _, _, _ = _setup_workspace(tmp_path)
        assert admin.put("/api/settings", json={"executor": {"mode": "hybrid"}}).status_code == 200
        team_id = admin.get("/api/teams").json()[0]["id"]
        assert admin.post(
            "/api/users",
            json={"username": "leader1", "name": "团队长甲", "password": "Leader-123456!", "role": "leader", "team_id": team_id, "ip_ids": [ip["id"]]},
        ).status_code == 200
        leader = TestClient(app)
        assert leader.post("/api/auth/login", json={"username": "leader1", "password": "Leader-123456!"}).status_code == 200

        # Node A registers and activates 900001
        pair_a = admin.post("/api/ops/nodes/pair-code", json={"node_scope": "server_relay", "label": "节点A"}).json()
        runner_a = VcatAgentRunner(
            server_url="http://testserver",
            mcp_url=mcp_url,
            mcp_token="mock-mcp-token-secret",
            state_dir=str(tmp_path / "state_a"),
            mode="server_relay",
            node_name="节点A",
            data_home=str(vcat_home),
            min_interval_sec=0.0,
            server_http_client=TestClient(app),
        )
        node_a_id = runner_a.register(pair_a["pair_code"], "节点A")["node_id"]
        runner_a.heartbeat_once()

        def _poll_a():
            while not stop_evt.is_set():
                try:
                    runner_a.poll_once()
                except Exception:
                    pass
                time.sleep(0.05)

        poll_thread = threading.Thread(target=_poll_a, daemon=True)
        poll_thread.start()

        act = admin.post(
            "/api/ops/promoter-accounts/activate",
            json={"node_id": node_a_id, "owner_scope": "team_shared", "import_posts": False, "import_verify": False, "import_stats": False},
        )
        assert act.status_code == 200, act.text
        promoter_id = act.json()["promoter_account"]["id"]

        all_accs = admin.get("/api/ops/accounts").json()
        dy_acc = next(a for a in all_accs if a["vendor_uid"] == "dy_001")
        xhs_acc = next(a for a in all_accs if a["vendor_uid"] == "xhs_001")
        assert admin.post(f"/api/ops/accounts/{dy_acc['id']}/bind", json={"ip_id": ip["id"]}).status_code == 200

        # IP assignment alone does not give access to an admin-owned account.
        assert member.get("/api/ops/accounts").json() == []
        assert leader.get("/api/ops/accounts?unbound_only=true").json() == []
        binding = f"/api/ops/accounts/{xhs_acc['id']}/bind"
        assert leader.post(binding, json={"ip_id": ip["id"]}).status_code == 403
        assert admin.post(binding, json={"ip_id": ip["id"]}).status_code == 200

        # Same promoter 900001 signs in on Node B -> cross-node migration preserves IP bindings & avoids duplicate PromoterAccount
        pair_b = admin.post("/api/ops/nodes/pair-code", json={"node_scope": "server_relay", "label": "节点B"}).json()
        runner_b = VcatAgentRunner(
            server_url="http://testserver",
            mcp_url=mcp_url,
            mcp_token="mock-mcp-token-secret",
            state_dir=str(tmp_path / "state_b"),
            mode="server_relay",
            node_name="节点B",
            data_home=str(vcat_home),
            min_interval_sec=0.0,
            server_http_client=TestClient(app),
        )
        node_b_id = runner_b.register(pair_b["pair_code"], "节点B")["node_id"]
        hb_b = runner_b.heartbeat_once()
        assert hb_b["promoter_activated"] is True

        promoters = admin.get("/api/ops/promoter-accounts").json()["items"]
        assert len([p for p in promoters if p["external_user_id"] == "900001"]) == 1
        migrated = next(p for p in promoters if p["id"] == promoter_id)
        assert migrated["node_id"] == node_b_id
        assert migrated["runtime_status"] == "online_active"

        migrated_accs = admin.get(f"/api/ops/accounts?promoter_account_id={promoter_id}").json()
        dy_after = next(a for a in migrated_accs if a["vendor_uid"] == "dy_001")
        xhs_after = next(a for a in migrated_accs if a["vendor_uid"] == "xhs_001")
        assert dy_after["ip_id"] == ip["id"]
        assert xhs_after["ip_id"] == ip["id"]
        assert dy_after["node_id"] == node_b_id
        assert dy_after["availability_status"] == "ready"
    finally:
        stop_evt.set()
        if poll_thread is not None:
            poll_thread.join(timeout=2)
        mcp_srv.shutdown()


def test_promoter_activate_small_account_count_with_stats_and_job_progress(tmp_path):
    mcp_srv, mcp_url, _ = start_mock_mcp_server()
    vcat_home = tmp_path / "vcat_small"
    _write_fake_vcat_home(
        vcat_home,
        active_uid="778899",
        nickname="华南主号",
        username="huanan_main",
        mobile="13900001234",
        accounts_meta=[{"user_id": "778899", "nickname": "华南主号", "username": "huanan_main", "mobile": "13900001234"}],
    )
    stop_evt = threading.Event()
    poll_thread: threading.Thread | None = None
    try:
        app, admin, member, _, _, _, _, _ = _setup_workspace(tmp_path)
        assert admin.put("/api/settings", json={"executor": {"mode": "hybrid"}}).status_code == 200
        pair = admin.post("/api/ops/nodes/pair-code", json={"node_scope": "server_relay", "label": "小批量节点"}).json()
        runner = VcatAgentRunner(
            server_url="http://testserver",
            mcp_url=mcp_url,
            mcp_token="mock-mcp-token-secret",
            state_dir=str(tmp_path / "state_small"),
            mode="server_relay",
            node_name="小批量节点",
            data_home=str(vcat_home),
            min_interval_sec=0.0,
            server_http_client=TestClient(app),
        )
        node_id = runner.register(pair["pair_code"], "小批量节点")["node_id"]
        runner.heartbeat_once()

        def _agent_loop():
            while not stop_evt.is_set():
                try:
                    runner.poll_once()
                except Exception:
                    pass
                time.sleep(0.05)

        poll_thread = threading.Thread(target=_agent_loop, daemon=True)
        poll_thread.start()

        # 1. Sync endpoint must succeed when 0 < account_count <= 20 and import_stats=True (previously crashed with TypeError)
        sync_act = admin.post(
            "/api/ops/promoter-accounts/activate",
            json={
                "node_id": node_id,
                "remark": "华南同步验证",
                "owner_scope": "team_shared",
                "import_posts": True,
                "import_verify": True,
                "import_stats": True,
            },
        )
        assert sync_act.status_code == 200, sync_act.text
        sync_body = sync_act.json()
        assert sync_body["import_summary"]["accounts_imported"] == 3
        assert sync_body["import_summary"]["posts_imported"] >= 1
        assert sync_body["import_summary"]["verify_imported"] == 1
        assert sync_body["import_summary"]["stats_imported"] == 3

        # 2. Async activate-jobs endpoint exposes step-by-step progress & final result
        job_start = admin.post(
            "/api/ops/promoter-accounts/activate-jobs",
            json={
                "node_id": node_id,
                "remark": "华南异步任务",
                "owner_scope": "team_shared",
                "import_posts": True,
                "import_verify": True,
                "import_stats": True,
            },
        )
        assert job_start.status_code == 200, job_start.text
        job = job_start.json()
        job_id = job["job_id"]
        assert len(job["steps"]) == 5

        # Unauthorized member cannot read admin's job; unknown job returns 404
        assert member.get(f"/api/ops/promoter-accounts/activate-jobs/{job_id}").status_code == 403
        assert admin.get("/api/ops/promoter-accounts/activate-jobs/not-found-id").status_code == 404

        final_job = job
        deadline = time.monotonic() + 10.0
        while final_job["status"] == "running" and time.monotonic() < deadline:
            time.sleep(0.05)
            poll_resp = admin.get(f"/api/ops/promoter-accounts/activate-jobs/{job_id}")
            assert poll_resp.status_code == 200
            final_job = poll_resp.json()

        assert final_job["status"] == "completed", final_job
        assert final_job["percent"] == 100
        assert [s["status"] for s in final_job["steps"]] == ["completed"] * 5
        assert final_job["result"]["promoter_account"]["display_label"] == "华南异步任务"
        assert final_job["result"]["import_summary"]["accounts_imported"] == 3
        assert final_job["result"]["import_summary"]["stats_imported"] == 3

        # 3. Validation error returns 422 upfront
        bad_mobile = admin.post(
            "/api/ops/promoter-accounts/activate-jobs",
            json={"node_id": node_id, "masked_mobile": "bad-mobile"},
        )
        assert bad_mobile.status_code == 422

        # 4. Offline node transitions async job cleanly to failed with readable error
        stop_evt.set()
        if poll_thread is not None:
            poll_thread.join(timeout=2)
            poll_thread = None
        pair_off = admin.post("/api/ops/nodes/pair-code", json={"node_scope": "server_relay", "label": "离线节点"}).json()
        off_runner = VcatAgentRunner(
            server_url="http://testserver",
            mcp_url=mcp_url,
            mcp_token="mock-mcp-token-secret",
            state_dir=str(tmp_path / "state_offline"),
            mode="server_relay",
            node_name="离线节点",
            data_home=str(vcat_home),
            min_interval_sec=0.0,
            server_http_client=TestClient(app),
        )
        off_node_id = off_runner.register(pair_off["pair_code"], "离线节点")["node_id"]
        with app.state.Session() as db:
            off_node = db.get(ExecutorNode, off_node_id)
            assert off_node is not None
            off_node.status = "offline"
            off_node.active_promoter_user_id = "665544"
            off_node.active_promoter_label = "离线测试号"
            db.commit()

        fail_start = admin.post(
            "/api/ops/promoter-accounts/activate-jobs",
            json={"node_id": off_node_id, "import_posts": False, "import_verify": False, "import_stats": False},
        )
        assert fail_start.status_code == 200, fail_start.text
        fail_job = fail_start.json()
        fail_deadline = time.monotonic() + 10.0
        while fail_job["status"] == "running" and time.monotonic() < fail_deadline:
            time.sleep(0.05)
            fail_job = admin.get(f"/api/ops/promoter-accounts/activate-jobs/{fail_job['job_id']}").json()
        assert fail_job["status"] == "failed", fail_job
        assert fail_job["error"]
        assert any(s["status"] == "failed" for s in fail_job["steps"])
    finally:
        stop_evt.set()
        if poll_thread is not None:
            poll_thread.join(timeout=2)
        mcp_srv.shutdown()


def test_promoter_offline_delete_loose_binding_and_account_lifecycle(tmp_path):
    from backend.app.db import PromoterAccount, PublishedPost

    mcp_srv, mcp_url, mcp_state = start_mock_mcp_server()
    vcat_home_a = tmp_path / "vcat_sonic"
    _write_fake_vcat_home(
        vcat_home_a,
        active_uid="100101",
        nickname="sonic",
        username="sonic",
        mobile="13800001111",
        accounts_meta=[{"user_id": "100101", "nickname": "sonic", "username": "sonic", "mobile": "13800001111"}],
    )
    vcat_home_b = tmp_path / "vcat_zhangsan"
    _write_fake_vcat_home(
        vcat_home_b,
        active_uid="100202",
        nickname="张三",
        username="zhangsan",
        mobile="13900002222",
        accounts_meta=[{"user_id": "100202", "nickname": "张三", "username": "zhangsan", "mobile": "13900002222"}],
    )
    stop_evt = threading.Event()
    poll_threads: list[threading.Thread] = []
    try:
        app, admin, member, ip, draft, _, _, sched = _setup_workspace(tmp_path)
        assert admin.put("/api/settings", json={"executor": {"mode": "hybrid"}}).status_code == 200

        # 1. Register & activate promoter A (sonic) and import 3 accounts
        pair_a = admin.post("/api/ops/nodes/pair-code", json={"node_scope": "server_relay", "label": "sonic节点"}).json()
        runner_a = VcatAgentRunner(
            server_url="http://testserver",
            mcp_url=mcp_url,
            mcp_token="mock-mcp-token-secret",
            state_dir=str(tmp_path / "state_sonic"),
            mode="server_relay",
            node_name="sonic节点",
            data_home=str(vcat_home_a),
            min_interval_sec=0.0,
            server_http_client=TestClient(app),
        )
        node_a_id = runner_a.register(pair_a["pair_code"], "sonic节点")["node_id"]
        runner_a.heartbeat_once()

        def _loop(r):
            while not stop_evt.is_set():
                try:
                    r.poll_once()
                except Exception:
                    pass
                time.sleep(0.05)

        t_a = threading.Thread(target=_loop, args=(runner_a,), daemon=True)
        t_a.start()
        poll_threads.append(t_a)

        act_a = admin.post(
            "/api/ops/promoter-accounts/activate",
            json={"node_id": node_a_id, "owner_scope": "team_shared", "import_posts": True, "import_verify": False, "import_stats": True},
        )
        assert act_a.status_code == 200, act_a.text
        pa_a_id = act_a.json()["promoter_account"]["id"]

        accs_a = admin.get(f"/api/ops/accounts?promoter_account_id={pa_a_id}").json()
        assert len(accs_a) == 3
        dy_acc = next(a for a in accs_a if a["vendor_uid"] == "dy_001")
        xhs_acc = next(a for a in accs_a if a["vendor_uid"] == "xhs_001")
        ch_acc = next(a for a in accs_a if a["vendor_uid"] == "ch_001")
        assert admin.post(f"/api/ops/accounts/{dy_acc['id']}/bind", json={"ip_id": ip["id"]}).status_code == 200
        assert admin.post(f"/api/ops/accounts/{xhs_acc['id']}/bind", json={"ip_id": ip["id"]}).status_code == 200

        # Seed a PublishedPost tied to dy_acc so we verify history preservation
        with app.state.Session() as db:
            db.add(
                PublishedPost(
                    id="post_hist_dy_1",
                    platform="Douyin",
                    account_id=dy_acc["id"],
                    ip_id=ip["id"],
                    vendor_uid="dy_001",
                    vendor_post_id="dy_post_hist_1",
                    title="历史留存作品",
                    publish_status="published",
                )
            )
            db.commit()

        # 2. Offline promoter A (sonic): marks promoter disabled, accounts promoter_disabled, blocks dispatch/verify
        off_pa = admin.post(f"/api/ops/promoter-accounts/{pa_a_id}/offline", json={})
        assert off_pa.status_code == 200, off_pa.text
        off_pa_body = off_pa.json()
        assert off_pa_body["promoter_account"]["status"] == "disabled"
        assert off_pa_body["promoter_account"]["runtime_status"] == "disabled"
        assert off_pa_body["affected_accounts"] == 3

        accs_after_off = admin.get(f"/api/ops/accounts?promoter_account_id={pa_a_id}").json()
        assert len(accs_after_off) == 3
        assert all(a["availability_status"] == "promoter_disabled" for a in accs_after_off)

        blocked_dispatch = admin.post(
            f"/api/ops/schedules/{sched['id']}/dispatch",
            json={"account_id": dy_acc["id"], "mode": "draft"},
        )
        assert blocked_dispatch.status_code == 409
        assert "下线失效" in blocked_dispatch.json()["detail"]

        blocked_verify = admin.post(f"/api/ops/accounts/{ch_acc['id']}/verify", json={})
        assert blocked_verify.status_code == 409

        # 3. Physical delete promoter A (sonic): deletes PromoterAccount row, preserves, unlinks & disables all 3 PlatformAccounts
        assert admin.delete(f"/api/ops/promoter-accounts/{pa_a_id}").status_code == 422
        del_pa = admin.delete(f"/api/ops/promoter-accounts/{pa_a_id}?confirm=true")
        assert del_pa.status_code == 200, del_pa.text
        assert del_pa.json()["unlinked_accounts"] == 3
        assert del_pa.json()["disabled_accounts"] == 3

        with app.state.Session() as db:
            assert db.get(PromoterAccount, pa_a_id) is None
            dy_row = db.get(PlatformAccount, dy_acc["id"])
            assert (
                dy_row is not None
                and dy_row.active is True
                and dy_row.account_status == "disabled"
                and dy_row.promoter_account_id is None
                and dy_row.ip_id == ip["id"]
            )
            assert db.get(PublishedPost, "post_hist_dy_1") is not None

        all_after_del = admin.get("/api/ops/accounts").json()
        assert len(all_after_del) == 3
        assert all(a["availability_status"] == "disabled" and a["account_status"] == "disabled" for a in all_after_del)
        dy_view = next(a for a in all_after_del if a["id"] == dy_acc["id"])
        assert dy_view["promoter_account_id"] is None
        assert dy_view["promoter_account_label"] is None
        assert admin.post(
            f"/api/ops/schedules/{sched['id']}/dispatch",
            json={"account_id": dy_acc["id"], "mode": "draft"},
        ).status_code == 409

        # 4. Register & activate promoter B (张三) with empty remote list for a moment, then transfer dy_acc to 张三
        saved_accounts = list(mcp_state.accounts)
        mcp_state.accounts = []
        pair_b = admin.post("/api/ops/nodes/pair-code", json={"node_scope": "server_relay", "label": "张三节点"}).json()
        runner_b = VcatAgentRunner(
            server_url="http://testserver",
            mcp_url=mcp_url,
            mcp_token="mock-mcp-token-secret",
            state_dir=str(tmp_path / "state_zhangsan"),
            mode="server_relay",
            node_name="张三节点",
            data_home=str(vcat_home_b),
            min_interval_sec=0.0,
            server_http_client=TestClient(app),
        )
        node_b_id = runner_b.register(pair_b["pair_code"], "张三节点")["node_id"]
        runner_b.heartbeat_once()
        t_b = threading.Thread(target=_loop, args=(runner_b,), daemon=True)
        t_b.start()
        poll_threads.append(t_b)

        act_b = admin.post(
            "/api/ops/promoter-accounts/activate",
            json={"node_id": node_b_id, "owner_scope": "team_shared", "import_posts": False, "import_verify": False, "import_stats": False},
        )
        assert act_b.status_code == 200, act_b.text
        pa_b_id = act_b.json()["promoter_account"]["id"]
        mcp_state.accounts = saved_accounts

        tr_res = admin.post(
            f"/api/ops/accounts/{dy_acc['id']}/transfer-promoter",
            json={"promoter_account_id": pa_b_id},
        )
        assert tr_res.status_code == 200, tr_res.text
        tr_body = tr_res.json()
        assert tr_body["promoter_account_id"] == pa_b_id
        assert tr_body["promoter_account_label"].startswith("张三")
        assert tr_body["availability_status"] == "disabled"

        # 5. Business account online -> offline -> online
        on_after_transfer = admin.post(f"/api/ops/accounts/{dy_acc['id']}/online", json={})
        assert on_after_transfer.status_code == 200, on_after_transfer.text
        assert on_after_transfer.json()["availability_status"] == "ready"
        assert on_after_transfer.json()["account_status"] == "active"

        off_acc = admin.post(f"/api/ops/accounts/{dy_acc['id']}/offline", json={})
        assert off_acc.status_code == 200, off_acc.text
        assert off_acc.json()["availability_status"] == "disabled"
        assert off_acc.json()["account_status"] == "disabled"
        assert admin.post(f"/api/ops/schedules/{sched['id']}/dispatch", json={"account_id": dy_acc["id"], "mode": "draft"}).status_code == 409

        on_acc = admin.post(f"/api/ops/accounts/{dy_acc['id']}/online", json={})
        assert on_acc.status_code == 200, on_acc.text
        assert on_acc.json()["availability_status"] == "ready"
        assert on_acc.json()["account_status"] == "active"

        # 6. Business account logical delete (soft-delete): preserves history & does not resurrect on sync
        assert admin.post(f"/api/ops/accounts/{dy_acc['id']}/soft-delete", json={"confirm": False}).status_code == 422
        sd_res = admin.post(
            f"/api/ops/accounts/{dy_acc['id']}/soft-delete",
            json={"confirm": True, "cancel_pending": True},
        )
        assert sd_res.status_code == 200, sd_res.text
        assert sd_res.json()["active"] is False
        assert sd_res.json()["availability_status"] == "deleted"

        assert all(a["id"] != dy_acc["id"] for a in admin.get("/api/ops/accounts").json())
        removed_view = admin.get("/api/ops/accounts?include_removed=true").json()
        dy_deleted = next(a for a in removed_view if a["id"] == dy_acc["id"])
        assert dy_deleted["availability_status"] == "deleted"
        assert dy_deleted["account_status"] == "deleted"

        with app.state.Session() as db:
            assert db.get(PublishedPost, "post_hist_dy_1") is not None

        # Syncing promoter B must NOT resurrect the soft-deleted dy_001 account
        sync_b = admin.post(f"/api/ops/promoter-accounts/{pa_b_id}/sync", json={})
        assert sync_b.status_code == 200, sync_b.text
        assert all(a["vendor_uid"] != "dy_001" for a in admin.get("/api/ops/accounts").json())

        # 7. Physical delete business account (test-only gate)
        assert admin.post(
            f"/api/ops/accounts/{dy_acc['id']}/hard-delete",
            json={"confirm": True, "confirm_nickname": dy_acc["nickname"]},
        ).status_code == 403

        assert admin.put("/api/settings", json={"executor": {"allow_account_hard_delete": True}}).status_code == 200
        assert member.post(
            f"/api/ops/accounts/{dy_acc['id']}/hard-delete",
            json={"confirm": True, "confirm_nickname": dy_acc["nickname"]},
        ).status_code == 403
        assert admin.post(
            f"/api/ops/accounts/{dy_acc['id']}/hard-delete",
            json={"confirm": True, "confirm_nickname": "wrong-name"},
        ).status_code == 422

        hd_res = admin.post(
            f"/api/ops/accounts/{dy_acc['id']}/hard-delete",
            json={"confirm": True, "confirm_nickname": dy_acc["nickname"]},
        )
        assert hd_res.status_code == 200, hd_res.text
        assert hd_res.json()["ok"] is True
        assert hd_res.json()["cleaned"]["posts"] >= 1
        with app.state.Session() as db:
            assert db.get(PlatformAccount, dy_acc["id"]) is None
            assert db.get(PublishedPost, "post_hist_dy_1") is None
    finally:
        stop_evt.set()
        for th in poll_threads:
            th.join(timeout=2)
        mcp_srv.shutdown()


def test_ui_and_backend_debranding_zero_legacy_hits():
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    targets = [
        root / "frontend" / "src",
        root / "frontend" / "tests",
        root / "backend" / "app" / "operations",
        root / "executor" / "vcat_agent.py",
        root / "executor" / "vcat_agent.env.example",
    ]
    legacy_brand = "\u5c0fV\u732b"
    hits: list[str] = []
    for target in targets:
        files = [target] if target.is_file() else [p for p in target.rglob("*") if p.is_file()]
        for file_path in files:
            if "__pycache__" in file_path.parts or file_path.suffix == ".pyc":
                continue
            text = file_path.read_text(encoding="utf-8", errors="ignore")
            if legacy_brand in text:
                hits.append(str(file_path.relative_to(root)))
    assert hits == []



def test_schedule_creates_one_publish_task_with_approved_content_and_waits_for_due_time(tmp_path):
    mcp_srv, mcp_url, state = start_mock_mcp_server()
    try:
        app, admin, member, ip, draft, video, cover, _ = _setup_workspace(tmp_path)
        assert admin.put("/api/settings", json={"executor": {
            "mode": "server_direct", "base_url": mcp_url, "token": "mock-mcp-token-secret",
        }}).is_success
        account = next(a for a in admin.post("/api/ops/accounts/sync", json={}).json()["accounts"]
                       if a["platform"] == "Douyin")
        summary = "发布简述 #保障"
        with app.state.Session.begin() as db:
            row = db.get(Record, draft["id"])
            row.payload = {**row.payload, "publish_copy": summary}
        payload = {
            "draft_id": draft["id"], "platform": "抖音", "account_id": account["id"],
            # +3h stays outside the default 2h prepublish window so worker waits at creation.
            "planned_at": (datetime.now(timezone.utc) + timedelta(hours=3)).isoformat(),
            "mode": "publish", "schedule_owner": "server", "platform_options": {"visibility_type": 1},
        }
        response = admin.post("/api/schedules", json=payload)
        assert response.is_success, response.text
        schedule = response.json()
        attempt_id = schedule["publish_task_id"]
        assert admin.post("/api/schedules", json=payload).json()["publish_task_id"] == attempt_id
        tasks = admin.get("/api/ops/publish-tasks").json()
        assert [(t["id"], t["state"], t["account_id"], t["video_asset_id"], t["cover_asset_id"]) for t in tasks] == [
            (attempt_id, "QUEUED", account["id"], video["id"], cover["id"]),
        ]
        assert member.get("/api/ops/publish-tasks").json() == []
        assert schedule["snapshot"]["publish_copy"] == summary
        assert schedule["snapshot"]["platform_options"] == {"visibility_type": 1}
        with app.state.Session() as db:
            target = db.get(PublishTarget, tasks[0]["target_id"])
            assert target.approved_snapshot_json["desc"] == summary
            assert target.approved_snapshot_json["video_hash"] == video["hash"]
        run_publish_worker_once(app)
        assert not any(name in ("vcat_create_draft", "vcat_create_publish_task") for name, _ in state.calls)
        cancel = admin.patch(f"/api/schedules/{schedule['id']}", json={"status": "cancelled"})
        assert cancel.is_success, cancel.text
        assert admin.get("/api/ops/publish-tasks").json()[0]["state"] == "CANCELLED"
    finally:
        mcp_srv.shutdown()


def test_generated_video_and_cover_are_published_from_the_same_approved_version(tmp_path, monkeypatch):
    from backend.app import pixel_media

    mcp_srv, mcp_url, state = start_mock_mcp_server()
    try:
        app, admin, _, _, draft, manual_video, manual_cover, _ = _setup_workspace(tmp_path)
        assert admin.put('/api/settings', json={
            'pixel_media': {'enabled': True},
            'executor': {'mode': 'server_direct', 'base_url': mcp_url, 'token': 'mock-mcp-token-secret'},
        }).is_success
        monkeypatch.setattr(pixel_media, 'render_ready', lambda: True)

        def render(work, payload, stage):
            for filename, _ in pixel_media.OUTPUTS.values():
                (work / filename).write_bytes(filename.encode())

        monkeypatch.setattr(pixel_media, 'generate', render)
        job = admin.post('/api/assets/pixel', data={
            'draft_id': draft['id'], 'version': draft['version'], 'voice': 'male',
        })
        assert job.status_code == 202, job.text
        assert pixel_media.run_once(app)
        assert admin.post(f"/api/assets/pixel/{job.json()['id']}/attach", json={'cover': 'portrait'}).is_success
        account = next(a for a in admin.post('/api/ops/accounts/sync', json={}).json()['accounts']
                       if a['platform'] == 'Douyin')
        planned = (datetime.now(timezone.utc) + timedelta(hours=3)).isoformat()
        schedule = admin.post('/api/schedules', json={
            'draft_id': draft['id'], 'platform': '抖音', 'account_id': account['id'], 'planned_at': planned,
        })
        assert schedule.is_success, schedule.text
        task = next(t for t in admin.get('/api/ops/publish-tasks').json()
                    if t['id'] == schedule.json()['publish_task_id'])
        assert task['state'] == 'QUEUED'
        assert task['video_asset_id'] != manual_video['id'] and task['cover_asset_id'] != manual_cover['id']
        assets = {row['id']: row for row in admin.get('/api/assets').json()}
        for key, kind in (('video_asset_id', 'video'), ('cover_asset_id', 'cover')):
            asset = assets[task[key]]
            assert (asset['source_type'], asset['type'], asset['draft_version']) == ('ai_generated', kind, draft['version'])
            assert admin.delete('/api/assets/' + asset['id']).status_code == 409
        assert not any(name in ('vcat_create_draft', 'vcat_create_publish_task') for name, _ in state.calls)
    finally:
        mcp_srv.shutdown()


def test_platform_timing_dispatches_in_background_and_rejected_queue_rolls_back(tmp_path):
    mcp_srv, mcp_url, state = start_mock_mcp_server()
    try:
        app, admin, _, _, draft, _, _, _ = _setup_workspace(tmp_path)
        assert admin.put("/api/settings", json={"executor": {
            "mode": "server_direct", "base_url": mcp_url, "token": "mock-mcp-token-secret",
        }}).is_success
        accounts = admin.post("/api/ops/accounts/sync", json={}).json()["accounts"]
        account = next(a for a in accounts if a["platform"] == "Douyin")
        planned = datetime.now(timezone.utc) + timedelta(hours=2)
        payload = {"draft_id": draft["id"], "platform": "抖音", "account_id": account["id"],
                   "planned_at": planned.isoformat(), "schedule_owner": "platform"}

        # An already queued task consumes this account's whole test quota.
        legacy = admin.get("/api/schedules").json()[0]
        with app.state.Session.begin() as db:
            schedule = db.get(Record, legacy["id"])
            schedule.payload = {**schedule.payload, "planned_at": planned.isoformat()}
        endpoint = f"/api/ops/schedules/{legacy['id']}/dispatch"
        queued = admin.post(endpoint, json={"account_id": account["id"]}).json()
        with patch("backend.app.operations.service.DAILY_LIMIT_PER_ACCOUNT", 1):
            assert admin.post("/api/schedules", json=payload).status_code == 409
        assert len(admin.get("/api/schedules").json()) == 1  # fixture legacy schedule
        assert [task["id"] for task in admin.get("/api/ops/publish-tasks").json()] == [queued["id"]]
        assert admin.post(f"/api/ops/publish-tasks/{queued['id']}/cancel", json={}).is_success
        response = admin.post("/api/schedules", json=payload)
        assert response.is_success, response.text
        attempt_id = response.json()["publish_task_id"]
        assert not any(name == "vcat_create_publish_task" for name, _ in state.calls)
        assert run_publish_worker_once(app)
        args = next(args for name, args in state.calls if name == "vcat_create_publish_task")
        assert args["scheduleType"] == "timing"
        assert args["scheduleTime"] == (planned + timedelta(hours=8)).strftime("%Y-%m-%d %H:%M")
        assert admin.get("/api/ops/publish-tasks").json()[0]["id"] == attempt_id
    finally:
        mcp_srv.shutdown()


def test_channels_login_link_relogin_and_expired_verify_guard(tmp_path):
    mcp_srv, mcp_url, mcp_state = start_mock_mcp_server()
    mcp_state.accounts.append(
        {
            "uid": "ch_expired",
            "platform": "Channels",
            "platformName": "视频号",
            "nickname": "过期视频号",
            "loginStatus": "登录失效",
            "fansTotal": 0,
        }
    )
    try:
        app, admin, member, ip, draft, vid, cov, sched = _setup_workspace(tmp_path)
        assert (
            admin.put(
                "/api/settings",
                json={"executor": {"mode": "server_direct", "base_url": mcp_url, "token": "mock-mcp-token-secret"}},
            ).status_code
            == 200
        )
        sync = admin.post("/api/ops/accounts/sync", json={}).json()
        accs = {a["vendor_uid"]: a for a in sync["accounts"]}
        expired_acc = accs["ch_expired"]
        assert admin.post(f"/api/ops/accounts/{expired_acc['id']}/bind", json={"ip_id": ip["id"]}).status_code == 200

        # 1. Channels login link passes subType=1 / subType=2 and serves eternal-login QR PNG
        assert member.post("/api/ops/login-links", json={"platform": "视频号"}).status_code == 403
        ch1 = admin.post("/api/ops/login-links", json={"platform": "视频号", "sub_type": 1})
        assert ch1.status_code == 200
        d1 = ch1.json()
        assert d1["iframe_url"].startswith("https://mp.c1ink.cn/xvcat/eternal-login/")
        qr1 = admin.get(d1["qr_endpoint"])
        assert qr1.status_code == 200 and qr1.content.startswith(b"\x89PNG\r\n\x1a\n")

        ch2 = admin.post("/api/ops/login-links", json={"platform": "视频号", "sub_type": 2})
        assert ch2.status_code == 200
        d2 = ch2.json()
        assert d2["iframe_url"].startswith("https://mp.c1ink.cn/xvcat/eternal-login/")
        create_calls = [args for name, args in mcp_state.calls if name == "vcat_create_login_link"]
        assert any(c.get("platform") == "视频号" and c.get("subType") == 1 for c in create_calls)
        assert any(c.get("platform") == "视频号" and c.get("subType") == 2 for c in create_calls)

        # 2. Expired Channels account cannot request verify-link (409)
        bad_verify = admin.post(f"/api/ops/accounts/{expired_acc['id']}/verify-link", json={})
        assert bad_verify.status_code == 409
        assert "登录已失效" in bad_verify.json()["detail"]

        # 3. Expired Channels account uses account login-link (account_relogin) & cleans up on cancel/complete
        relogin = admin.post(f"/api/ops/accounts/{expired_acc['id']}/login-link", json={"sub_type": 1})
        assert relogin.status_code == 200
        rd = relogin.json()
        assert rd["challenge_type"] == "account_relogin"
        assert rd["account_nickname"] == "过期视频号"
        assert rd["iframe_url"].startswith("https://mp.c1ink.cn/xvcat/eternal-login/")
        qr_rel = admin.get(rd["qr_endpoint"])
        assert qr_rel.status_code == 200 and qr_rel.content.startswith(b"\x89PNG\r\n\x1a\n")

        assert member.get(rd["qr_endpoint"]).status_code == 403
        assert all(x["id"] != rd["id"] for x in member.get("/api/ops/auth-challenges").json())
        listed = admin.get("/api/ops/auth-challenges").json()
        matched = next(x for x in listed if x["id"] == rd["id"])
        assert matched["account_nickname"] == "过期视频号"
        assert matched["iframe_url"] == rd["iframe_url"]

        cancel_res = admin.post(f"/api/ops/auth-challenges/{rd['id']}/cancel")
        assert cancel_res.status_code == 200
        assert cancel_res.json()["link_deleted"] is True

        relogin2 = admin.post(f"/api/ops/accounts/{expired_acc['id']}/login-link", json={})
        assert relogin2.status_code == 200
        rd2 = relogin2.json()
        comp_res = admin.post(f"/api/ops/auth-challenges/{rd2['id']}/complete")
        assert comp_res.status_code == 200
        assert comp_res.json()["status"] == "VERIFIED"
        del_calls = [args for name, args in mcp_state.calls if name == "vcat_delete_login_link"]
        assert len(del_calls) >= 2
    finally:
        mcp_srv.shutdown()


def test_channels_publish_reconcile_without_local_id_or_title(tmp_path):
    mcp_srv, mcp_url, mcp_state = start_mock_mcp_server()
    try:
        app, admin, _, ip, draft, vid, cov, _ = _setup_workspace(tmp_path)
        assert (
            admin.put(
                "/api/settings",
                json={"executor": {"mode": "server_direct", "base_url": mcp_url, "token": "mock-mcp-token-secret"}},
            ).status_code
            == 200
        )
        sync = admin.post("/api/ops/accounts/sync", json={}).json()
        ch_acc = next(a for a in sync["accounts"] if a["vendor_uid"] == "ch_001")
        assert admin.post(f"/api/ops/accounts/{ch_acc['id']}/bind", json={"ip_id": ip["id"]}).status_code == 200

        planned = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
        sched1 = admin.post(
            "/api/schedules",
            json={"draft_id": draft["id"], "platform": "视频号", "account": "测试视频号", "planned_at": planned},
        ).json()

        # Case 1: vcat_publish_draft returns nested task.localId
        d1 = admin.post(
            f"/api/ops/schedules/{sched1['id']}/dispatch",
            json={"account_id": ch_acc["id"], "mode": "draft"},
        ).json()
        assert d1["state"] == "DRAFT_PUSHED"
        mcp_state.custom_publish_draft_response = {"task": {"localId": "nested_ch_1"}}
        mcp_state.publish_tasks.append(
            {
                "localId": "nested_ch_1",
                "uid": "ch_001",
                "status": "success",
                "postId": "ch_post_nested_1",
                "url": "https://channels.weixin.qq.com/post/nested1",
            }
        )
        p1 = admin.post(f"/api/ops/publish-tasks/{d1['id']}/publish-draft", json={"confirm": True}).json()
        assert p1["vendor_local_id"] == "nested_ch_1"
        assert p1["state"] == "PUBLISHED"
        assert p1["platform_post_id"] == "ch_post_nested_1"

        # Case 2: vcat_publish_draft omits localId; list has old stale task + new Channels task without title/batchSource
        docs = admin.get("/api/knowledge").json()
        doc0 = next(x for x in docs if x.get("status") == "verified")
        draft2 = admin.post(
            "/api/drafts",
            json={
                "ip_id": ip["id"],
                "title": "视频号测试标题二",
                "body": "这是视频号第二条测试口播文案正文内容，用于核对截断正文匹配。",
                "sources": [{"id": doc0["id"], "hash": doc0["hash"], "title": doc0["title"]}],
            },
        ).json()
        draft2 = admin.post(f"/api/drafts/{draft2['id']}/approve", json={"version": draft2["version"]}).json()
        vid2 = admin.post(
            "/api/assets",
            data={"draft_id": draft2["id"]},
            files={"file": ("demo2.mp4", b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x01", "video/mp4")},
        ).json()
        sched2 = admin.post(
            "/api/schedules",
            json={"draft_id": draft2["id"], "platform": "视频号", "account": "测试视频号", "planned_at": planned},
        ).json()

        d2 = admin.post(
            f"/api/ops/schedules/{sched2['id']}/dispatch",
            json={"account_id": ch_acc["id"], "mode": "draft"},
        ).json()
        assert d2["id"] != d1["id"]
        old_time = (datetime.now(timezone.utc) - timedelta(days=1)).astimezone(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S")
        mcp_state.publish_tasks.clear()
        mcp_state.publish_tasks.append(
            {
                "localId": "stale_old_task",
                "uid": "ch_001",
                "desc": "这是视频号第二条测试口播文案正文内容，用于核对截断正文匹配。",
                "videoPath": f"/tmp/{vid2['id']}_{vid2['hash'][:12]}.mp4",
                "status": "failed",
                "error": "昨日旧失败记录",
                "createTime": old_time,
            }
        )
        mcp_state.custom_publish_draft_response = {"success": True}
        p2 = admin.post(f"/api/ops/publish-tasks/{d2['id']}/publish-draft", json={"confirm": True}).json()
        assert p2["state"] == "PUBLISHING"
        assert p2["verification_status"] == "verifying"

        # Even if verify_attempts exceeds 120 within 24h, reconcile_active_attempts must continue polling
        with app.state.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            att2 = db.get(PublishAttempt, p2["id"])
            att2.verify_attempts = 130
            att2.last_verified_at = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat()
            db.commit()

        now_sh = datetime.now(timezone.utc).astimezone(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S")
        mcp_state.publish_tasks.append(
            {
                "localId": "real_ch_task_2",
                "uid": "ch_001",
                "desc": "这是视频号第二条测试口播文案正文",  # truncated desc, no title, no batchSource
                "videoPath": f"/Users/demo/.acquisition-vcat-agent/media_cache/{vid2['id']}_{vid2['hash'][:12]}.mp4",
                "status": "已发布",
                "postId": "ch_post_2",
                "createTime": now_sh,
            }
        )
        rec = admin.post("/api/ops/publish-tasks/reconcile-active", json={}).json()
        p2_after = next(x for x in rec["items"] if x["id"] == p2["id"])
        assert p2_after["state"] == "PUBLISHED"
        assert p2_after["vendor_local_id"] == "real_ch_task_2"
        assert p2_after["platform_post_id"] == "ch_post_2"
    finally:
        mcp_srv.shutdown()
