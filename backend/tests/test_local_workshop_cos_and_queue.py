"""Tests for Tencent COS driver security, admin-role access (not just username 'admin'),
local async queue, batch multi-platform render-final, and scheduled publishing."""
from __future__ import annotations

import hashlib
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient

from app.db import ExecutorNode, User, now, uid
from app.local_workshop.demo_storage import S3CompatibleOssDemoStorage
from app.main import create_app
from app.security import password_hash


def _seed_env(tmp_path: Path):
    app = create_app(tmp_path / "data")
    ts = now()
    with app.state.Session.begin() as db:
        # Second admin account with a non-'admin' username to verify role-based access!
        admin2 = User(
            id=uid(),
            username="ops_admin_02",
            name="运营管理员",
            role="admin",
            password_hash=password_hash("AdminPass2026!"),
            active=True,
        )
        member = User(
            id=uid(),
            username="normal_member_01",
            name="普通队员",
            role="member",
            password_hash=password_hash("MemberPass2026!"),
            active=True,
        )
        db.add(admin2)
        db.add(member)
        db.add(
            ExecutorNode(
                id="node-queue-test",
                name="测试本机节点",
                node_scope="client_local",
                owner_user_id=admin2.id,
                transport_mode="agent_relay",
                secret_hash=hashlib.sha256(b"test-secret").hexdigest(),
                status="online",
                vcat_version="3.7.0",
                last_heartbeat_at=ts,
                capabilities_json={"supports_local_workshop": True, "platform_key": "macos_arm64", "installed_packs": {}},
            )
        )
    return app


def test_cos_presign_security_and_transport_modes():
    cos = S3CompatibleOssDemoStorage(
        endpoint="",
        bucket="huoke-workshop-1303033034",
        access_key="AKID_TEST",
        secret_key="SK_TEST",
        region="ap-beijing",
        browser_direct_upload=True,
    )
    assert cos.is_tencent_cos is True
    assert cos.host == "huoke-workshop-1303033034.cos.ap-beijing.myqcloud.com"

    # Browser on CORS-enabled standard COS bucket -> direct COS PUT (no forbidden Content-Length in JS headers, signed in URL)
    b_res = cos.issue_presigned_upload(
        skill_id="workshop-social-card-local",
        filename="demo.png",
        content_type="image/png",
        size_bytes=12345,
        user_id="u1",
        for_native_client=False,
    )
    assert b_res["storage_mode"] == "oss"
    assert b_res["upload_transport"] == "cos_direct"
    assert "huoke-workshop-1303033034.cos.ap-beijing.myqcloud.com" in b_res["upload_url"]
    assert "Content-Length" not in b_res["headers"]
    assert "content-length%3Bcontent-type%3Bhost" in b_res["upload_url"]

    # Fallback mode when CORS disabled -> server proxy to COS
    cos_nocors = S3CompatibleOssDemoStorage(
        endpoint="",
        bucket="huoke-workshop-1303033034",
        access_key="AKID_TEST",
        secret_key="SK_TEST",
        region="ap-beijing",
        browser_direct_upload=False,
    )
    p_res = cos_nocors.issue_presigned_upload(
        skill_id="workshop-social-card-local",
        filename="demo.png",
        content_type="image/png",
        size_bytes=12345,
        user_id="u1",
        for_native_client=False,
    )
    assert p_res["upload_transport"] == "server_proxy_to_cos"

    # Native client (vcat_agent) -> direct COS presigned PUT with Content-Length + Content-Type locked
    n_res = cos.issue_presigned_upload(
        skill_id="workshop-social-card-local",
        filename="demo.mp4",
        content_type="video/mp4",
        size_bytes=54321,
        user_id="u1",
        for_native_client=True,
    )
    assert n_res["upload_transport"] == "cos_direct"
    assert "huoke-workshop-1303033034.cos.ap-beijing.myqcloud.com" in n_res["upload_url"]
    assert n_res["headers"]["Content-Length"] == "54321"
    assert "content-length%3Bcontent-type%3Bhost" in n_res["upload_url"]

    # Presigned GET with attachment filename
    dl_url = cos.presign_get_url("workshop-agent-installers/AcquisitionAgent-macOS-arm64.pkg", attachment_filename="AcquisitionAgent-macOS-arm64.pkg")
    assert "response-content-disposition" in dl_url
    assert "q-signature=" in dl_url

    # Reject dangerous file types (.html / .svg)
    try:
        cos.issue_presigned_upload(
            skill_id="s1",
            filename="evil.html",
            content_type="text/html",
            size_bytes=100,
            user_id="u1",
        )
        raise AssertionError("Expected 422 for .html upload")
    except Exception as exc:
        assert "安全限制" in str(exc)


