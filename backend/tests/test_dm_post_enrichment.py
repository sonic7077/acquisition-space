from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from backend.app.db import ExecutorNode, PlatformAccount, PublishTarget, PublishedPost, Record, User, now
from backend.app.main import create_app
from backend.app.operations.service import VcatOperationsService
from backend.app.operations.transport import VcatActionResult


def _seed_actor_and_account(app):
    ts = now()
    with app.state.Session() as db:
        actor = User(id="u_dm_1", username="dm_tester", name="测试运营", password_hash="x", role="admin", active=True)
        db.add(actor)
        node = ExecutorNode(
            id="node_dm_1",
            owner_user_id=actor.id,
            name="本机节点",
            transport_mode="agent_relay",
            node_scope="client_local",
            status="online",
            last_heartbeat_at=ts,
            is_default=True,
        )
        db.add(node)
        acc = PlatformAccount(
            id="acc_xhs_1",
            owner_user_id=actor.id,
            node_id=node.id,
            platform="XiaoHongShu",
            platform_name="小红书",
            vendor_uid="xhs_uid_001",
            nickname="小刺猬先生",
            login_status="logged_in",
            active=True,
        )
        db.add(acc)
        db.commit()
    return actor, node, acc


def test_html_meta_parser_and_ssrf_guard():
    # Reject internal / non-allowlisted URLs
    assert VcatOperationsService._is_safe_post_meta_url("http://127.0.0.1/explore/123") is False
    assert VcatOperationsService._is_safe_post_meta_url("http://169.254.169.254/latest/meta-data/") is False
    assert VcatOperationsService._is_safe_post_meta_url("https://evil.example.com/explore/123") is False
    assert VcatOperationsService._is_safe_post_meta_url("file:///etc/passwd") is False

    # Parse Xiaohongshu HTML with og:title, og:description and __INITIAL_STATE__ desc
    sample_html = """
    <html><head>
      <meta name="og:title" content="招聘信息 - rednote">
      <meta name="og:description" content="门头沟地区服务人员 要求32岁以下">
    </head><body>
      <script>window.__INITIAL_STATE__={"note":{"desc":"门头沟地区服务人员\\n职责：做好服务大厅现场引导\\n要求：年龄32岁以下，大学本科及以上学历"}}</script>
    </body></html>
    """
    parsed = VcatOperationsService._parse_post_html_meta(
        sample_html,
        final_url="https://www.rednote.com/discovery/item/6afec3cb000000002500803f",
    )
    assert parsed["postTitle"] == "招聘信息"
    assert "服务大厅现场引导" in parsed["postExcerpt"]
    assert "\n" in parsed["postExcerpt"]

    # Reject login wall redirect
    login_parsed = VcatOperationsService._parse_post_html_meta(
        sample_html,
        final_url="https://www.rednote.com/login?redirectPath=foo",
    )
    assert login_parsed == {}


