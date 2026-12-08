"""Unit tests for three-stage publish service, ops calendar, offline auto-wakeup, and zero-real-publish guarantees."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import threading
import urllib.request

from backend.app.db import (
    ExecutorNode,
    MetricSnapshot,
    PlatformAccount,
    PublishAttempt,
    PublishEvent,
    PublishTarget,
    PublishedPost,
)
from backend.app.publish_service.main import PublishHealthState, create_health_server
from backend.app.publish_service.scheduler import run_once as run_publish_service_once
from backend.tests.test_operations import _setup_workspace, start_mock_mcp_server, start_paired_agent


def _sync_dy_account(admin, node_id: str) -> str:
    resp = admin.post("/api/ops/accounts/sync", json={"node_id": node_id})
    assert resp.is_success, resp.text
    accs = resp.json()["accounts"]
    dy_acc = next(a for a in accs if a["platform"] == "Douyin")
    return dy_acc["id"]


def test_three_stage_auto_publish_2h_prepublish_and_scheduled_publish(tmp_path):
    mcp_srv, mcp_url, state = start_mock_mcp_server()
    try:
        app, admin, _, ip, draft, _, _, _ = _setup_workspace(tmp_path)
        with start_paired_agent(app, admin, mcp_url, tmp_path / "ag") as (_, node_id):
            dy_id = _sync_dy_account(admin, node_id)

            base_now = datetime.now(timezone.utc)
            planned_dt = base_now + timedelta(hours=4)
            resp = admin.post(
                "/api/schedules",
                json={
                    "draft_id": draft["id"],
                    "platform": "抖音",
                    "account_id": dy_id,
                    "planned_at": planned_dt.isoformat(),
                    "mode": "publish",
                    "schedule_owner": "server",
                },
            )
            assert resp.status_code == 200, resp.text
            sched = resp.json()
            target_id = sched["target_id"]
            assert sched["immediate_prepublish"] is False

            # T + 1h: before T - 2h prepublish window -> zero MCP calls
            run_publish_service_once(app, now_dt=base_now + timedelta(hours=1))
            assert [c[0] for c in state.calls if c[0] in ("vcat_create_draft", "vcat_publish_draft", "vcat_create_publish_task")] == []

            # T + 2h05m: inside T - 2h window -> prepublish pushes to draft box only
            assert run_publish_service_once(app, now_dt=base_now + timedelta(hours=2, minutes=5)) is True
            tool_names = [c[0] for c in state.calls]
            assert "vcat_create_draft" in tool_names
            assert "vcat_list_drafts" in tool_names
            assert "vcat_publish_draft" not in tool_names
            assert "vcat_create_publish_task" not in tool_names

            with app.state.Session() as db:
                target = db.get(PublishTarget, target_id)
                assert target.status == "DRAFT_PUSHED"
                assert target.vcat_draft_id is not None
                assert target.draft_pushed_at_utc is not None

            # T + 3h30m: draft ready, still before planned_at -> still must NOT publish
            run_publish_service_once(app, now_dt=base_now + timedelta(hours=3, minutes=30))
            assert "vcat_publish_draft" not in [c[0] for c in state.calls]

            # T + 4h01m: due -> calls vcat_publish_draft (and NOT vcat_create_publish_task), finishes PUBLISHED
            assert run_publish_service_once(app, now_dt=base_now + timedelta(hours=4, minutes=1)) is True
            tool_names = [c[0] for c in state.calls]
            assert tool_names.count("vcat_create_draft") == 1
            assert tool_names.count("vcat_publish_draft") == 1
            assert "vcat_create_publish_task" not in tool_names

            with app.state.Session() as db:
                target = db.get(PublishTarget, target_id)
                assert target.status == "PUBLISHED"
                assert target.published_at_utc is not None

            tl = admin.get(f"/api/ops/calendar/targets/{target_id}/timeline")
            assert tl.status_code == 200, tl.text
            ev_types = [e["event_type"] for e in tl.json()["events"]]
            for expected in ("CREATED", "DRAFT_STARTED", "DRAFT_SUCCEEDED", "PUBLISH_STARTED", "PUBLISH_SUCCEEDED"):
                assert expected in ev_types
    finally:
        mcp_srv.shutdown()


def test_auto_publish_under_2h_executes_prepublish_draft_immediately(tmp_path):
    mcp_srv, mcp_url, state = start_mock_mcp_server()
    try:
        app, admin, _, _, draft, _, _, _ = _setup_workspace(tmp_path)
        with start_paired_agent(app, admin, mcp_url, tmp_path / "ag") as (_, node_id):
            dy_id = _sync_dy_account(admin, node_id)

            base_now = datetime.now(timezone.utc)
            planned_dt = base_now + timedelta(minutes=45)
            resp = admin.post(
                "/api/schedules",
                json={
                    "draft_id": draft["id"],
                    "platform": "抖音",
                    "account_id": dy_id,
                    "planned_at": planned_dt.isoformat(),
                    "mode": "publish",
                    "schedule_owner": "server",
                },
            )
            assert resp.status_code == 200, resp.text
            sched = resp.json()
            assert sched["immediate_prepublish"] is True
            target_id = sched["target_id"]

            # Immediate tick (base_now + 1m): pushes to draft immediately, waits for planned_at to publish
            assert run_publish_service_once(app, now_dt=base_now + timedelta(minutes=1)) is True
            assert [c[0] for c in state.calls].count("vcat_create_draft") == 1
            assert "vcat_publish_draft" not in [c[0] for c in state.calls]

            # At planned_dt + 1m: publishes from draft
            assert run_publish_service_once(app, now_dt=base_now + timedelta(minutes=46)) is True
            assert [c[0] for c in state.calls].count("vcat_publish_draft") == 1
            with app.state.Session() as db:
                assert db.get(PublishTarget, target_id).status == "PUBLISHED"
    finally:
        mcp_srv.shutdown()


def test_scheduled_draft_mode_never_triggers_real_publish(tmp_path):
    mcp_srv, mcp_url, state = start_mock_mcp_server()
    try:
        app, admin, _, _, draft, _, _, _ = _setup_workspace(tmp_path)
        with start_paired_agent(app, admin, mcp_url, tmp_path / "ag") as (_, node_id):
            dy_id = _sync_dy_account(admin, node_id)

            base_now = datetime.now(timezone.utc)
            planned_dt = base_now + timedelta(hours=3)
            resp = admin.post(
                "/api/schedules",
                json={
                    "draft_id": draft["id"],
                    "platform": "抖音",
                    "account_id": dy_id,
                    "planned_at": planned_dt.isoformat(),
                    "mode": "draft",
                    "schedule_mode": "scheduled_draft",
                    "schedule_owner": "server",
                },
            )
            assert resp.status_code == 200, resp.text
            target_id = resp.json()["target_id"]

            # At T + 1h30m (inside 2h window, before planned_at): must NOT push early
            run_publish_service_once(app, now_dt=base_now + timedelta(hours=1, minutes=30))
            assert [c[0] for c in state.calls if c[0] in ("vcat_create_draft", "vcat_publish_draft", "vcat_create_publish_task")] == []

            # At T + 3h01m: pushes to draft only
            assert run_publish_service_once(app, now_dt=base_now + timedelta(hours=3, minutes=1)) is True
            assert [c[0] for c in state.calls].count("vcat_create_draft") == 1
            assert "vcat_publish_draft" not in [c[0] for c in state.calls]

            # Later ticks never trigger real publish
            run_publish_service_once(app, now_dt=base_now + timedelta(hours=3, minutes=20))
            assert "vcat_publish_draft" not in [c[0] for c in state.calls]
            assert "vcat_create_publish_task" not in [c[0] for c in state.calls]
            with app.state.Session() as db:
                assert db.get(PublishTarget, target_id).status == "DRAFT_PUSHED"
    finally:
        mcp_srv.shutdown()


def test_prepublish_failure_retries_twice_never_naked_publishes_and_manual_retry_works(tmp_path):
    mcp_srv, mcp_url, state = start_mock_mcp_server()
    try:
        app, admin, _, _, draft, _, _, _ = _setup_workspace(tmp_path)
        with start_paired_agent(app, admin, mcp_url, tmp_path / "ag") as (_, node_id):
            dy_id = _sync_dy_account(admin, node_id)

            base_now = datetime.now(timezone.utc)
            planned_dt = base_now + timedelta(hours=4)
            resp = admin.post(
                "/api/schedules",
                json={
                    "draft_id": draft["id"],
                    "platform": "抖音",
                    "account_id": dy_id,
                    "planned_at": planned_dt.isoformat(),
                    "mode": "publish",
                    "schedule_owner": "server",
                },
            )
            assert resp.status_code == 200, resp.text
            target_id = resp.json()["target_id"]

            # Fail initial + 2 retries inside window
            state.fail_next_tool = True
            run_publish_service_once(app, now_dt=base_now + timedelta(hours=2, minutes=1))
            with app.state.Session() as db:
                t = db.get(PublishTarget, target_id)
                assert t.status == "RETRYABLE_FAILED"
                assert t.draft_retry_count == 1
                assert t.last_error_stage == "draft"

            state.fail_next_tool = True
            run_publish_service_once(app, now_dt=base_now + timedelta(hours=2, minutes=17))
            with app.state.Session() as db:
                t = db.get(PublishTarget, target_id)
                assert t.status == "RETRYABLE_FAILED"
                assert t.draft_retry_count == 2

            state.fail_next_tool = True
            run_publish_service_once(app, now_dt=base_now + timedelta(hours=2, minutes=33))
            with app.state.Session() as db:
                t = db.get(PublishTarget, target_id)
                assert t.status == "REJECTED"
                assert t.next_draft_retry_at_utc is None

            # Reaching planned_at must NEVER naked-call vcat_create_publish_task or vcat_publish_draft
            run_publish_service_once(app, now_dt=base_now + timedelta(hours=4, minutes=1))
            assert "vcat_create_publish_task" not in [c[0] for c in state.calls]
            assert "vcat_publish_draft" not in [c[0] for c in state.calls]

            # Manual retry from calendar succeeds cleanly
            retry = admin.post(f"/api/ops/calendar/targets/{target_id}/retry-draft")
            assert retry.status_code == 200, retry.text
            assert retry.json()["state"] == "DRAFT_PUSHED"
            assert retry.json()["vendor_draft_id"]
    finally:
        mcp_srv.shutdown()


def test_calendar_reschedule_preserves_ready_draft_and_blocks_published(tmp_path):
    mcp_srv, mcp_url, state = start_mock_mcp_server()
    try:
        app, admin, _, _, draft, _, _, _ = _setup_workspace(tmp_path)
        with start_paired_agent(app, admin, mcp_url, tmp_path / "ag") as (_, node_id):
            dy_id = _sync_dy_account(admin, node_id)

            base_now = datetime.now(timezone.utc)
            planned_dt = base_now + timedelta(hours=5)
            resp = admin.post(
                "/api/schedules",
                json={
                    "draft_id": draft["id"],
                    "platform": "抖音",
                    "account_id": dy_id,
                    "planned_at": planned_dt.isoformat(),
                    "mode": "publish",
                    "schedule_owner": "server",
                },
            )
            assert resp.status_code == 200
            target_id = resp.json()["target_id"]

            # 1. Reschedule while QUEUED (drag_drop) -> recomputes prepublish_at_utc
            new_bj_1 = (planned_dt + timedelta(days=1)).astimezone(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")
            r1 = admin.patch(
                f"/api/ops/calendar/targets/{target_id}/reschedule",
                json={"planned_at_bj": new_bj_1, "source": "drag_drop"},
            )
            assert r1.status_code == 200, r1.text
            with app.state.Session() as db:
                t = db.get(PublishTarget, target_id)
                assert t.prepublish_at_utc is not None
                diff_h = (datetime.fromisoformat(t.planned_at_utc) - datetime.fromisoformat(t.prepublish_at_utc)).total_seconds() / 3600
                assert abs(diff_h - 2.0) < 0.01

            # 2. Push draft at prepublish time
            with app.state.Session() as db:
                t = db.get(PublishTarget, target_id)
                t_plan = datetime.fromisoformat(t.planned_at_utc)
            run_publish_service_once(app, now_dt=t_plan - timedelta(hours=1, minutes=50))
            assert [c[0] for c in state.calls].count("vcat_create_draft") == 1

            # 3. Reschedule while DRAFT_PUSHED (manual_input) -> preserves draft_id and publishes later without re-drafting
            new_bj_2 = (t_plan + timedelta(days=1)).astimezone(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")
            r2 = admin.patch(
                f"/api/ops/calendar/targets/{target_id}/reschedule",
                json={"planned_at_bj": new_bj_2, "source": "manual_input"},
            )
            assert r2.status_code == 200, r2.text
            assert r2.json()["calendar_status"] == "draft_ready"
            assert r2.json()["vcat_draft_id"]

            with app.state.Session() as db:
                t2_plan = datetime.fromisoformat(db.get(PublishTarget, target_id).planned_at_utc)
            run_publish_service_once(app, now_dt=t2_plan + timedelta(minutes=1))
            assert [c[0] for c in state.calls].count("vcat_create_draft") == 1
            assert [c[0] for c in state.calls].count("vcat_publish_draft") == 1

            # 4. Published target rejects reschedule with 409
            r3 = admin.patch(
                f"/api/ops/calendar/targets/{target_id}/reschedule",
                json={"planned_at_bj": new_bj_2, "source": "manual_input"},
            )
            assert r3.status_code == 409
    finally:
        mcp_srv.shutdown()


def test_calendar_filters_imported_posts_dedup_and_healthz(tmp_path):
    mcp_srv, mcp_url, _ = start_mock_mcp_server()
    try:
        app, admin, _, ip, draft, _, _, _ = _setup_workspace(tmp_path)
        with start_paired_agent(app, admin, mcp_url, tmp_path / "ag") as (_, node_id):
            dy_id = _sync_dy_account(admin, node_id)

            base_now = datetime.now(timezone.utc)
            bj_tz = timezone(timedelta(hours=8))
            target_day_dt = base_now + timedelta(days=1)
            target_day_bj = target_day_dt.astimezone(bj_tz).date().isoformat()

            # Scheduled target #1 on target_day
            r_sched = admin.post(
                "/api/schedules",
                json={
                    "draft_id": draft["id"],
                    "platform": "抖音",
                    "account_id": dy_id,
                    "planned_at": target_day_dt.isoformat(),
                    "mode": "publish",
                    "schedule_owner": "server",
                },
            )
            assert r_sched.status_code == 200
            linked_target_id = r_sched.json()["target_id"]

            # Add imported PublishedPosts (3 time formats + 1 linked deduped)
            with app.state.Session.begin() as db:
                xhs_acc = db.query(PlatformAccount).filter(PlatformAccount.vendor_uid == "xhs_001").first()

                # Post linked to scheduled target (should NOT appear twice as imported_post)
                db.add(
                    PublishedPost(
                        id="post_linked",
                        platform="Douyin",
                        account_id=dy_id,
                        ip_id=ip["id"],
                        vendor_uid="dy_001",
                        vendor_post_id="vp_linked",
                        target_id=linked_target_id,
                        title="已关联排期作品",
                        url="https://example.com/linked",
                        publish_status="published",
                        post_time_utc=target_day_dt.isoformat(),
                    )
                )
                # Standalone imported post with naive Beijing string
                p1 = PublishedPost(
                    id="post_imp_bj",
                    platform="Douyin",
                    account_id=dy_id,
                    ip_id=ip["id"],
                    vendor_uid="dy_001",
                    vendor_post_id="vp_bj",
                    title="直接导入作品-北京时间字符串",
                    desc="导入作品文案",
                    url="https://example.com/bj",
                    publish_status="published",
                    post_time_utc=f"{target_day_bj} 14:20:00",
                )
                # Standalone imported post with epoch milliseconds
                epoch_ms = str(int(target_day_dt.timestamp() * 1000))
                p2 = PublishedPost(
                    id="post_imp_ms",
                    platform="XiaoHongShu",
                    account_id=xhs_acc.id,
                    ip_id=ip["id"],
                    vendor_uid="xhs_001",
                    vendor_post_id="vp_ms",
                    title="直接导入作品-毫秒时间戳",
                    url="https://example.com/ms",
                    publish_status="failed",
                    post_time_utc=epoch_ms,
                )
                db.add_all([p1, p2])
                db.flush()
                db.add(
                    MetricSnapshot(
                        id="snap_imp_bj",
                        subject_type="post",
                        subject_id=p1.id,
                        ip_id=ip["id"],
                        observed_date=target_day_bj,
                        metric_type="cumulative",
                        views=1234,
                        likes=56,
                    )
                )

            # Filters endpoint returns accounts only (no promoter_accounts)
            flt = admin.get("/api/ops/calendar/filters").json()
            assert "promoter_accounts" not in flt
            assert any(a["id"] == dy_id for a in flt["accounts"])

            start_d = (target_day_dt - timedelta(days=1)).astimezone(bj_tz).date().isoformat()
            end_d = (target_day_dt + timedelta(days=1)).astimezone(bj_tz).date().isoformat()
            cal_all = admin.get(f"/api/ops/calendar?start_date={start_d}&end_date={end_d}").json()
            ids = [i["id"] for i in cal_all["items"]]
            assert f"target:{linked_target_id}" in ids
            assert "post:post_imp_bj" in ids
            assert "post:post_imp_ms" in ids
            assert "post:post_linked" not in ids  # Deduped against linked PublishTarget
            assert cal_all["summary"]["total"] == 3
            assert cal_all["summary"]["pending"] == 1
            assert cal_all["summary"]["published"] == 1
            assert cal_all["summary"]["failed"] == 1

            # Filter by account_id
            cal_acc = admin.get(
                f"/api/ops/calendar?start_date={start_d}&end_date={end_d}&account_id={dy_id}"
            ).json()
            acc_ids = {i["id"] for i in cal_acc["items"]}
            assert acc_ids == {f"target:{linked_target_id}", "post:post_imp_bj"}

            # Filter by status=published
            cal_pub = admin.get(f"/api/ops/calendar?start_date={start_d}&end_date={end_d}&status=published").json()
            assert [i["id"] for i in cal_pub["items"]] == ["post:post_imp_bj"]
            assert cal_pub["items"][0]["metrics"]["views"] == 1234

            # Imported post timeline endpoint
            post_tl = admin.get("/api/ops/calendar/posts/post_imp_bj/timeline")
            assert post_tl.status_code == 200, post_tl.text
            assert [e["event_type"] for e in post_tl.json()["events"]] == [
                "IMPORTED_POST_PUBLISHED",
                "IMPORTED_POST_SYNCED",
            ]

            # Healthz server responds 200 with service info
            hstate = PublishHealthState()
            hstate.ticks = 3
            hstate.last_tick_at = base_now.isoformat()
            srv = create_health_server(hstate, host="127.0.0.1", port=0)
            th = threading.Thread(target=srv.serve_forever, daemon=True)
            th.start()
            try:
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                with opener.open(f"http://127.0.0.1:{srv.server_port}/healthz", timeout=3) as resp:
                    hdata = json.loads(resp.read().decode("utf-8"))
                assert resp.status == 200
                assert hdata["status"] == "ok"
                assert hdata["service"] == "acquisition-space-publish"
                assert hdata["ticks"] == 3
            finally:
                srv.shutdown()
                srv.server_close()
    finally:
        mcp_srv.shutdown()


def test_scheduler_auto_wakeups_waiting_client_online(tmp_path):
    """When an operator's PC goes offline then reconnects within catchup window, scheduler Step 1.5 resumes automatically."""
    mcp_srv, mcp_url, state = start_mock_mcp_server()
    try:
        app, admin, _, ip, draft, _, _, _ = _setup_workspace(tmp_path)
        with start_paired_agent(app, admin, mcp_url, tmp_path / "ag") as (runner, node_id):
            dy_id = _sync_dy_account(admin, node_id)
            base_now = datetime.now(timezone.utc)
            planned_dt = base_now + timedelta(minutes=30)
            resp = admin.post(
                "/api/schedules",
                json={
                    "draft_id": draft["id"],
                    "platform": "抖音",
                    "account_id": dy_id,
                    "planned_at": planned_dt.isoformat(),
                    "mode": "publish",
                    "schedule_owner": "server",
                },
            )
            assert resp.status_code == 200
            target_id = resp.json()["target_id"]

            # Simulate operator PC offline at prepublish tick
            with app.state.Session.begin() as db:
                n = db.get(ExecutorNode, node_id)
                n.status = "offline"
                n.last_heartbeat_at = "2020-01-01T00:00:00+00:00"

            run_publish_service_once(app, now_dt=base_now + timedelta(minutes=1))
            with app.state.Session() as db:
                t = db.get(PublishTarget, target_id)
                assert t.status == "WAITING_CLIENT_ONLINE"

            # Operator PC comes back online -> heartbeat refreshes -> next tick auto-wakes up and pushes draft!
            runner.heartbeat_once()
            assert run_publish_service_once(app, now_dt=base_now + timedelta(minutes=5)) is True
            with app.state.Session() as db:
                t = db.get(PublishTarget, target_id)
                assert t.status == "DRAFT_PUSHED"
                assert t.vcat_draft_id is not None

            # Now offline again at publish due time -> publish_draft hangs in WAITING_CLIENT_ONLINE -> reconnects -> wakes up & publishes!
            with app.state.Session.begin() as db:
                n = db.get(ExecutorNode, node_id)
                n.status = "offline"
                n.last_heartbeat_at = "2020-01-01T00:00:00+00:00"
            run_publish_service_once(app, now_dt=base_now + timedelta(minutes=31))
            with app.state.Session() as db:
                t = db.get(PublishTarget, target_id)
                assert t.status == "WAITING_CLIENT_ONLINE"

            runner.heartbeat_once()
            assert run_publish_service_once(app, now_dt=base_now + timedelta(minutes=35)) is True
            with app.state.Session() as db:
                t = db.get(PublishTarget, target_id)
                assert t.status == "PUBLISHED"
    finally:
        mcp_srv.shutdown()