def test_admin_role_queue_batch_final_and_scheduled_publish(tmp_path: Path):
    app = _seed_env(tmp_path)

    # 1. Normal member CAN access 内容创作（试用） endpoints (overview/queue/inputs/jobs) with own-data isolation,
    #    but CANNOT access admin-only Skill Studio / COS catalog / pack ops (403)!
    c_mem = TestClient(app)
    assert c_mem.post("/api/auth/login", json={"username": "normal_member_01", "password": "MemberPass2026!"}).status_code == 200
    mem_ov = c_mem.get("/api/admin/local-workshop/overview")
    assert mem_ov.status_code == 200, mem_ov.text
    assert mem_ov.json()["downloads_catalog"] == {}
    assert c_mem.get("/api/admin/local-workshop/queue").status_code == 200
    assert c_mem.get("/api/admin/local-workshop/inputs").status_code == 200
    assert c_mem.get("/api/admin/local-workshop/downloads/catalog").status_code == 403
    assert c_mem.get("/api/admin/local-workshop/studio/skills").status_code == 403
    assert c_mem.post("/api/admin/local-workshop/packs/bootstrap", json={"force": False}).status_code == 403

    # Member can create & view their own cloud creation job
    mj = c_mem.post(
        "/api/admin/local-workshop/jobs",
        json={
            "skill_id": "workshop-text-kb-enrich",
            "title": "普通队员重疾险创作测试",
            "source_text": "30岁新手宝妈买重疾险需要注意哪三点？",
        },
    )
    assert mj.status_code == 200, mj.text
    m_jid = mj.json()["job_id"]
    assert c_mem.get(f"/api/admin/local-workshop/jobs/{m_jid}").status_code == 200

    # 2. Non-'admin' username with role='admin' CAN access everything!
    c_adm = TestClient(app)
    assert c_adm.post("/api/auth/login", json={"username": "ops_admin_02", "password": "AdminPass2026!"}).status_code == 200
    ov = c_adm.get("/api/admin/local-workshop/overview")
    assert ov.status_code == 200
    assert "downloads_catalog" in ov.json()

    # 3. Enqueue 2 hybrid demo jobs asynchronously -> verify queue positions #1, #2
    j1 = c_adm.post(
        "/api/admin/local-workshop/jobs",
        json={
            "skill_id": "workshop-social-card-local",
            "node_id": "node-queue-test",
            "title": "队列测试任务一",
            "source_text": "第一条保险科普要点。\n第二条保险科普要点。",
            "render_tier": "demo",
            "auto_install_packs": False,
        },
    )
    assert j1.status_code == 200, j1.text
    j1_id = j1.json()["job_id"]

    # Member CANNOT view or cancel admin's job, nor dispatch to admin's private node (403)
    assert c_mem.get(f"/api/admin/local-workshop/jobs/{j1_id}").status_code == 403
    assert c_mem.post(f"/api/admin/local-workshop/jobs/{j1_id}/cancel").status_code == 403
    assert c_mem.post(
        "/api/admin/local-workshop/jobs",
        json={"skill_id": "workshop-social-card-local", "node_id": "node-queue-test", "title": "越权节点", "source_text": "test"},
    ).status_code == 403

    j2 = c_adm.post(
        "/api/admin/local-workshop/jobs",
        json={
            "skill_id": "workshop-social-card-local",
            "node_id": "node-queue-test",
            "title": "队列测试任务二",
            "source_text": "第三条保险科普要点。",
            "render_tier": "demo",
            "auto_install_packs": False,
        },
    )
    assert j2.status_code == 200, j2.text
    j2_id = j2.json()["job_id"]

    q = c_adm.get("/api/admin/local-workshop/queue").json()
    assert q["summary"]["queued_count"] == 2
    assert [x["job_id"] for x in q["queued"]] == [j1_id, j2_id]
    assert [x["queue_position"] for x in q["queued"]] == [1, 2]

    # 4. Batch multi-platform final render from j1 -> adds 2 more queued jobs (total 4 queued)
    bf = c_adm.post(
        "/api/admin/local-workshop/jobs/batch-render-final",
        json={
            "job_id": j1_id,
            "platform_presets": ["xhs_cards_3x4", "moments_square_1x1"],
            "auto_install_packs": False,
        },
    )
    assert bf.status_code == 200, bf.text
    assert bf.json()["count"] == 2
    q2 = c_adm.get("/api/admin/local-workshop/queue").json()
    assert q2["summary"]["queued_count"] == 4

    # 5. Cancel one queued job -> queued count drops to 3
    assert c_adm.post(f"/api/admin/local-workshop/jobs/{j2_id}/cancel").status_code == 200
    q3 = c_adm.get("/api/admin/local-workshop/queue").json()
    assert q3["summary"]["queued_count"] == 3

    # 6. Run a cloud_only job (succeeds immediately) and schedule publish + cancel
    cj = c_adm.post(
        "/api/admin/local-workshop/jobs",
        json={
            "skill_id": "workshop-text-kb-enrich",
            "title": "重疾险保额定时发布测试",
            "source_text": "35岁家庭经济支柱买重疾险应该怎么测算保额？",
        },
    )
    assert cj.status_code == 200
    c_jid = cj.json()["job_id"]

    sp = c_adm.post(
        f"/api/admin/local-workshop/jobs/{c_jid}/schedule-publish",
        json={
            "platform": "xiaohongshu",
            "planned_at": "2026-12-25T09:30",
            "title": "圣诞重疾险干货",
        },
    )
    assert sp.status_code == 200, sp.text
    sched_id = sp.json()["schedule_id"]
    assert sp.json()["status"] == "scheduled"
    assert sp.json()["content_type"] == "article"
    assert sp.json()["content_type_label"] == "纯文本 / 文章"

    # 7. Demo preview jobs cannot be scheduled for publishing (returns 409)
    from app.db import Record
    with app.state.Session.begin() as db:
        j1_row = db.get(Record, j1_id)
        payload = dict(j1_row.payload or {})
        payload["status"] = "succeeded"
        j1_row.payload = payload
    sp_demo = c_adm.post(
        f"/api/admin/local-workshop/jobs/{j1_id}/schedule-publish",
        json={
            "platform": "xiaohongshu",
            "planned_at": "2026-12-25T10:00",
            "title": "不应允许发布预览小样",
        },
    )
    assert sp_demo.status_code == 409, sp_demo.text

    listed = c_adm.get("/api/admin/local-workshop/scheduled-publishes").json()["items"]
    assert any(x["schedule_id"] == sched_id for x in listed)

    cancelled = c_adm.post(f"/api/admin/local-workshop/scheduled-publishes/{sched_id}/cancel").json()
    assert cancelled["status"] == "cancelled"