def test_infer_post_from_stripped_share_card_and_no_false_positives():
    tz_bj = timezone(timedelta(hours=8))
    now_bj = datetime(2026, 12, 15, 20, 0, tzinfo=tz_bj)
    _, ts_p1 = VcatOperationsService._parse_interaction_timestamp("2026-11-19 17:39:00", now_bj=now_bj)
    _, ts_p2 = VcatOperationsService._parse_interaction_timestamp("2026-12-07 17:22:00", now_bj=now_bj)
    _, ts_p3 = VcatOperationsService._parse_interaction_timestamp("2026-12-04 06:56:00", now_bj=now_bj)
    _, ts_p4 = VcatOperationsService._parse_interaction_timestamp("2026-12-04 23:14:00", now_bj=now_bj)

    lookup = {
        "by_uid_posts": {
            "xhs_uid_001": [
                {
                    "postId": "p_daozhen",
                    "postTitle": "导诊员招聘",
                    "postExcerpt": "医院导诊员岗位，负责门诊分诊引导",
                    "postUrl": "https://www.xiaohongshu.com/explore/p_daozhen",
                    "postType": "图文",
                    "postTimeTs": ts_p2,
                },
                {
                    "postId": "p_ting",
                    "postTitle": "停停停这是什么",
                    "postExcerpt": "",
                    "postUrl": "https://www.xiaohongshu.com/explore/p_ting",
                    "postType": "视频",
                    "postTimeTs": ts_p4,
                },
                {
                    "postId": "p_subway",
                    "postTitle": "地铁站务招人啦",
                    "postExcerpt": "北京地铁站务岗位",
                    "postUrl": "https://www.xiaohongshu.com/explore/p_subway",
                    "postType": "图文",
                    "postTimeTs": ts_p3,
                },
                {
                    "postId": "p_mtgg",
                    "postTitle": "招聘信息",
                    "postExcerpt": "门头沟地区服务人员，职责：做好服务大厅现场引导，要求年龄32岁以下，综合薪资5000左右",
                    "postUrl": "https://www.xiaohongshu.com/explore/p_mtgg",
                    "postType": "图文",
                    "postTimeTs": ts_p1,
                },
            ]
        }
    }
    svc = object.__new__(VcatOperationsService)

    # 1) Stripped [shareVideo消息] + distinctive body keyword ("32岁")
    m1 = svc._infer_post_from_dm_messages(
        lookup,
        v_uid="xhs_uid_001",
        platform="XiaoHongShu",
        raw_messages=[
            {"time": "2026-11-29 14:23:50", "type": "shareVideo", "content": "[shareVideo消息]"},
            {"time": "2026-11-29 14:24:16", "type": "text", "content": "32岁能报名吗？"},
        ],
        now_bj=now_bj,
    )
    assert m1 is not None
    assert m1["postId"] == "p_mtgg"

    # 2) Stripped [shareVideo消息] right after sole recent post (no other post in 14d window)
    m2 = svc._infer_post_from_dm_messages(
        lookup,
        v_uid="xhs_uid_001",
        platform="XiaoHongShu",
        raw_messages=[
            {"time": "2026-11-20 11:49:05", "type": "shareVideo", "content": "[shareVideo消息]"},
            {"time": "2026-11-20 11:49:18", "type": "text", "content": "怎么联系呢"},
        ],
        now_bj=now_bj,
    )
    assert m2 is not None
    assert m2["postId"] == "p_mtgg"

    # 3) Explicit distinctive title stem mentioned in conversation ("导诊员")
    m3 = svc._infer_post_from_dm_messages(
        lookup,
        v_uid="xhs_uid_001",
        platform="XiaoHongShu",
        raw_messages=[
            {"time": "2026-12-12 21:43:36", "type": "shareVideo", "content": "[shareVideo消息]"},
            {"time": "2026-12-12 21:48:58", "type": "text", "content": "你看看另外这个导诊员岗位"},
        ],
        now_bj=now_bj,
    )
    assert m3 is not None
    assert m3["postId"] == "p_daozhen"

    # 4) Ambiguous share card with multiple recent posts and generic text -> refuse to guess
    m4 = svc._infer_post_from_dm_messages(
        lookup,
        v_uid="xhs_uid_001",
        platform="XiaoHongShu",
        raw_messages=[
            {"time": "2026-12-12 21:20:53", "type": "shareVideo", "content": "[shareVideo消息]"},
            {"time": "2026-12-12 21:20:56", "type": "text", "content": "您好"},
        ],
        now_bj=now_bj,
    )
    assert m4 is None

    # 5) Pure mutual follow greeting without share card -> never match
    m5 = svc._infer_post_from_dm_messages(
        lookup,
        v_uid="xhs_uid_001",
        platform="XiaoHongShu",
        raw_messages=[
            {"time": "2026-12-12 10:00:00", "type": "text", "content": "我们已相互关注，开始聊天吧"},
        ],
        now_bj=now_bj,
    )
    assert m5 is None


