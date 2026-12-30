"""Comprehensive tests for Phases 1-4: 1:1 local companion agent, zero-upload local_path,
multi-format (video/cover2/pics/long-image), publish-options cache, large-video lease renewal,
async IN_PROGRESS callback, batchSource + deep reconcile, and LOCAL_FILE_MISSING fail-fast."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import urllib.error
import urllib.request
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from backend.app.db import AgentCommand, PublishAttempt, PublishTarget
from backend.app.operations.transport import MediaRef, compute_media_lease_seconds
from backend.app.publish_service.scheduler import run_once as run_publish_service_once
from backend.tests.test_operations import _setup_workspace, start_mock_mcp_server, start_paired_agent
from executor.vcat_agent import start_local_helper_server


def _write_fake_mp4(path: Path, payload: bytes = b"demo-video-bytes") -> Path:
    path.write_bytes(b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00" + payload)
    return path


def _write_fake_png(path: Path, extra: bytes = b"0000") -> Path:
    path.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + extra)
    return path


def _http_json(url: str, *, method: str = "POST", headers: dict[str, str] | None = None, body: dict | None = None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    if data is not None and "Content-Type" not in (headers or {}):
        req.add_header("Content-Type", "application/json")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=5) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, dict(resp.headers), json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        return exc.code, dict(exc.headers), json.loads(raw) if raw else {}


def test_local_path_zero_upload_hmac_ticket_and_origin_guard(tmp_path):
    mcp_srv, mcp_url, state = start_mock_mcp_server()
    try:
        app, admin, _, ip, draft, _, _, _ = _setup_workspace(tmp_path / "srv_data")
        # Create an unapproved draft to verify strict approved-draft invariant
        unapproved = admin.post(
            "/api/drafts",
            json={"ip_id": ip["id"], "title": "未批准稿件", "body": "未批准正文内容"},
        ).json()

        local_media_dir = tmp_path / "operator_disk"
        local_media_dir.mkdir()
        local_video = _write_fake_mp4(local_media_dir / "shoot_4k.mp4", b"A" * 4096)
        local_cover = _write_fake_png(local_media_dir / "cover_main.png", b"C1")
        local_cover2 = _write_fake_png(local_media_dir / "cover_second.png", b"C2")

        with start_paired_agent(app, admin, mcp_url, tmp_path / "agent_state") as (runner, node_id):
            accs = {a["vendor_uid"]: a for a in admin.post("/api/ops/accounts/sync", json={"node_id": node_id}).json()["accounts"]}
            dy_id = accs["dy_001"]["id"]
            assert admin.post(f"/api/ops/accounts/{dy_id}/bind", json={"ip_id": ip["id"]}).status_code == 200

            # Issue HMAC local ticket
            tk_resp = admin.post("/api/ops/my-agent/local-ticket", json={})
            assert tk_resp.status_code == 200, tk_resp.text
            ticket_info = tk_resp.json()
            assert ticket_info["node_id"] == node_id
            assert ticket_info["ticket"]

            # Start local helper HTTP server on ephemeral port
            helper_srv = start_local_helper_server(runner, "http://127.0.0.1:8797", port=0)
            assert helper_srv is not None
            base_local = f"http://127.0.0.1:{helper_srv.server_port}"
            try:
                # 1. OPTIONS preflight: allowed origin gets PNA header; evil origin gets 403
                st_ok, hdr_ok, _ = _http_json(
                    f"{base_local}/local/inspect-path",
                    method="OPTIONS",
                    headers={"Origin": "http://127.0.0.1:8797"},
                )
                assert st_ok == 204
                hdr_lower = {k.lower(): v for k, v in hdr_ok.items()}
                assert hdr_lower.get("access-control-allow-private-network") == "true"
                assert hdr_lower.get("access-control-allow-origin") == "http://127.0.0.1:8797"

                st_evil, _, _ = _http_json(
                    f"{base_local}/local/inspect-path",
                    method="OPTIONS",
                    headers={"Origin": "https://evil.example.com"},
                )
                assert st_evil == 403

                # 2. Missing/bad ticket rejected 401; untrusted origin rejected 403
                st_no_tk, _, _ = _http_json(
                    f"{base_local}/local/inspect-path",
                    headers={"Origin": "http://127.0.0.1:8797"},
                    body={"path": str(local_video), "kind": "video"},
                )
                assert st_no_tk == 401

                st_bad_origin, _, _ = _http_json(
                    f"{base_local}/local/inspect-path",
                    headers={"Origin": "https://evil.example.com", "X-Local-Ticket": ticket_info["ticket"]},
                    body={"path": str(local_video), "kind": "video"},
                )
                assert st_bad_origin == 403

                # 3. Valid ticket inspects local video, cover, cover2 cleanly
                st_v, _, ins_v = _http_json(
                    f"{base_local}/local/inspect-path",
                    headers={"Origin": "http://127.0.0.1:8797", "X-Local-Ticket": ticket_info["ticket"]},
                    body={"path": str(local_video), "kind": "video"},
                )
                assert st_v == 200 and len(ins_v["items"]) == 1
                v_item = ins_v["items"][0]
                assert v_item["local_path"] == str(local_video.resolve())
                assert v_item["bytes"] == local_video.stat().st_size
                assert len(v_item["quick_hash"]) == 64

                st_c, _, ins_c = _http_json(
                    f"{base_local}/local/inspect-path",
                    headers={"Origin": "http://127.0.0.1:8797", "X-Local-Ticket": ticket_info["ticket"]},
                    body={"paths": [str(local_cover), str(local_cover2)], "kind": "cover"},
                )
                assert st_c == 200 and len(ins_c["items"]) == 2
            finally:
                helper_srv.shutdown()

            # 4. Unapproved draft MUST be rejected by register-local (strict invariant!)
            assert admin.post(
                "/api/assets/register-local",
                json={"draft_id": unapproved["id"], "asset_type": "video", "items": [v_item]},
            ).status_code == 409
            assert admin.post(
                "/api/assets/register-local",
                json={"asset_type": "video", "items": [v_item]},
            ).status_code == 422

            # 5. Register local video + cover + cover2 onto a new approved draft (zero server disk bytes!)
            docs = admin.get("/api/knowledge").json()
            doc0 = next(x for x in docs if x.get("status") == "verified")
            d2 = admin.post(
                "/api/drafts",
                json={
                    "ip_id": ip["id"],
                    "title": "本机零上传视频稿",
                    "body": "正文内容",
                    "publish_copy": "零上传发布简述",
                    "sources": [{"id": doc0["id"], "hash": doc0["hash"], "title": doc0["title"]}],
                },
            ).json()
            d2 = admin.post(f"/api/drafts/{d2['id']}/approve", json={"version": d2["version"]}).json()

            rv = admin.post(
                "/api/assets/register-local",
                json={"draft_id": d2["id"], "asset_type": "video", "owner_node_id": node_id, "items": [v_item]},
            )
            assert rv.status_code == 200, rv.text
            vid_rec = rv.json()["item"]
            assert vid_rec["storage_mode"] == "local_path"
            assert not (tmp_path / "srv_data" / "assets" / vid_rec["id"]).exists()
            # Server download endpoint rejects local_path with 409
            assert admin.get(f"/api/assets/{vid_rec['id']}/download").status_code == 409

            rc1 = admin.post(
                "/api/assets/register-local",
                json={"draft_id": d2["id"], "asset_type": "cover", "owner_node_id": node_id, "items": [ins_c["items"][0]]},
            )
            rc2 = admin.post(
                "/api/assets/register-local",
                json={"draft_id": d2["id"], "asset_type": "cover2", "owner_node_id": node_id, "items": [ins_c["items"][1]]},
            )
            assert rc1.status_code == 200 and rc2.status_code == 200

            # 6. Schedule & run -> MCP receives exact original local absolute paths (zero copy, not media_cache!)
            planned = (datetime.now(timezone.utc) + timedelta(minutes=30)).isoformat()
            sched_resp = admin.post(
                "/api/schedules",
                json={
                    "draft_id": d2["id"],
                    "platform": "抖音",
                    "account_id": dy_id,
                    "planned_at": planned,
                    "mode": "publish",
                    "content_type": "video",
                    "schedule_owner": "server",
                    "tags": ["#零上传", "大视频测试", "零上传"],  # strips # and dedupes
                    "comment": "欢迎评论区留言交流",
                    "platform_options": {"visibility_type": 1},
                },
            )
            assert sched_resp.status_code == 200, sched_resp.text
            assert run_publish_service_once(app) is True

            draft_calls = [args for name, args in state.calls if name == "vcat_create_draft"]
            assert len(draft_calls) == 1
            call_args = draft_calls[0]
            assert call_args["videoPath"] == str(local_video.resolve())
            assert call_args["cover"] == str(local_cover.resolve())
            assert call_args["cover2"] == str(local_cover2.resolve())
            assert call_args["tags"] == ["零上传", "大视频测试"]
            assert call_args["comment"] == "欢迎评论区留言交流"
            assert call_args["platformOptions"] == {"visibility_type": 1}
            assert list((tmp_path / "agent_state" / "media_cache").iterdir()) == []
    finally:
        mcp_srv.shutdown()


def test_multi_image_and_long_image_reorder_publish_and_wechat_guard(tmp_path):
    mcp_srv, mcp_url, state = start_mock_mcp_server()
    try:
        app, admin, _, ip, _, _, _, _ = _setup_workspace(tmp_path / "srv_data")
        docs = admin.get("/api/knowledge").json()
        doc0 = next(x for x in docs if x.get("status") == "verified")
        pics_draft = admin.post(
            "/api/drafts",
            json={
                "ip_id": ip["id"],
                "title": "小红书多图与长图实测",
                "body": "正文内容",
                "publish_copy": "干货长图整理，建议收藏",
                "sources": [{"id": doc0["id"], "hash": doc0["hash"], "title": doc0["title"]}],
            },
        ).json()
        pics_draft = admin.post(f"/api/drafts/{pics_draft['id']}/approve", json={"version": pics_draft["version"]}).json()

        img_dir = tmp_path / "pics_disk"
        img_dir.mkdir()
        img1 = _write_fake_png(img_dir / "01_slide.png", b"IMG1")
        img2 = _write_fake_png(img_dir / "02_long_vertical.png", b"IMG2_LONG")
        img3 = _write_fake_png(img_dir / "03_summary.png", b"IMG3")

        with start_paired_agent(app, admin, mcp_url, tmp_path / "agent_state") as (_, node_id):
            accs = {a["vendor_uid"]: a for a in admin.post("/api/ops/accounts/sync", json={"node_id": node_id}).json()["accounts"]}
            xhs_id = accs["xhs_001"]["id"]
            assert admin.post(f"/api/ops/accounts/{xhs_id}/bind", json={"ip_id": ip["id"]}).status_code == 200

            reg_resp = admin.post(
                "/api/assets/register-local",
                json={
                    "draft_id": pics_draft["id"],
                    "asset_type": "image",
                    "owner_node_id": node_id,
                    "items": [
                        {"local_path": str(img1), "filename": img1.name, "bytes": img1.stat().st_size},
                        {"local_path": str(img2), "filename": img2.name, "bytes": img2.stat().st_size},
                        {"local_path": str(img3), "filename": img3.name, "bytes": img3.stat().st_size},
                    ],
                },
            )
            assert reg_resp.status_code == 200, reg_resp.text
            img_recs = reg_resp.json()["items"]
            assert len(img_recs) == 3

            # Reorder images: move img3 to first position [img3, img1, img2]
            reorder_resp = admin.patch(
                "/api/assets/reorder",
                json={"draft_id": pics_draft["id"], "asset_ids": [img_recs[2]["id"], img_recs[0]["id"], img_recs[1]["id"]]},
            )
            assert reorder_resp.status_code == 200, reorder_resp.text

            # content-options detects default_content_type == "pics" and ordered images
            co = admin.get(f"/api/schedules/content-options?draft_id={pics_draft['id']}").json()
            assert co["default_content_type"] == "pics"
            assert co["images"] == ["03_summary.png", "01_slide.png", "02_long_vertical.png"]
            assert [x["filename"] for x in co["image_metas"]] == ["03_summary.png", "01_slide.png", "02_long_vertical.png"]

            # Create XiaoHongShu pics draft schedule -> MCP receives images[] (no videoPath!) in exact order
            planned = (datetime.now(timezone.utc) + timedelta(minutes=20)).isoformat()
            sched = admin.post(
                "/api/schedules",
                json={
                    "draft_id": pics_draft["id"],
                    "platform": "小红书",
                    "account_id": xhs_id,
                    "planned_at": planned,
                    "mode": "draft",
                    "content_type": "pics",
                    "schedule_owner": "server",
                    "tags": ["图文干货", "长图实测"],
                    "platform_options": {"privacy_type": 1},
                },
            )
            assert sched.status_code == 200, sched.text
            assert run_publish_service_once(app) is True

            draft_args = state.calls[-2][1] if state.calls[-1][0] == "vcat_list_drafts" else state.calls[-1][1]
            # Find the vcat_create_draft call explicitly
            create_args = next(args for name, args in state.calls if name == "vcat_create_draft")
            assert "videoPath" not in create_args
            assert create_args["images"] == [str(img3.resolve()), str(img1.resolve()), str(img2.resolve())]
            assert create_args["tags"] == ["图文干货", "长图实测"]
            assert create_args["platformOptions"] == {"privacy_type": 1}

            # WeChat rejects local_path cover with 422
            from backend.app.db import PlatformAccount
            with app.state.Session.begin() as db:
                db.add(PlatformAccount(id="wx_guard_1", node_id=node_id, vendor_uid="gzh_g1", platform="GongZhongHao", platform_name="公众号", nickname="测试公众号", ip_id=ip["id"], team_id=None, login_status="登录有效"))
            assert admin.post(
                "/api/assets/register-local",
                json={"draft_id": pics_draft["id"], "asset_type": "cover", "owner_node_id": node_id, "items": [{"local_path": str(img1), "filename": img1.name, "bytes": img1.stat().st_size}]},
            ).status_code == 200
            wx_bad = admin.post(
                "/api/schedules",
                json={"draft_id": pics_draft["id"], "platform": "公众号", "account_id": "wx_guard_1", "planned_at": planned, "mode": "draft"},
            )
            assert wx_bad.status_code == 422
            assert "服务端" in wx_bad.json()["detail"]
    finally:
        mcp_srv.shutdown()


def test_publish_options_24h_cache_and_refresh(tmp_path):
    mcp_srv, mcp_url, state = start_mock_mcp_server()
    try:
        app, admin, _, _, _, _, _, _ = _setup_workspace(tmp_path / "srv_data")
        with start_paired_agent(app, admin, mcp_url, tmp_path / "agent_state"):
            r1 = admin.get("/api/ops/publish-options/Douyin")
            assert r1.status_code == 200
            d1 = r1.json()
            assert d1["source"] == "live"
            assert d1["supports_cover2"] is True
            assert any(f["name"] == "visibility_type" for f in d1["high_freq_fields"])
            assert sum(1 for n, _ in state.calls if n == "vcat_get_publish_options") == 1

            # Second call hits 24h DB cache without hitting MCP again
            r2 = admin.get("/api/ops/publish-options/Douyin")
            assert r2.status_code == 200 and r2.json()["source"] == "cache"
            assert sum(1 for n, _ in state.calls if n == "vcat_get_publish_options") == 1

            # Explicit refresh=1 bypasses cache
            r3 = admin.get("/api/ops/publish-options/Douyin?refresh=1")
            assert r3.status_code == 200 and r3.json()["source"] == "live"
            assert sum(1 for n, _ in state.calls if n == "vcat_get_publish_options") == 2

            # WeChat returns built-in draft_box_only schema without MCP
            wx = admin.get("/api/ops/publish-options/GongZhongHao").json()
            assert wx["mcp_supported"] is False and wx["contentTypes"] == ["wechat_draft"]
    finally:
        mcp_srv.shutdown()


def test_local_file_missing_fail_fast_and_republish_local_path(tmp_path):
    mcp_srv, mcp_url, state = start_mock_mcp_server()
    try:
        app, admin, _, ip, _, _, _, _ = _setup_workspace(tmp_path / "srv_data")
        docs = admin.get("/api/knowledge").json()
        doc0 = next(x for x in docs if x.get("status") == "verified")
        d = admin.post(
            "/api/drafts",
            json={
                "ip_id": ip["id"],
                "title": "本机缺失恢复验证",
                "body": "正文内容",
                "publish_copy": "缺失测试简述",
                "sources": [{"id": doc0["id"], "hash": doc0["hash"], "title": doc0["title"]}],
            },
        ).json()
        d = admin.post(f"/api/drafts/{d['id']}/approve", json={"version": d["version"]}).json()
        local_video = _write_fake_mp4(tmp_path / "ephemeral.mp4", b"DATA")

        with start_paired_agent(app, admin, mcp_url, tmp_path / "agent_state") as (_, node_id):
            accs = {a["vendor_uid"]: a for a in admin.post("/api/ops/accounts/sync", json={"node_id": node_id}).json()["accounts"]}
            dy_id = accs["dy_001"]["id"]
            admin.post(f"/api/ops/accounts/{dy_id}/bind", json={"ip_id": ip["id"]})

            assert admin.post(
                "/api/assets/register-local",
                json={"draft_id": d["id"], "asset_type": "video", "owner_node_id": node_id, "items": [{"local_path": str(local_video), "filename": local_video.name, "bytes": local_video.stat().st_size}]},
            ).status_code == 200

            planned = (datetime.now(timezone.utc) + timedelta(minutes=30)).isoformat()
            sched = admin.post(
                "/api/schedules",
                json={"draft_id": d["id"], "platform": "抖音", "account_id": dy_id, "planned_at": planned, "mode": "publish", "schedule_owner": "server"},
            ).json()

            # Delete local file BEFORE agent executes -> must fail fast with LOCAL_FILE_MISSING (no auto-retry!)
            local_video.unlink()
            assert run_publish_service_once(app) is True
            tasks = admin.get("/api/ops/publish-tasks").json()
            att = next(t for t in tasks if t["id"] == sched["publish_task_id"])
            assert att["state"] == "REJECTED"
            assert att["error_class"] == "LOCAL_FILE_MISSING"
            with app.state.Session() as db:
                t_row = db.get(PublishTarget, att["target_id"])
                assert t_row.next_draft_retry_at_utc is None

            # Restore local file -> republish_attempt succeeds (proving old .is_file() server-disk bug is fixed!)
            _write_fake_mp4(local_video, b"DATA")
            repub = admin.post(f"/api/ops/publish-tasks/{att['id']}/republish")
            assert repub.status_code == 200, repub.text
            assert repub.json()["state"] == "PUBLISHED"
    finally:
        mcp_srv.shutdown()


def test_large_video_dynamic_lease_progress_renewal_async_in_progress_and_deep_reconcile(tmp_path):
    # 1. Dynamic lease calculation
    assert compute_media_lease_seconds([]) == 300
    assert compute_media_lease_seconds([MediaRef(asset_id="a", sha256="x", filename="big.mp4", bytes=300 * 1024 * 1024)]) == 660
    assert compute_media_lease_seconds([MediaRef(asset_id="a", sha256="x", filename="huge.mp4", bytes=2000 * 1024 * 1024)]) == 1500

    mcp_srv, mcp_url, state = start_mock_mcp_server()
    try:
        app, admin, _, ip, draft, vid, cov, sched = _setup_workspace(tmp_path / "srv_data")
        pair = admin.post("/api/ops/nodes/pair-code", json={"label": "大视频测试机"}).json()
        from executor.vcat_agent import VcatAgentRunner
        runner = VcatAgentRunner(
            server_url="http://testserver",
            mcp_url=mcp_url,
            mcp_token="mock-mcp-token-secret",
            state_dir=tmp_path / "ag_manual",
            min_interval_sec=0.0,
            poll_wait=0.0,
            server_http_client=TestClient(app),
        )
        reg = runner.register(pair["pair_code"], "大视频测试机")
        node_id = reg["node_id"]
        runner.heartbeat_once()

        # Sync accounts with one quick manual poll thread
        import threading
        stop_sync = threading.Event()
        def _once_poll():
            while not stop_sync.is_set():
                if runner.poll_once():
                    break
        th_s = threading.Thread(target=_once_poll, daemon=True)
        th_s.start()
        accs = {a["vendor_uid"]: a for a in admin.post("/api/ops/accounts/sync", json={"node_id": node_id}).json()["accounts"]}
        stop_sync.set()
        th_s.join(timeout=2)
        dy_id = accs["dy_001"]["id"]
        admin.post(f"/api/ops/accounts/{dy_id}/bind", json={"ip_id": ip["id"]})

        # 2. Simulate 45s sync timeout while Agent has leased command & sends /progress renewal -> stays SUBMITTING (IN_PROGRESS!)
        leased_action: dict[str, str] = {}
        progress_reported = threading.Event()
        c_slow = TestClient(app)

        def _slow_agent():
            import time
            for _ in range(200):
                p = c_slow.post("/internal/agents/poll", headers={"Authorization": f"Bearer {runner.node_secret}"}, json={}).json()
                if p.get("command"):
                    aid = p["command"]["action_id"]
                    leased_action["action_id"] = aid
                    # Send /progress heartbeat to extend lease and update verification_detail
                    pr = c_slow.post(
                        f"/internal/agents/commands/{aid}/progress",
                        headers={"Authorization": f"Bearer {runner.node_secret}"},
                        json={"phase": "downloading", "message": "大视频流式拉取 250 MB / 50%", "downloaded_bytes": 250_000_000, "total_bytes": 500_000_000, "extend_lease_sec": 420},
                    )
                    assert pr.status_code == 200
                    progress_reported.set()
                    break
                time.sleep(0.02)

        th_slow = threading.Thread(target=_slow_agent, daemon=True)
        th_slow.start()

        # Shrink sync_wait_sec to 2.0s so wait elapses after Agent leases command & posts /progress even under heavy parallel load
        orig_exec = app.state.ops_service._execute_mcp
        def _fast_wait_exec(*args, **kwargs):
            kwargs["sync_wait_sec"] = 2.0
            return orig_exec(*args, **kwargs)

        with patch.object(app.state.ops_service, "_execute_mcp", side_effect=_fast_wait_exec):
            disp = admin.post(f"/api/ops/schedules/{sched['id']}/dispatch", json={"account_id": dy_id, "mode": "publish"})
        th_slow.join(timeout=5)
        assert progress_reported.is_set(), "slow agent did not report /progress in time"
        assert disp.status_code == 200, disp.text
        att_in_prog = disp.json()
        assert att_in_prog["state"] == "SUBMITTING"  # NOT prematurely UNKNOWN!
        assert "250 MB" in (att_in_prog["verification_detail"] or "")
        assert att_in_prog["last_progress_at"] is not None

        # 3. Agent finishes asynchronously -> submit_result triggers handle_async_command_result -> transitions out of SUBMITTING
        action_id = leased_action["action_id"]
        c_ag = TestClient(app)
        res_post = c_ag.post(
            f"/internal/agents/commands/{action_id}/result",
            headers={"Authorization": f"Bearer {runner.node_secret}"},
            json={"ok": True, "status": "SUCCEEDED", "payload": {"localId": "async_big_vid_1"}},
        )
        assert res_post.status_code == 200
        # Crash-safe catchup guarantees finalization even if background thread races
        app.state.ops_service.reconcile_finished_submitting_commands()
        with app.state.Session() as db:
            att_after = db.get(PublishAttempt, att_in_prog["id"])
            assert att_after.state == "PUBLISHING"
            assert att_after.vendor_local_id == "async_big_vid_1"

        # 4. Reconcile when task is not yet in vcat_list_publish_tasks -> stays verifying (NOT premature unverified after 4 tries!)
        with start_paired_agent(app, admin, mcp_url, tmp_path / "ag_rec") as (_, node_id_2):
            # Re-point account to newly paired active node
            with app.state.Session.begin() as db:
                from backend.app.db import PlatformAccount
                db.get(PlatformAccount, dy_id).node_id = node_id_2
                db.get(PublishAttempt, att_in_prog["id"]).node_id = node_id_2
            state.publish_tasks.clear()
            for _ in range(4):
                r_miss = admin.post(f"/api/ops/publish-tasks/{att_in_prog['id']}/reconcile")
                assert r_miss.status_code == 200
                assert r_miss.json()["verification_status"] == "verifying"

            # Verify batchSource was queried first
            batch_queries = [args for name, args in state.calls if name == "vcat_list_publish_tasks" and args.get("batchSource")]
            assert len(batch_queries) >= 1

            # 5. Deep reconcile (?deep=true) matches published post in vcat_list_posts and backfills PUBLISHED!
            with app.state.Session.begin() as db:
                t_row = db.get(PublishTarget, att_in_prog["target_id"])
                snap = dict(t_row.approved_snapshot_json or {})
                snap["title"] = "小红书实测作品"  # matches mock vcat_list_posts title
                t_row.approved_snapshot_json = snap
                att_row = db.get(PublishAttempt, att_in_prog["id"])
                att_row.submit_started_at = "2026-11-26T01:55:00+00:00"
            r_deep = admin.post(f"/api/ops/publish-tasks/{att_in_prog['id']}/reconcile?deep=true")
            assert r_deep.status_code == 200, r_deep.text
            deep_data = r_deep.json()
            assert deep_data["state"] == "PUBLISHED"
            assert deep_data["platform_post_id"] == "xhs_post_1"
            assert deep_data["evidence_url"] == "https://www.xiaohongshu.com/explore/123"
            assert deep_data["verification_status"] == "confirmed_success"
    finally:
        mcp_srv.shutdown()
