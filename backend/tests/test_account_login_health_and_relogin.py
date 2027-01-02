"""Tests for business account real-time login health sync, failure feedback, challenge reuse, precheck & idle probe."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app.db import ExecutorNode, PlatformAccount, PublishAttempt, PublishTarget, Record, now
from backend.app.main import create_app
from backend.app.operations.service import _is_login_expired_error
from backend.app.operations.transport import VcatActionResult
from backend.app.publish_service.scheduler import run_once as run_scheduler_once
from backend.tests.test_operations import start_mock_mcp_server
from executor.vcat_agent import VcatAgentRunner


def _login_admin(client: TestClient) -> None:
    resp = client.post("/api/auth/login", json={"username": "admin", "password": "admin"})
    assert resp.status_code == 200, resp.text


def _setup_paired_agent(app, client: TestClient, tmp_path: Path, mcp_url: str, mcp_token: str = "mock-mcp-token-secret") -> VcatAgentRunner:
    pair_resp = client.post("/api/ops/nodes/pair-code", json={"label": "状态测试本机"})
    assert pair_resp.status_code == 200, pair_resp.text
    pair_code = pair_resp.json()["pair_code"]
    runner = VcatAgentRunner(
        server_url="http://testserver",
        mcp_url=mcp_url,
        mcp_token=mcp_token,
        state_dir=tmp_path / "agent-state",
        mode="client_local",
        min_interval_sec=0.0,
        poll_wait=0.0,
        server_http_client=TestClient(app),
    )
    runner.register(pair_code, "状态测试本机")
    runner.heartbeat_once()
    return runner


def _sync_accounts_via_agent(client: TestClient, runner: VcatAgentRunner) -> list[dict]:
    import threading
    import time

    out: dict = {}

    def _call():
        out["resp"] = client.post("/api/ops/accounts/sync", json={"node_id": runner.node_id})

    t = threading.Thread(target=_call)
    t.start()
    for _ in range(80):
        if not runner.poll_once():
            time.sleep(0.02)
        if not t.is_alive():
            break
    t.join(timeout=10)
    resp = out["resp"]
    assert resp.status_code == 200, resp.text
    return resp.json()["accounts"]


def test_is_login_expired_error_precision() -> None:
    assert _is_login_expired_error("抖音账号登录已失效，请重新扫码登录") is True
    assert _is_login_expired_error("Cookie expired for account", {"code": "LOGIN_EXPIRED"}) is True
    assert _is_login_expired_error("用户未登录，无法发布") is True
    # Must NOT misclassify local executor / MCP token / offline / file errors as account login expiry
    assert _is_login_expired_error("执行节点离线", status="NODE_OFFLINE") is False
    assert _is_login_expired_error("请求超时", status="TIMEOUT") is False
    assert _is_login_expired_error("本机发布端服务令牌无效或已过期 (HTTP 401)") is False
    assert _is_login_expired_error("本机媒体文件不存在或已被移动") is False


def test_heartbeat_snapshot_delta_sync_and_recovery(tmp_path: Path) -> None:
    srv, mcp_url, mock_state = start_mock_mcp_server()
    try:
        app = create_app(tmp_path / "data")
        with TestClient(app) as client:
            _login_admin(client)
            runner = _setup_paired_agent(app, client, tmp_path, mcp_url)
            synced = _sync_accounts_via_agent(client, runner)
            assert len(synced) == 3

            # 1. Agent snapshot collector returns data when dirty, skips when unchanged, and re-sends on flip
            runner._account_snapshot_interval_sec = 0.0
            runner._account_snapshot_dirty = True
            hb1 = runner.heartbeat_once()
            assert hb1["accounts_synced"] == 3
            assert hb1["accounts_changed"] == 0

            # Unchanged snapshot within full-sync interval should NOT re-send
            hb2 = runner.heartbeat_once()
            assert hb2["accounts_synced"] == 0

            # 2. Flip dy_001 to 登录失效 and add an unmanaged account + drop ch_001 from mock snapshot
            mock_state.accounts = [
                {
                    "uid": "dy_001",
                    "platform": "Douyin",
                    "platformName": "抖音",
                    "nickname": "测试抖音号-新名",
                    "loginStatus": "登录失效",
                },
                {
                    "uid": "xhs_001",
                    "platform": "XiaoHongShu",
                    "platformName": "小红书",
                    "nickname": "测试小红书",
                    "loginStatus": "登录有效",
                },
                {
                    "uid": "unmanaged_999",
                    "platform": "Bili",
                    "platformName": "哔哩哔哩",
                    "nickname": "未纳管账号",
                    "loginStatus": "登录有效",
                },
            ]
            hb3 = runner.heartbeat_once()
            assert hb3["accounts_synced"] == 2
            assert hb3["accounts_changed"] == 1

            accounts_after = client.get("/api/ops/accounts").json()
            assert len(accounts_after) == 3  # unmanaged_999 NOT imported; ch_001 NOT removed
            by_uid = {a["vendor_uid"]: a for a in accounts_after}
            assert "unmanaged_999" not in by_uid
            assert by_uid["ch_001"]["active"] is True
            assert by_uid["dy_001"]["nickname"] == "测试抖音号-新名"
            assert by_uid["dy_001"]["login_status"] == "登录失效"
            assert by_uid["dy_001"]["availability_status"] == "platform_expired"
            assert by_uid["dy_001"]["login_status_source"] == "agent_heartbeat"
            assert by_uid["dy_001"]["login_expired_at"]
            assert by_uid["dy_001"]["login_checked_at"]

            # 3. Verify /api/notifications exposes account_health & account_login notification
            notif = client.get("/api/notifications").json()
            ah = notif["account_health"]
            assert ah["expired_operable_count"] == 1
            assert ah["expired_readonly_count"] == 0
            login_notifs = [n for n in notif["items"] if n.get("category") == "account_login"]
            assert len(login_notifs) == 1
            assert login_notifs[0]["account_id"] == by_uid["dy_001"]["id"]

            # 4. Recover dy_001 locally -> heartbeat clears login_expired_at & removes notification
            mock_state.accounts[0]["loginStatus"] = "登录有效"
            hb4 = runner.heartbeat_once()
            assert hb4["accounts_changed"] == 1

            accounts_recovered = {a["vendor_uid"]: a for a in client.get("/api/ops/accounts").json()}
            assert accounts_recovered["dy_001"]["availability_status"] == "ready"
            assert accounts_recovered["dy_001"]["login_expired_at"] is None

            notif_after = client.get("/api/notifications").json()
            assert notif_after["account_health"]["expired_operable_count"] == 0
            assert not [n for n in notif_after["items"] if n.get("category") == "account_login"]
    finally:
        srv.shutdown()


def test_action_error_feedback_relogin_reuse_schedule_accounts_precheck_and_probe(tmp_path: Path) -> None:
    srv, mcp_url, mock_state = start_mock_mcp_server()
    try:
        app = create_app(tmp_path / "data")
        with TestClient(app) as client:
            _login_admin(client)
            runner = _setup_paired_agent(app, client, tmp_path, mcp_url)
            synced = _sync_accounts_via_agent(client, runner)
            by_uid = {a["vendor_uid"]: a for a in synced}
            dy_id = by_uid["dy_001"]["id"]
            ch_id = by_uid["ch_001"]["id"]

            # 1. Business MCP failure with login-expired message marks account expired immediately
            ops_service = app.state.ops_service
            fake_err = VcatActionResult(
                action_id="act-login-err-1",
                ok=False,
                status="FAILED",
                error_message="该抖音账号登录已过期，请重新扫码登录",
            )
            with patch.object(ops_service.router, "transport_for") as mock_tf:
                mock_tf.return_value.execute.return_value = fake_err
                _, res = ops_service._execute_mcp(
                    actor=None,
                    node_id=runner.node_id,
                    account_id=dy_id,
                    action_type="refresh_stats",
                    tool_name="vcat_refresh_account_stats",
                    arguments={"uids": ["dy_001"]},
                    requires_rate_limit=False,
                )
            assert res.error_class == "ACCOUNT_LOGIN_EXPIRED"
            with app.state.Session() as db:
                dy_row = db.get(PlatformAccount, dy_id)
                assert dy_row is not None
                assert dy_row.login_status == "登录失效"
                assert dy_row.login_status_source == "action_error"
                assert dy_row.login_expired_at is not None

            # 2. schedule-accounts hides expired by default, includes expired when include_expired=true
            r_default = client.get("/api/ops/schedule-accounts", params={"platform": "抖音"})
            assert r_default.status_code == 200
            assert r_default.json() == []

            r_inc = client.get(
                "/api/ops/schedule-accounts",
                params={"platform": "抖音", "include_expired": "true"},
            )
            assert r_inc.status_code == 200
            rows_inc = r_inc.json()
            assert len(rows_inc) == 1
            assert rows_inc[0]["id"] == dy_id
            assert rows_inc[0]["availability_status"] == "platform_expired"

            # 3. Publish attempt finalizing with login-expired error -> fast-fail ACCOUNT_LOGIN_EXPIRED (no auto-retry)
            future_utc = (datetime.now(timezone.utc) + timedelta(minutes=45)).isoformat()
            with app.state.Session() as db:
                target = PublishTarget(
                    id="tgt-exp-1",
                    schedule_id="sch-exp-1",
                    draft_id="dr-exp-1",
                    draft_version=1,
                    account_id=dy_id,
                    platform="Douyin",
                    content_type="video",
                    schedule_owner="server",
                    approved_snapshot_json={"title": "掉线测试稿件"},
                    snapshot_hash="h1",
                    planned_at_utc=future_utc,
                    execution_mode="publish",
                    schedule_mode="auto_publish",
                    prepublish_lead_minutes=120,
                    status="QUEUED",
                )
                att = PublishAttempt(
                    id="att-exp-1",
                    target_id=target.id,
                    attempt_no=1,
                    idempotency_key="idem-exp-1",
                    state="SUBMITTING",
                    node_id=runner.node_id,
                )
                db.add_all([target, att])
                db.commit()

            finalized = ops_service._finalize_attempt_from_result(
                "att-exp-1",
                tool_name="vcat_create_draft",
                res=VcatActionResult(
                    action_id="a-exp",
                    ok=False,
                    status="FAILED",
                    error_message="账号 Cookie 已失效，请重新登录",
                ),
                actor=None,
                force_prepublish_draft=True,
            )
            assert finalized["state"] == "REJECTED"
            assert finalized["error_class"] == "ACCOUNT_LOGIN_EXPIRED"

            # 4. Precheck upcoming targets creates deduped alert for queued target on expired account
            with app.state.Session() as db:
                t2 = PublishTarget(
                    id="tgt-precheck-1",
                    schedule_id="sch-precheck-1",
                    draft_id="dr-precheck-1",
                    draft_version=1,
                    account_id=dy_id,
                    platform="Douyin",
                    content_type="video",
                    schedule_owner="server",
                    approved_snapshot_json={"title": "即将发布预警稿件"},
                    snapshot_hash="h2",
                    planned_at_utc=future_utc,
                    execution_mode="publish",
                    schedule_mode="auto_publish",
                    prepublish_lead_minutes=120,
                    status="QUEUED",
                )
                db.add(t2)
                db.commit()

            assert ops_service.precheck_upcoming_targets() == 1
            assert ops_service.precheck_upcoming_targets() == 0  # deduped for same expired_marker

            notif_pre = client.get("/api/notifications").json()
            pre_items = [n for n in notif_pre["items"] if n.get("category") == "account_login"]
            assert any("排期前预警" in n["title"] for n in pre_items)

            # 5. Channels relogin challenge remembers sub_type=2 & reuses active challenge within 5 min
            import threading

            def _post_relogin(body: dict) -> dict:
                import time

                box: dict = {}

                def _w():
                    box["resp"] = client.post(f"/api/ops/accounts/{ch_id}/login-link", json=body)

                th = threading.Thread(target=_w)
                th.start()
                for _ in range(80):
                    if not runner.poll_once():
                        time.sleep(0.02)
                    if not th.is_alive():
                        break
                th.join(timeout=10)
                assert box["resp"].status_code == 200, box["resp"].text
                return box["resp"].json()

            calls_before = sum(1 for name, _ in mock_state.calls if name == "vcat_create_login_link")
            ch1 = _post_relogin({"sub_type": 2})
            assert ch1.get("reused") is not True
            calls_after_1 = sum(1 for name, _ in mock_state.calls if name == "vcat_create_login_link")
            assert calls_after_1 == calls_before + 1

            # Second request without sub_type should inherit last_login_sub_type=2 and reuse ch1 immediately!
            ch2_resp = client.post(f"/api/ops/accounts/{ch_id}/login-link", json={})
            assert ch2_resp.status_code == 200, ch2_resp.text
            ch2 = ch2_resp.json()
            assert ch2["id"] == ch1["id"]
            assert ch2["reused"] is True
            assert sum(1 for name, _ in mock_state.calls if name == "vcat_create_login_link") == calls_after_1

            # force_new=True creates a brand new challenge
            ch3 = _post_relogin({"sub_type": 2, "force_new": True})
            assert ch3["id"] != ch1["id"]

            # 6. Settings save + idle probe execution
            save_set = client.put(
                "/api/settings",
                json={
                    "executor": {
                        "account_active_probe_enabled": True,
                        "account_active_probe_interval_minutes": 30,
                    }
                },
            )
            assert save_set.status_code == 200, save_set.text
            assert save_set.json()["executor"]["account_active_probe_enabled"] is True
            assert save_set.json()["executor"]["account_active_probe_interval_minutes"] == 30

            # Force stale login_checked_at on xhs_001 so idle probe picks it up
            xhs_id = by_uid["xhs_001"]["id"]
            stale_ts = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
            with app.state.Session() as db:
                xhs_row = db.get(PlatformAccount, xhs_id)
                assert xhs_row is not None
                xhs_row.login_checked_at = stale_ts
                db.commit()

            with patch.object(ops_service.router, "transport_for") as mock_tf:
                mock_tf.return_value.execute.return_value = VcatActionResult(
                    action_id="probe-1",
                    ok=True,
                    status="SUCCEEDED",
                    payload={"ok": True},
                )
                probed = ops_service.probe_idle_accounts()
            assert probed >= 1
            with app.state.Session() as db:
                xhs_after = db.get(PlatformAccount, xhs_id)
                assert xhs_after is not None
                assert xhs_after.login_checked_at is not None and xhs_after.login_checked_at > stale_ts

            # Ensure scheduler run_once integrates cleanly without error
            with patch.object(ops_service, "reconcile_active_attempts", return_value={"reconciled": 0}):
                run_scheduler_once(app)
    finally:
        srv.shutdown()


def test_idle_probe_not_starved_by_heartbeat_single_account_isolation_and_snapshot_sync(tmp_path: Path) -> None:
    srv, mcp_url, mock_state = start_mock_mcp_server()
    try:
        app = create_app(tmp_path / "data")
        with TestClient(app) as client:
            _login_admin(client)
            runner = _setup_paired_agent(app, client, tmp_path, mcp_url)
            synced = _sync_accounts_via_agent(client, runner)
            by_uid = {a["vendor_uid"]: a for a in synced}
            dy_id = by_uid["dy_001"]["id"]
            xhs_id = by_uid["xhs_001"]["id"]
            ch_id = by_uid["ch_001"]["id"]

            # Enable active probe (30 min interval)
            save_set = client.put(
                "/api/settings",
                json={
                    "executor": {
                        "account_active_probe_enabled": True,
                        "account_active_probe_interval_minutes": 30,
                    }
                },
            )
            assert save_set.status_code == 200, save_set.text

            # 1. Fresh heartbeat updates login_checked_at to now(), but MUST NOT starve probe_idle_accounts()
            runner._account_snapshot_interval_sec = 0.0
            runner._account_snapshot_dirty = True
            hb = runner.heartbeat_once()
            assert hb["accounts_synced"] == 3
            with app.state.Session() as db:
                for aid in (dy_id, xhs_id, ch_id):
                    row = db.get(PlatformAccount, aid)
                    assert row is not None
                    assert row.login_checked_at is not None
                    assert row.last_active_probe_at is None

            # Mark ch_001 as recently exercised by a real auth-sensitive platform call -> should be skipped by idle probe
            ops_service = app.state.ops_service
            with patch.object(ops_service.router, "transport_for") as mock_tf:
                mock_tf.return_value.execute.return_value = VcatActionResult(
                    action_id="recent-biz-1",
                    ok=True,
                    status="SUCCEEDED",
                    payload={"comments": []},
                )
                ops_service._execute_mcp(
                    actor=None,
                    node_id=runner.node_id,
                    account_id=ch_id,
                    action_type="list_comments",
                    tool_name="vcat_list_comments",
                    arguments={"uid": "ch_001"},
                    requires_rate_limit=False,
                )
            with app.state.Session() as db:
                ch_row = db.get(PlatformAccount, ch_id)
                assert ch_row is not None and ch_row.last_active_probe_at is not None

            # 2. Single-account isolation + post-probe vcat_list_accounts silent expiry capture:
            #    - dy_001: vcat_refresh_account_stats returns explicit login-expired error (even though vcat_list_accounts still caches valid)
            #    - xhs_001: vcat_refresh_account_stats returns ok=True, while vcat.db silently flips xhs_001 to 登录失效
            executed_cmds: list[tuple[str, dict]] = []

            def _fake_execute(cmd):
                executed_cmds.append((cmd.tool_name, dict(cmd.arguments or {})))
                if cmd.tool_name == "vcat_refresh_account_stats":
                    uids = list((cmd.arguments or {}).get("uids") or [])
                    assert len(uids) == 1, f"Expected single-account probe, got {uids}"
                    if uids[0] == "dy_001":
                        return VcatActionResult(
                            action_id=cmd.action_id,
                            ok=False,
                            status="FAILED",
                            error_message="账号 Cookie 已过期，请重新扫码登录",
                        )
                    return VcatActionResult(
                        action_id=cmd.action_id,
                        ok=True,
                        status="SUCCEEDED",
                        payload={"ok": True},
                    )
                if cmd.tool_name == "vcat_list_accounts":
                    return VcatActionResult(
                        action_id=cmd.action_id,
                        ok=True,
                        status="SUCCEEDED",
                        payload={
                            "total": 3,
                            "list": [
                                {"uid": "dy_001", "platform": "Douyin", "nickname": "测试抖音号", "loginStatus": "登录有效"},
                                {"uid": "xhs_001", "platform": "XiaoHongShu", "nickname": "测试小红书", "loginStatus": "登录失效"},
                                {"uid": "ch_001", "platform": "Channels", "nickname": "测试视频号", "loginStatus": "登录有效"},
                            ],
                        },
                    )
                raise AssertionError(f"Unexpected tool: {cmd.tool_name}")

            with patch.object(ops_service.router, "transport_for") as mock_tf:
                mock_tf.return_value.execute.side_effect = _fake_execute
                probed = ops_service.probe_idle_accounts()

            assert probed == 2  # dy_001 and xhs_001 probed; ch_001 skipped due to recent business call
            probed_uids = [args["uids"][0] for tool, args in executed_cmds if tool == "vcat_refresh_account_stats"]
            assert sorted(probed_uids) == ["dy_001", "xhs_001"]
            assert any(tool == "vcat_list_accounts" for tool, _ in executed_cmds)

            with app.state.Session() as db:
                dy_after = db.get(PlatformAccount, dy_id)
                xhs_after = db.get(PlatformAccount, xhs_id)
                ch_after = db.get(PlatformAccount, ch_id)
                assert dy_after is not None and xhs_after is not None and ch_after is not None
                # dy_001 stays expired despite stale vcat_list_accounts cache
                assert dy_after.login_status == "登录失效"
                assert dy_after.login_status_source == "active_probe"
                assert dy_after.last_active_probe_at is not None
                # xhs_001 silent expiry captured immediately via post-probe vcat_list_accounts
                assert xhs_after.login_status == "登录失效"
                assert xhs_after.login_status_source == "active_probe"
                assert xhs_after.last_active_probe_at is not None
                # ch_001 untouched and still valid
                assert ch_after.login_status == "登录有效"

            # 3. Verify NODE_OFFLINE does not advance last_active_probe_at and does not falsely expire account
            stale_probe_ts = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
            with app.state.Session() as db:
                ch_row = db.get(PlatformAccount, ch_id)
                assert ch_row is not None
                ch_row.last_active_probe_at = stale_probe_ts
                db.commit()

            with patch.object(ops_service.router, "transport_for") as mock_tf:
                mock_tf.return_value.execute.return_value = VcatActionResult(
                    action_id="probe-offline",
                    ok=False,
                    status="NODE_OFFLINE",
                    error_message="执行节点离线",
                )
                probed_offline = ops_service.probe_idle_accounts()
            assert probed_offline == 0
            with app.state.Session() as db:
                ch_row = db.get(PlatformAccount, ch_id)
                assert ch_row is not None
                assert ch_row.login_status == "登录有效"
                assert ch_row.last_active_probe_at == stale_probe_ts

            # 4. Verify single-account failure does not contaminate a healthy sibling account on same node
            with app.state.Session() as db:
                dy_row = db.get(PlatformAccount, dy_id)
                ch_row = db.get(PlatformAccount, ch_id)
                assert dy_row is not None and ch_row is not None
                dy_row.login_status = "登录有效"
                dy_row.login_expired_at = None
                dy_row.last_active_probe_at = stale_probe_ts
                ch_row.last_active_probe_at = stale_probe_ts
                db.commit()

            def _fake_execute_mixed(cmd):
                if cmd.tool_name == "vcat_refresh_account_stats":
                    uids = list((cmd.arguments or {}).get("uids") or [])
                    if uids == ["dy_001"]:
                        return VcatActionResult(
                            action_id=cmd.action_id,
                            ok=False,
                            status="FAILED",
                            error_message="抖音登录已失效，请重新登录",
                        )
                    return VcatActionResult(
                        action_id=cmd.action_id,
                        ok=True,
                        status="SUCCEEDED",
                        payload={"ok": True},
                    )
                if cmd.tool_name == "vcat_list_accounts":
                    return VcatActionResult(
                        action_id=cmd.action_id,
                        ok=True,
                        status="SUCCEEDED",
                        payload={
                            "total": 2,
                            "list": [
                                {"uid": "dy_001", "platform": "Douyin", "nickname": "测试抖音号", "loginStatus": "登录失效"},
                                {"uid": "ch_001", "platform": "Channels", "nickname": "测试视频号", "loginStatus": "登录有效"},
                            ],
                        },
                    )
                raise AssertionError(f"Unexpected tool: {cmd.tool_name}")

            with patch.object(ops_service.router, "transport_for") as mock_tf:
                mock_tf.return_value.execute.side_effect = _fake_execute_mixed
                probed_mixed = ops_service.probe_idle_accounts()
            assert probed_mixed == 2
            with app.state.Session() as db:
                dy_final = db.get(PlatformAccount, dy_id)
                ch_final = db.get(PlatformAccount, ch_id)
                assert dy_final is not None and ch_final is not None
                assert dy_final.login_status == "登录失效"
                assert ch_final.login_status == "登录有效"
    finally:
        srv.shutdown()
