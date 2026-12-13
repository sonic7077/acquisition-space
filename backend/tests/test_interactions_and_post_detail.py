"""Tests for fetch-recent interactions (days 7/30/90, limit 5/10/50/100) and OpsPost detail/daily/comments endpoints."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
from pathlib import Path
import sys
from typing import Any

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.db import (
    ExecutorNode,
    MetricSnapshot,
    PlatformAccount,
    PublishAttempt,
    PublishEvent,
    PublishTarget,
    PublishedPost,
    now,
)
from backend.app.main import create_app
from backend.app.operations.transport import VcatActionResult


def _login(client: TestClient, username: str, password: str) -> dict[str, Any]:
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return r.json()


def _seed_env(app, owner_id: str):
    node_id = "node-pd-1"
    acc_id = "acc-xhs-1"
    with app.state.Session.begin() as db:
        db.add(
            ExecutorNode(
                id=node_id,
                name="测试本机",
                node_scope="client_local",
                owner_user_id=owner_id,
                transport_mode="agent_relay",
                secret_hash=hashlib.sha256(b"secret").hexdigest(),
                status="online",
                vcat_version="3.1.0",
                last_heartbeat_at=now(),
                capabilities_json={"agent_version": "3.3.0", "mcp_ready": True},
            )
        )
        db.add(
            PlatformAccount(
                id=acc_id,
                node_id=node_id,
                owner_user_id=owner_id,
                vendor_uid="uid_xhs_1",
                platform="XiaoHongShu",
                platform_name="小红书",
                nickname="小刺猬先生",
                source="local_agent",
                login_status="登录有效",
                account_status="active",
                active=True,
            )
        )
    return node_id, acc_id


def test_fetch_recent_interactions_validation_and_slicing(tmp_path, monkeypatch):
    app = create_app(data_dir=tmp_path)
    with TestClient(app) as client:
        me = _login(client, "admin", "admin")
        _node_id, acc_id = _seed_env(app, me["id"])

        # Reject invalid days / limit
        r_bad_days = client.post(
            "/api/ops/interactions/fetch-recent",
            json={"account_id": acc_id, "scope": "both", "days": 15, "limit": 10},
        )
        assert r_bad_days.status_code == 422
        r_bad_limit = client.post(
            "/api/ops/interactions/fetch-recent",
            json={"account_id": acc_id, "scope": "both", "days": 30, "limit": 25},
        )
        assert r_bad_limit.status_code == 422

        tz_bj = timezone(timedelta(hours=8))
        base_dt = datetime.now(tz_bj)
        calls: list[tuple[str, dict[str, Any]]] = []

        def fake_mcp(self, *, actor, node_id, account_id, action_type, tool_name, arguments, requires_rate_limit=True):
            calls.append((tool_name, dict(arguments)))
            if tool_name == "vcat_list_comments":
                rows = [
                    {
                        "commentId": f"c{i}",
                        "uid": "uid_xhs_1",
                        "nickname": f"用户{i}",
                        "content": f"评论正文 {i}",
                        "replied": i % 2 == 0,
                        "isAuthor": i == 1,
                        "likeCount": i,
                        "createTime": (base_dt - timedelta(hours=i)).strftime("%Y-%m-%d %H:%M:%S"),
                    }
                    for i in range(1, 12)
                ]
                return None, VcatActionResult(action_id="act-test", ok=True, status="SUCCEEDED", payload={"list": rows, "total": len(rows)})
            if tool_name == "vcat_list_message_sessions":
                rows = [
                    {
                        "sessionId": f"s{i}",
                        "uid": "uid_xhs_1",
                        "peerNickname": f"私信联系人{i}",
                        "lastMessage": f"私信消息 {i}",
                        "unreadCount": 1 if i == 1 else 0,
                        "lastSelfSend": False,
                        "lastTime": (base_dt - timedelta(hours=i)).strftime("%Y-%m-%d %H:%M:%S"),
                    }
                    for i in range(1, 9)
                ]
                return None, VcatActionResult(action_id="act-test", ok=True, status="SUCCEEDED", payload={"list": rows, "total": len(rows)})
            return None, VcatActionResult(action_id="act-test", ok=True, status="SUCCEEDED", payload={"list": []})

        monkeypatch.setattr(app.state.ops_service.__class__, "_execute_mcp", fake_mcp)

        res = client.post(
            "/api/ops/interactions/fetch-recent",
            json={"account_id": acc_id, "scope": "both", "days": 90, "limit": 5, "include_author": True},
        )
        assert res.status_code == 200, res.text
        data = res.json()
        assert data["days"] == 90
        assert data["limit"] == 5
        assert data["include_author"] is True
        assert len(data["date_range"]) == 2
        assert len(data["comments"]["list"]) == 5
        assert data["comments"]["list"][0]["commentId"] == "c1"
        assert data["comments"]["list"][0]["isAuthor"] is True
        assert len(data["sessions"]["list"]) == 5
        assert data["diagnostic_notice"] == ""

        # Verify pageSize=5 and includeAuthor=True were forwarded to Xiaovmao
        c_call = next(args for name, args in calls if name == "vcat_list_comments")
        assert c_call["pageSize"] == 5
        assert c_call["includeAuthor"] is True
        m_call = next(args for name, args in calls if name == "vcat_list_message_sessions")
        assert m_call["pageSize"] == 5


def test_fetch_recent_interactions_empty_diagnostic_checks_posts(tmp_path, monkeypatch):
    app = create_app(data_dir=tmp_path)
    with TestClient(app) as client:
        me = _login(client, "admin", "admin")
        _node_id, acc_id = _seed_env(app, me["id"])

        def fake_mcp(self, *, actor, node_id, account_id, action_type, tool_name, arguments, requires_rate_limit=True):
            if tool_name in ("vcat_list_comments", "vcat_list_message_sessions"):
                return None, VcatActionResult(action_id="act-test", ok=True, status="SUCCEEDED", payload={"list": [], "total": 0})
            if tool_name == "vcat_list_posts":
                return None, VcatActionResult(
                    action_id="act-test",
                    ok=True,
                    status="SUCCEEDED",
                    payload={"list": [{"postId": "p1", "comment": 13}, {"postId": "p2", "comment": 5}]},
                )
            return None, VcatActionResult(action_id="act-test", ok=True, status="SUCCEEDED", payload={"list": []})

        monkeypatch.setattr(app.state.ops_service.__class__, "_execute_mcp", fake_mcp)

        res = client.post(
            "/api/ops/interactions/fetch-recent",
            json={"account_id": acc_id, "scope": "comments", "days": 30, "limit": 10},
        )
        assert res.status_code == 200, res.text
        data = res.json()
        assert data["comments"]["list"] == []
        assert data["sessions"] is None
        assert "18 条评论" in data["diagnostic_notice"]
        assert "2 条作品" in data["diagnostic_notice"]
        assert "本机发布端客户端" in data["diagnostic_notice"]


def test_post_detail_managed_task_and_daily_and_comments(tmp_path, monkeypatch):
    app = create_app(data_dir=tmp_path)
    with TestClient(app) as client:
        me = _login(client, "admin", "admin")
        node_id, acc_id = _seed_env(app, me["id"])

        post_id = "post-managed-1"
        target_id = "target-managed-1"
        tz_bj = timezone(timedelta(hours=8))
        pub_dt = datetime.now(tz_bj) - timedelta(days=20)
        pub_str = pub_dt.strftime("%Y-%m-%d %H:%M:%S")

        with app.state.Session.begin() as db:
            db.add(
                PublishTarget(
                    id=target_id,
                    schedule_id="sched-1",
                    draft_id="draft-1",
                    draft_version=1,
                    account_id=acc_id,
                    platform="XiaoHongShu",
                    content_type="pics",
                    schedule_owner="server",
                    approved_snapshot_json={"title": "招聘信息", "desc": "岗位详情说明"},
                    snapshot_hash="hash1",
                    planned_at_utc=pub_dt.astimezone(timezone.utc).isoformat(),
                    execution_mode="publish",
                    schedule_mode="auto_publish",
                    published_at_utc=pub_dt.astimezone(timezone.utc).isoformat(),
                    status="PUBLISHED",
                    created_by=me["id"],
                )
            )
            db.add(
                PublishAttempt(
                    id="att-1",
                    target_id=target_id,
                    attempt_no=1,
                    idempotency_key="idem-1",
                    state="PUBLISHED",
                    node_id=node_id,
                    node_name_snapshot="测试本机",
                    vendor_local_id="vcat-task-99",
                    platform_post_id="6afec3cb000000002500803f",
                    evidence_url="https://www.xiaohongshu.com/explore/6afec3cb000000002500803f",
                    verification_status="verified",
                    verification_detail="已核验线上发布成功",
                )
            )
            db.add(
                PublishEvent(
                    id="ev-1",
                    schedule_id="sched-1",
                    target_id=target_id,
                    attempt_id="att-1",
                    event_type="PUBLISH_SUCCEEDED",
                    status_after="published",
                    actor="system:publish-service",
                    detail_json={"note": "ok"},
                )
            )
            db.add(
                PublishedPost(
                    id=post_id,
                    platform="XiaoHongShu",
                    account_id=acc_id,
                    vendor_uid="uid_xhs_1",
                    vendor_post_id="6afec3cb000000002500803f",
                    # Leave target_id empty intentionally to test PublishAttempt.platform_post_id fallback!
                    target_id=None,
                    title="招聘信息",
                    url="https://www.xiaohongshu.com/explore/6afec3cb000000002500803f?xsec_token=abc",
                    publish_status="published",
                    post_time_utc=pub_str,
                )
            )
            db.add(
                MetricSnapshot(
                    id="snap-1",
                    subject_type="post",
                    subject_id=post_id,
                    observed_date=datetime.now(tz_bj).date().isoformat(),
                    metric_type="cumulative",
                    views=397,
                    likes=1,
                    comments=13,
                    favorites=1,
                    forwards=9,
                    fans_add=2,
                )
            )

        def fake_mcp(self, *, actor, node_id, account_id, action_type, tool_name, arguments, requires_rate_limit=True):
            if tool_name == "vcat_get_post":
                return None, VcatActionResult(
                    action_id="act-test",
                    ok=True,
                    status="SUCCEEDED",
                    payload={
                        "postId": "6afec3cb000000002500803f",
                        "title": "招聘信息",
                        "desc": "实时拉取的正文描述",
                        "cover": "https://cdn.example.com/cover.jpg",
                        "postType": "图文",
                        "statusText": "已发布",
                        "show": 2499,
                        "view": 397,
                        "like": 1,
                        "comment": 13,
                        "favorite": 1,
                        "forward": 9,
                        "fansAdd": 2,
                        "fullView": -1,  # sentinel -1 must be cleaned to None!
                        "viewTime": 17,
                    },
                )
            if tool_name == "vcat_get_post_daily":
                return None, VcatActionResult(
                    action_id="act-test",
                    ok=True,
                    status="SUCCEEDED",
                    payload={
                        "dateRange": [arguments.get("startDate"), arguments.get("endDate")],
                        "daily": [
                            {"date": "2026-11-19", "view": 132, "like": 0, "comment": 9, "favorite": 1, "forward": 1, "fansAdd": 1},
                            {"date": "2026-11-20", "view": 107, "like": 1, "comment": 1, "favorite": -1, "forward": 5, "fansAdd": 1},
                        ],
                    },
                )
            if tool_name == "vcat_list_comments":
                return None, VcatActionResult(
                    action_id="act-test",
                    ok=True,
                    status="SUCCEEDED",
                    payload={
                        "list": [
                            {
                                "commentId": "cm-match-1",
                                "postId": "6afec3cb000000002500803f",
                                "nickname": "求职者A",
                                "content": "请问这个岗位包住宿吗？",
                                "likeCount": 3,
                                "replied": False,
                                "createTime": (datetime.now(tz_bj) - timedelta(days=2)).strftime("%Y-%m-%d %H:%M:%S"),
                            },
                            {
                                "commentId": "cm-match-url",
                                "postUrl": "https://www.xiaohongshu.com/explore/6afec3cb000000002500803f?xsec_token=different",
                                "nickname": "小刺猬先生",
                                "content": "包住宿的，私信发您地址",
                                "isAuthor": True,
                                "likeCount": 1,
                                "replied": True,
                                "createTime": (datetime.now(tz_bj) - timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S"),
                            },
                            {
                                "commentId": "cm-other-post",
                                "postId": "other_post_999",
                                "nickname": "无关路人",
                                "content": "这条属于其他作品，不能混进来",
                                "createTime": (datetime.now(tz_bj) - timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S"),
                            },
                        ]
                    },
                )
            return None, VcatActionResult(action_id="act-test", ok=True, status="SUCCEEDED", payload={"list": []})

        monkeypatch.setattr(app.state.ops_service.__class__, "_execute_mcp", fake_mcp)

        # 1) Post detail merges vcat_get_post, cleans -1, and resolves managed publish task via platform_post_id
        det_r = client.get(f"/api/ops/posts/{post_id}/detail")
        assert det_r.status_code == 200, det_r.text
        det = det_r.json()
        assert det["post"]["show"] == 2499
        assert det["post"]["views"] == 397
        assert det["post"]["comments"] == 13
        assert det["post"]["full_view_rate"] is None
        assert det["post"]["avg_view_sec"] == 17
        assert det["post"]["cover_url"] == "https://cdn.example.com/cover.jpg"
        assert det["publish_task"]["source"] == "managed_task"
        assert det["publish_task"]["target_id"] == target_id
        assert len(det["publish_task"]["attempts"]) == 1
        assert det["publish_task"]["attempts"][0]["vendor_local_id"] == "vcat-task-99"
        assert len(det["publish_task"]["events"]) >= 1

        # 2) Post daily returns cleaned rows and aggregated totals
        daily_r = client.get(f"/api/ops/posts/{post_id}/daily?days=0")
        assert daily_r.status_code == 200, daily_r.text
        daily = daily_r.json()
        assert len(daily["list"]) == 2
        assert daily["list"][1]["favorite"] is None
        assert daily["totals"]["view"] == 239
        assert daily["totals"]["comment"] == 10
        assert daily["totals"]["forward"] == 6

        # 3) Post comments filters strictly to THIS post (by postId and normalized URL), excluding other posts
        cm_r = client.get(f"/api/ops/posts/{post_id}/comments?days=90&limit=50&include_author=true")
        assert cm_r.status_code == 200, cm_r.text
        cm_data = cm_r.json()
        assert cm_data["post_comment_count"] == 13
        assert len(cm_data["list"]) == 2
        ids = {row["commentId"] for row in cm_data["list"]}
        assert ids == {"cm-match-1", "cm-match-url"}
        contents = {row["content"] for row in cm_data["list"]}
        assert "请问这个岗位包住宿吗？" in contents
        assert "包住宿的，私信发您地址" in contents
        assert "这条属于其他作品，不能混进来" not in contents


def test_post_detail_synced_external_and_empty_comments_diagnostic(tmp_path, monkeypatch):
    from executor import vcat_agent
    assert "vcat_get_post" in vcat_agent.ALLOWED_AGENT_TOOLS
    assert "vcat_get_post_daily" in vcat_agent.ALLOWED_AGENT_TOOLS
    app = create_app(data_dir=tmp_path)
    with TestClient(app) as client:
        me = _login(client, "admin", "admin")
        _node_id, acc_id = _seed_env(app, me["id"])
        post_id = "post-ext-1"
        with app.state.Session.begin() as db:
            db.add(
                PublishedPost(
                    id=post_id,
                    platform="XiaoHongShu",
                    account_id=acc_id,
                    vendor_uid="uid_xhs_1",
                    vendor_post_id="ext_post_01",
                    title="外部同步作品",
                    url="https://www.xiaohongshu.com/explore/ext_post_01",
                    publish_status="published",
                    post_time_utc="2026-11-19 17:39:00",
                )
            )
            db.add(
                MetricSnapshot(
                    id="snap-ext-1",
                    subject_type="post",
                    subject_id=post_id,
                    observed_date="2026-12-13",
                    metric_type="cumulative",
                    views=120,
                    likes=5,
                    comments=7,
                )
            )

        def fake_mcp(self, *, actor, node_id, account_id, action_type, tool_name, arguments, requires_rate_limit=True):
            if tool_name == "vcat_get_post":
                return None, VcatActionResult(action_id="act-test", ok=False, status="TIMEOUT", error_message="agent timeout")
            if tool_name == "vcat_list_comments":
                return None, VcatActionResult(action_id="act-test", ok=True, status="SUCCEEDED", payload={"list": [], "total": 0})
            return None, VcatActionResult(action_id="act-test", ok=True, status="SUCCEEDED", payload={"list": []})

        monkeypatch.setattr(app.state.ops_service.__class__, "_execute_mcp", fake_mcp)

        # Detail degrades gracefully when vcat_get_post fails
        det_r = client.get(f"/api/ops/posts/{post_id}/detail")
        assert det_r.status_code == 200, det_r.text
        det = det_r.json()
        assert det["publish_task"]["source"] == "synced_external"
        assert det["post"]["views"] == 120
        assert det["post"]["comments"] == 7
        assert det["notice"]

        # Comments returns clear diagnostic notice when platform shows 7 comments but Xiaovmao local DB has 0
        cm_r = client.get(f"/api/ops/posts/{post_id}/comments?days=90")
        assert cm_r.status_code == 200, cm_r.text
        cm = cm_r.json()
        assert cm["list"] == []
        assert "7 条评论" in cm["diagnostic_notice"]
        assert "本机发布端客户端" in cm["diagnostic_notice"]


def test_account_import_idempotent_dedup_batch_and_case(tmp_path, monkeypatch):
    from sqlalchemy import select

    app = create_app(data_dir=tmp_path)
    with TestClient(app) as client:
        me = _login(client, "admin", "admin")
        node_id, _acc_id = _seed_env(app, me["id"])

        batches = [
            [
                {"uid": "uid_dy_dup_1", "platform": "Douyin", "platformName": "抖音", "nickname": "抖音号A", "loginStatus": "登录有效"},
                {"uid": " uid_dy_dup_1 ", "platform": "DouYin", "platformName": "抖音", "nickname": "抖音号A重复", "loginStatus": "登录有效"},
            ],
            [
                {"uid": "uid_dy_dup_1", "platform": "DouYin", "platformName": "抖音", "nickname": "抖音号A更新", "loginStatus": "登录有效"},
            ],
        ]
        call_idx = {"n": 0}

        def fake_fetch(self, actor, *, node_id=None):
            with self.Session() as db:
                node = db.get(ExecutorNode, node_id)
            items = batches[min(call_idx["n"], len(batches) - 1)]
            call_idx["n"] += 1
            return node, items, False

        monkeypatch.setattr(app.state.ops_service.__class__, "_fetch_all_remote_accounts", fake_fetch)

        r1 = client.post("/api/ops/accounts/sync", json={"node_id": node_id})
        assert r1.status_code == 200, r1.text
        r2 = client.post("/api/ops/accounts/sync", json={"node_id": node_id})
        assert r2.status_code == 200, r2.text

        with app.state.Session() as db:
            rows = db.scalars(
                select(PlatformAccount).where(PlatformAccount.vendor_uid == "uid_dy_dup_1")
            ).all()
        assert len(rows) == 1
        assert rows[0].nickname == "抖音号A更新"


def test_platform_batch_sync_dedup_skip_and_post_idempotency(tmp_path, monkeypatch):
    from sqlalchemy import select

    app = create_app(data_dir=tmp_path)
    with TestClient(app) as client:
        me = _login(client, "admin", "admin")
        node_id, _xhs_acc_id = _seed_env(app, me["id"])

        with app.state.Session.begin() as db:
            db.add(
                ExecutorNode(
                    id="node-other-2",
                    name="其他节点",
                    node_scope="client_local",
                    owner_user_id="other-user",
                    transport_mode="agent_relay",
                    secret_hash=hashlib.sha256(b"secret2").hexdigest(),
                    status="offline",
                    vcat_version="3.1.0",
                    last_heartbeat_at=now(),
                    capabilities_json={"agent_version": "3.3.0", "mcp_ready": True},
                )
            )
            # Active valid Douyin account on online node
            db.add(
                PlatformAccount(
                    id="acc-dy-main",
                    node_id=node_id,
                    owner_user_id=me["id"],
                    vendor_uid="uid_dy_shared",
                    platform="Douyin",
                    platform_name="抖音",
                    nickname="佰年永慕",
                    source="local_agent",
                    login_status="登录有效",
                    account_status="active",
                    active=True,
                )
            )
            # Duplicate PlatformAccount row for same business uid on another offline node (must be deduped!)
            db.add(
                PlatformAccount(
                    id="acc-dy-dup",
                    node_id="node-other-2",
                    owner_user_id="other-user",
                    vendor_uid="uid_dy_shared",
                    platform="DouYin",
                    platform_name="抖音",
                    nickname="佰年永慕",
                    source="local_agent",
                    login_status="登录有效",
                    account_status="active",
                    active=True,
                )
            )
            # Expired Douyin account (must be skipped cleanly!)
            db.add(
                PlatformAccount(
                    id="acc-dy-expired",
                    node_id=node_id,
                    owner_user_id=me["id"],
                    vendor_uid="uid_dy_exp",
                    platform="Douyin",
                    platform_name="抖音",
                    nickname="失效抖音号",
                    source="local_agent",
                    login_status="登录失效",
                    account_status="active",
                    active=True,
                )
            )

        with app.state.Session() as db:
            initial_acc_count = len(db.scalars(select(PlatformAccount)).all())

        sync_calls: list[tuple[str, str | None]] = []
        post_sync_round = {"n": 0}

        def fake_mcp(self, *, actor, node_id, account_id, action_type, tool_name, arguments, requires_rate_limit=True):
            sync_calls.append((tool_name, account_id))
            with self.Session() as db:
                node_obj = db.get(ExecutorNode, node_id or "node-pd-1")
            if tool_name == "vcat_refresh_account_stats":
                return node_obj, VcatActionResult(action_id="act-test", ok=True, status="SUCCEEDED", payload={"ok": True})
            if tool_name == "vcat_get_account_stats":
                return node_obj, VcatActionResult(
                    action_id="act-test",
                    ok=True,
                    status="SUCCEEDED",
                    payload={"total": {"fans": 88, "like": 120}, "daily": []},
                )
            if tool_name == "vcat_start_post_sync":
                post_sync_round["n"] += 1
                return node_obj, VcatActionResult(action_id="act-test", ok=True, status="SUCCEEDED", payload={"started": True})
            if tool_name == "vcat_get_post_sync":
                return node_obj, VcatActionResult(action_id="act-test", ok=True, status="SUCCEEDED", payload={"looping": 0})
            if tool_name == "vcat_list_posts":
                # Alternate platform casing and include duplicate postId in batch to verify strict idempotency!
                plat_val = "Douyin" if post_sync_round["n"] == 1 else "DouYin"
                return node_obj, VcatActionResult(
                    action_id="act-test",
                    ok=True,
                    status="SUCCEEDED",
                    payload={
                        "list": [
                            {"postId": "dy_post_100", "platform": plat_val, "title": f"抖音测试视频v{post_sync_round['n']}", "view": 500, "like": 12, "comment": 3},
                            {"postId": " dy_post_100 ", "platform": plat_val, "title": "重复条应跳过", "view": 500, "like": 12, "comment": 3},
                        ]
                    },
                )
            return node_obj, VcatActionResult(action_id="act-test", ok=True, status="SUCCEEDED", payload={"list": []})

        monkeypatch.setattr(app.state.ops_service.__class__, "_execute_mcp", fake_mcp)

        # 1) Refresh stats by Chinese platform name "抖音"
        r_stats = client.post("/api/ops/stats/accounts/refresh-by-platform", json={"platform": "抖音"})
        assert r_stats.status_code == 200, r_stats.text
        sdata = r_stats.json()
        assert sdata["platform_name"] == "抖音"
        assert sdata["succeeded_count"] == 1
        assert sdata["skipped_count"] == 1
        assert sdata["deduped_accounts"] == 1
        assert sdata["failed_count"] == 0
        # Verify XHS and duplicate/expired Douyin accounts were NOT called
        refreshed_ids = [aid for name, aid in sync_calls if name == "vcat_refresh_account_stats"]
        assert refreshed_ids == ["acc-dy-main"]

        # 2) Sync posts by English platform code "DouYin" TWICE -> strictly idempotent (1 post, 0 new accounts)
        r_posts_1 = client.post("/api/ops/posts/sync-by-platform", json={"platform": "DouYin"})
        assert r_posts_1.status_code == 200, r_posts_1.text
        pdata1 = r_posts_1.json()
        assert pdata1["succeeded_count"] == 1
        assert pdata1["skipped_count"] == 1
        assert pdata1["deduped_accounts"] == 1
        assert pdata1["synced_posts"] == 1

        r_posts_2 = client.post("/api/ops/posts/sync-by-platform", json={"platform": "douyin"})
        assert r_posts_2.status_code == 200, r_posts_2.text
        assert r_posts_2.json()["synced_posts"] == 1

        with app.state.Session() as db:
            final_acc_count = len(db.scalars(select(PlatformAccount)).all())
            all_dy_posts = db.scalars(
                select(PublishedPost).where(PublishedPost.vendor_post_id == "dy_post_100")
            ).all()
        assert final_acc_count == initial_acc_count
        assert len(all_dy_posts) == 1
        assert all_dy_posts[0].title == "抖音测试视频v2"