def test_persistent_post_links_draft_copy_and_resolve_endpoint(tmp_path, monkeypatch):
    app = create_app(tmp_path / "dm_enrich.db")
    actor, node, acc = _seed_actor_and_account(app)
    svc: VcatOperationsService = app.state.ops_service

    # Seed a PublishedPost whose desc is empty, PLUS a PublishTarget carrying the full approved copy,
    # and a second Xiaohongshu PublishedPost whose copy will be converted from URL HTML meta.
    with app.state.Session() as db:
        pt = PublishTarget(
            id="pt_copy_1",
            schedule_id="sch_1",
            draft_id="draft_copy_1",
            draft_version=1,
            account_id=acc.id,
            platform="XiaoHongShu",
            content_type="image",
            schedule_owner="server",
            execution_mode="publish",
            planned_at_utc=now(),
            snapshot_hash="hash_snap_1",
            approved_snapshot_json=json.dumps({
                "title": "北京重疾险避坑指南",
                "desc": "买重疾险前先看清免责条款与等待期，避免踩坑。",
            }, ensure_ascii=False),
            status="PUBLISHED",
            created_by=actor.id,
        )
        db.add(pt)
        db.add(PublishedPost(
            id="pp_1",
            platform="XiaoHongShu",
            account_id=acc.id,
            vendor_uid=acc.vendor_uid,
            vendor_post_id="6b1111110000000001000001",
            target_id=pt.id,
            draft_id="draft_copy_1",
            title="北京重疾险避坑指南",
            desc=None,
            url="https://www.xiaohongshu.com/explore/6b1111110000000001000001?xsec_token=tok1",
            post_time_utc="2026-12-10 10:00:00",
        ))
        db.add(PublishedPost(
            id="pp_2",
            platform="XiaoHongShu",
            account_id=acc.id,
            vendor_uid=acc.vendor_uid,
            vendor_post_id="6afec3cb000000002500803f",
            title="招聘信息",
            desc=None,
            url="https://www.xiaohongshu.com/explore/6afec3cb000000002500803f?xsec_token=tok2",
            post_time_utc="2026-11-19 17:39:00",
        ))
        db.commit()

    # 1) Lookup hydrates postExcerpt directly from PublishTarget approved_snapshot_json
    u2a = {acc.vendor_uid: {"id": acc.id, "platform": acc.platform, "vendor_uid": acc.vendor_uid}}
    lookup = svc._build_interaction_post_lookup(actor, {}, u2a)
    p1 = lookup["by_id"]["6b1111110000000001000001"]
    assert "免责条款与等待期" in p1["postExcerpt"]

    # 2) Persist comment peer link & DM session link -> survive fresh service instance restart!
    svc._remember_comment_peer_post(
        actor.id,
        acc.vendor_uid,
        ["peer_uid_aa", "Aa. 小胖子"],
        {
            "postId": "6afec3cb000000002500803f",
            "postTitle": "招聘信息",
            "postUrl": "https://www.xiaohongshu.com/explore/6afec3cb000000002500803f?xsec_token=tok2",
        },
        account_id=acc.id,
    )
    svc._remember_dm_session_post(
        actor.id,
        acc.id,
        "sess_saved_1",
        {
            "postId": "6b1111110000000001000001",
            "postTitle": "北京重疾险避坑指南",
            "postUrl": "https://www.xiaohongshu.com/explore/6b1111110000000001000001?xsec_token=tok1",
        },
        source="message",
    )

    # Clear in-memory dicts to simulate backend restart
    svc._comment_peer_post_cache.clear()
    svc._comment_peer_posts_loaded.clear()
    svc._dm_session_post_cache.clear()
    svc._dm_post_links_loaded.clear()

    reloaded_cmt = svc._lookup_comment_peer_post(actor.id, acc.vendor_uid, ["Aa. 小胖子"], account_id=acc.id)
    assert reloaded_cmt is not None
    assert reloaded_cmt["postTitle"] == "招聘信息"

    reloaded_dm = svc._lookup_dm_session_post(actor.id, acc.id, "sess_saved_1")
    assert reloaded_dm is not None
    assert reloaded_dm["postTitle"] == "北京重疾险避坑指南"
    assert reloaded_dm["postMatchSource"] == "message"

    # Lower-priority inferred match must NOT overwrite higher-priority message match
    svc._remember_dm_session_post(
        actor.id,
        acc.id,
        "sess_saved_1",
        {"postId": "6afec3cb000000002500803f", "postTitle": "招聘信息"},
        source="inferred",
    )
    still_dm = svc._lookup_dm_session_post(actor.id, acc.id, "sess_saved_1")
    assert still_dm["postId"] == "6b1111110000000001000001"

    # 3) On-demand URL conversion hydrates postExcerpt, updates PublishedPost.desc, and patches cached views
    monkeypatch.setattr(svc, "_is_safe_post_meta_url", lambda url: True)
    monkeypatch.setattr(
        svc,
        "_fetch_post_url_meta_live",
        lambda url: {
            "postTitle": "招聘信息",
            "postExcerpt": "门头沟地区服务人员，职责：做好服务大厅现场引导，双休五险一金。",
            "postUrl": url,
        },
    )

    # Seed a cached comment view row with empty postExcerpt
    svc._save_interaction_view_cache(
        actor.id,
        "comments",
        "node_dm_1|all|30",
        {
            "items": [
                {
                    "commentId": "c1",
                    "account_id": acc.id,
                    "platform": "XiaoHongShu",
                    "postId": "6afec3cb000000002500803f",
                    "postTitle": "招聘信息",
                    "postExcerpt": "",
                    "postUrl": "https://www.xiaohongshu.com/explore/6afec3cb000000002500803f?xsec_token=tok2",
                }
            ],
            "fetched_at": "2026-12-15 20:00:00",
        },
    )

    res = svc.resolve_interaction_post_copy(
        actor,
        account_id=acc.id,
        post_id="6afec3cb000000002500803f",
        post_url="https://www.xiaohongshu.com/explore/6afec3cb000000002500803f?xsec_token=tok2",
    )
    assert res["ok"] is True
    assert res["enriched"] is True
    assert res["source"] == "url_converted"
    assert "门头沟地区服务人员" in res["post"]["postExcerpt"]

    # Verify PublishedPost.desc was backfilled in SQLite
    with app.state.Session() as db:
        pp2 = db.get(PublishedPost, "pp_2")
        assert pp2 is not None and "门头沟地区服务人员" in (pp2.desc or "")

    # Verify cached comment view was patched with the newly converted postExcerpt
    view_after = svc._get_interaction_view_cache(actor.id, "comments", "node_dm_1|all|30")
    assert "门头沟地区服务人员" in view_after["items"][0]["postExcerpt"]

    # 4) Calling get_session_messages with a stripped [shareVideo消息] resolves via inference + enriched copy!
    monkeypatch.setattr(
        svc,
        "_execute_mcp",
        lambda **kwargs: (
            "act_1",
            VcatActionResult(
                action_id="act_1",
                ok=True,
                status="SUCCEEDED",
                payload={
                    "session": {
                        "sessionId": "sess_inferred_1",
                        "uid": acc.vendor_uid,
                        "platform": "XiaoHongShu",
                        "nickname": "酷伊拉",
                        "toUserId": "peer_kuyila",
                    },
                    "messages": [
                        {"msgId": "m1", "time": "2026-11-19 17:41:21", "fromSelf": False, "type": "shareVideo", "content": "[shareVideo消息]"},
                        {"msgId": "m2", "time": "2026-11-19 17:41:24", "fromSelf": False, "type": "text", "content": "在哪里呢"},
                        {"msgId": "m3", "time": "2026-11-19 17:43:47", "fromSelf": True, "type": "text", "content": "服务大厅"},
                    ],
                },
            ),
        ),
    )
    thread_res = svc.get_session_messages(
        actor,
        "sess_inferred_1",
        acc.id,
        refresh=False,
        peer_uid="peer_kuyila",
        peer_nickname="酷伊拉",
    )
    rp = thread_res.get("relatedPost")
    assert rp is not None
    assert rp["postId"] == "6afec3cb000000002500803f"
    assert rp["postTitle"] == "招聘信息"
    assert "门头沟地区服务人员" in rp["postExcerpt"]
    assert rp["postMatchSource"] == "inferred"


def test_resolve_interaction_post_http_endpoint(tmp_path, monkeypatch):
    app = create_app(tmp_path / "dm_enrich_http.db")
    svc: VcatOperationsService = app.state.ops_service
    client = TestClient(app)
    r_login = client.post("/api/auth/login", json={"username": "admin", "password": "admin"})
    assert r_login.status_code == 200, r_login.text
    me = client.get("/api/auth/me").json()
    ts = now()
    with app.state.Session.begin() as db:
        db.add(ExecutorNode(
            id="node_http_1",
            owner_user_id=me["id"],
            name="本机节点",
            transport_mode="agent_relay",
            node_scope="client_local",
            status="online",
            last_heartbeat_at=ts,
            is_default=True,
        ))
        db.add(PlatformAccount(
            id="acc_http_1",
            owner_user_id=me["id"],
            node_id="node_http_1",
            platform="XiaoHongShu",
            platform_name="小红书",
            vendor_uid="xhs_http_uid",
            nickname="测试号",
            login_status="logged_in",
            active=True,
        ))
    monkeypatch.setattr(svc, "_is_safe_post_meta_url", lambda url: True)
    monkeypatch.setattr(
        svc,
        "_fetch_post_url_meta_live",
        lambda url: {
            "postTitle": "导诊员招聘",
            "postExcerpt": "北京西城区三甲医院导诊员，包食宿五险一金，欢迎咨询。",
            "postUrl": url,
        },
    )
    resp = client.post(
        "/api/ops/interactions/resolve-post",
        json={
            "account_id": "acc_http_1",
            "post_id": "6b167abe0000000009018d94",
            "post_url": "https://www.xiaohongshu.com/explore/6b167abe0000000009018d94?xsec_token=abc",
            "platform": "XiaoHongShu",
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert body["enriched"] is True
    assert body["post"]["postTitle"] == "导诊员招聘"
    assert "北京西城区三甲医院导诊员" in body["post"]["postExcerpt"]
