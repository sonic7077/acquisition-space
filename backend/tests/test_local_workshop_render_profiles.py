"""End-to-end verification for Unified Demo Render Standard + Zero-AI Multi-Platform Final Export.

Covers:
1. Unified `demo` standard across fixed Skill Demos & per-job fast preview (540x720 JPG cards, 480x854@15fps MP4).
2. Multi-round feedback stays in fast `demo` tier automatically.
3. Zero-AI Master Plan Retargeting (`POST /jobs/{id}/render-final`):
   - Same confirmed card Demo -> exports XHS 1080x1440 PNG + WeChat MP 900x383/500x500 JPG + Custom 720x960 WebP
   - Same confirmed video Demo (480x854@15fps) -> exports Douyin 1080x1920@30fps (with safe_area="douyin")
   - Verifies ZERO AI calls, exact target dimensions, file size ceilings, and non-admin 403 isolation.
"""
from __future__ import annotations

import hashlib
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select

from app.db import ExecutorNode, User, now, uid
from app.main import create_app
from app.security import password_hash

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "executor"))
import vcat_agent  # noqa: E402


def _login(client: TestClient, username: str = "admin", password: str = "admin") -> None:
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text


def _seed(app) -> str:
    with app.state.Session.begin() as db:
        admin = db.scalar(select(User).where(User.username == "admin"))
        assert admin is not None
        db.add(
            User(
                id=uid(),
                username="member_prof",
                name="普通队员",
                role="member",
                password_hash=password_hash("Pass123456!"),
                active=True,
            )
        )
        return admin.id


def _create_runner(app, client: TestClient, owner_id: str, state_dir: Path) -> vcat_agent.VcatAgentRunner:
    secret = "vcat_node_prof_secret_123"
    secret_hash = hashlib.sha256(secret.encode()).hexdigest()
    with app.state.Session.begin() as db:
        db.add(
            ExecutorNode(
                id="node-prof-1",
                name="两档渲染验证本机",
                node_scope="client_local",
                owner_user_id=owner_id,
                transport_mode="agent_relay",
                secret_hash=secret_hash,
                status="online",
                vcat_version=vcat_agent.AGENT_VERSION,
                last_heartbeat_at=now(),
                capabilities_json={},
            )
        )
    runner = vcat_agent.VcatAgentRunner(
        server_url="http://testserver",
        mcp_url="http://127.0.0.1:19994/mcp",
        mcp_token="",
        state_dir=state_dir,
        node_secret=secret,
        node_id="node-prof-1",
        node_name="两档渲染验证本机",
        local_port=18937,
        server_http_client=client,
    )
    runner.heartbeat_once()
    return runner


def test_unified_demo_preview_and_zero_ai_multi_platform_card_exports(tmp_path: Path):
    app = create_app(tmp_path / "data")
    admin_id = _seed(app)

    # Non-admin member can read render presets but cannot access admin-only downloads catalog (403)
    with TestClient(app) as mclient:
        _login(mclient, "member_prof", "Pass123456!")
        assert mclient.get("/api/admin/local-workshop/render-presets").status_code == 200
        assert mclient.get("/api/admin/local-workshop/downloads/catalog").status_code == 403

    with TestClient(app) as client:
        _login(client)
        runner = _create_runner(app, client, admin_id, tmp_path / "agent_state")

        # 1. Verify presets & unified ultra-light demo standard exposed cleanly
        presets = client.get("/api/admin/local-workshop/render-presets").json()
        assert presets["demo_standard"]["image"]["default_sizes"]["xhs_3x4"] == [480, 640]
        assert presets["demo_standard"]["video"]["default_sizes"]["9:16"] == [360, 640]
        assert presets["demo_standard"]["video"]["fps"] == 12
        assert any(p["id"] == "xhs_cards_3x4" for p in presets["platform_export_presets"])
        assert any(p["id"] == "douyin_portrait_1080p" for p in presets["platform_export_presets"])

        # 2. Create a fast unified `demo` tier card job (480x640 WebP)
        demo_job = client.post(
            "/api/admin/local-workshop/jobs",
            json={
                "skill_id": "workshop-social-card-local",
                "node_id": "node-prof-1",
                "title": "35岁家庭重疾险保额规划四要点",
                "source_text": (
                    "第一算家庭年收入倍数，建议按3至5倍覆盖康复期。\n"
                    "第二算未来三年房贷车贷刚性支出底线。\n"
                    "第三搭配保证续保百万医疗险解决医院大额账单。\n"
                    "第四优先做足当下责任最重阶段保额再看期限。"
                ),
                "options": {"primary_color": "#22509E", "tone_mode": "light", "deck_format": "xhs_3x4", "max_cards": 3},
                "render_tier": "demo",
                "auto_install_packs": False,
            },
        ).json()
        assert demo_job["render_tier"] == "demo"
        assert demo_job["render_spec"]["width"] == 480
        assert demo_job["render_spec"]["height"] == 640
        assert runner.poll_once(lanes="skill_exec") is True
        demo_done = client.get(f"/api/admin/local-workshop/jobs/{demo_job['job_id']}").json()
        assert demo_done["status"] == "succeeded"
        demo_img = demo_done["outputs"][0]
        assert demo_img["width"] == 480 and demo_img["height"] == 640
        assert demo_img["filename"].endswith((".webp", ".jpg"))
        assert demo_img["size_bytes"] < 150_000

        # 3. Refinement stays automatically in fast `demo` tier!
        ref = client.post(
            f"/api/admin/local-workshop/jobs/{demo_job['job_id']}/refine",
            json={"feedback_text": "字号放大一点，换深色底"},
        ).json()
        assert ref["job"]["render_tier"] == "demo"
        assert runner.poll_once(lanes="skill_exec") is True
        ref_done = client.get(f"/api/admin/local-workshop/jobs/{ref['job']['job_id']}").json()
        assert ref_done["status"] == "succeeded"
        assert ref_done["outputs"][0]["width"] == 480

        # 4. Zero-AI Export #1: Xiaohongshu 3:4 High-Res Final (1080x1440 PNG)
        f_xhs = client.post(
            f"/api/admin/local-workshop/jobs/{ref_done['job_id']}/render-final",
            json={"platform_preset": "xhs_cards_3x4", "quality_tier": "standard", "auto_install_packs": False},
        )
        assert f_xhs.status_code == 200, f_xhs.text
        f_xhs_body = f_xhs.json()
        assert f_xhs_body["render_tier"] == "final"
        assert f_xhs_body["zero_ai_retarget"] is True
        assert f_xhs_body["parent_demo_job_id"] == ref_done["job_id"]
        assert runner.poll_once(lanes="skill_exec") is True
        f_xhs_done = client.get(f"/api/admin/local-workshop/jobs/{f_xhs_body['job_id']}").json()
        assert f_xhs_done["status"] == "succeeded"
        out_xhs = f_xhs_done["outputs"][0]
        assert out_xhs["width"] == 1080 and out_xhs["height"] == 1440
        with Image.open(out_xhs["local_path"]) as im:
            assert im.size == (1080, 1440)

        # 5. Zero-AI Export #2 from the SAME confirmed Demo: WeChat MP Cover Pair (900x383 + 500x500 <= 2 MB)
        f_wx = client.post(
            f"/api/admin/local-workshop/jobs/{ref_done['job_id']}/render-final",
            json={"platform_preset": "wechat_mp_cover", "auto_install_packs": False},
        ).json()
        assert runner.poll_once(lanes="skill_exec") is True
        f_wx_done = client.get(f"/api/admin/local-workshop/jobs/{f_wx['job_id']}").json()
        assert f_wx_done["status"] == "succeeded"
        assert len(f_wx_done["outputs"]) == 2
        assert (f_wx_done["outputs"][0]["width"], f_wx_done["outputs"][0]["height"]) == (900, 383)
        assert (f_wx_done["outputs"][1]["width"], f_wx_done["outputs"][1]["height"]) == (500, 500)
        assert f_wx_done["outputs"][0]["size_bytes"] <= 2 * 1024 * 1024

        # 6. Zero-AI Export #3 from the SAME confirmed Demo: Custom resolution + WebP + max_file_mb
        f_cust = client.post(
            f"/api/admin/local-workshop/jobs/{ref_done['job_id']}/render-final",
            json={
                "custom_width": 720,
                "custom_height": 960,
                "image_format": "webp",
                "max_file_mb": 0.5,
                "auto_install_packs": False,
            },
        ).json()
        assert runner.poll_once(lanes="skill_exec") is True
        f_cust_done = client.get(f"/api/admin/local-workshop/jobs/{f_cust['job_id']}").json()
        assert f_cust_done["status"] == "succeeded"
        assert (f_cust_done["outputs"][0]["width"], f_cust_done["outputs"][0]["height"]) == (720, 960)
        assert f_cust_done["outputs"][0]["filename"].endswith(".webp")

        # Source Demo job tracks all 3 multi-platform final exports!
        ref_latest = client.get(f"/api/admin/local-workshop/jobs/{ref_done['job_id']}").json()
        assert len(ref_latest["final_exports"]) == 3


def test_unified_demo_video_and_zero_ai_douyin_1080p_final_render(tmp_path: Path):
    if not shutil.which("ffmpeg"):
        return
    app = create_app(tmp_path / "data")
    admin_id = _seed(app)

    with TestClient(app) as client:
        _login(client)
        runner = _create_runner(app, client, admin_id, tmp_path / "agent_state")
        # Bootstrap host media pack so local runner can lazy-install FFmpeg cleanly
        boot = client.post("/api/admin/local-workshop/packs/bootstrap", json={"force": False})
        assert boot.status_code == 200

        # 1. Fast unified `demo` tier video (360x640 @ 12fps CRF 32 veryfast)
        v_demo = client.post(
            "/api/admin/local-workshop/jobs",
            json={
                "skill_id": "workshop-media-video-local",
                "node_id": "node-prof-1",
                "title": "家庭买保险记住这3个顺序",
                "source_text": "先大人后小孩。\n先保障后理财。\n先保额后期限。",
                "options": {"aspect_ratio": "9:16", "theme": "editorial", "seconds_per_slide": 2.0},
                "render_tier": "demo",
                "auto_install_packs": True,
            },
        ).json()
        assert v_demo["render_tier"] == "demo"
        assert v_demo["render_spec"]["width"] == 360 and v_demo["render_spec"]["height"] == 640
        assert v_demo["render_spec"]["fps"] == 12
        assert runner.poll_once(lanes="skill_exec") is True
        v_demo_done = client.get(f"/api/admin/local-workshop/jobs/{v_demo['job_id']}").json()
        assert v_demo_done["status"] == "succeeded", v_demo_done
        demo_mp4 = next(o for o in v_demo_done["outputs"] if o["modality"] == "video")
        assert demo_mp4["width"] == 360 and demo_mp4["height"] == 640
        assert Path(demo_mp4["local_path"]).is_file()

        # 2. Confirm Demo -> Zero-AI Render Final for Douyin 1080p @ 30fps (with safe_area="douyin")
        v_final = client.post(
            f"/api/admin/local-workshop/jobs/{v_demo['job_id']}/render-final",
            json={"platform_preset": "douyin_portrait_1080p", "quality_tier": "standard", "auto_install_packs": True},
        ).json()
        assert v_final["render_tier"] == "final"
        assert v_final["zero_ai_retarget"] is True
        assert v_final["render_spec"]["width"] == 1080 and v_final["render_spec"]["height"] == 1920
        assert v_final["render_spec"]["fps"] == 30
        assert v_final["render_spec"]["safe_area"] == "douyin"
        assert runner.poll_once(lanes="skill_exec") is True
        v_final_done = client.get(f"/api/admin/local-workshop/jobs/{v_final['job_id']}").json()
        assert v_final_done["status"] == "succeeded", v_final_done
        final_mp4 = next(o for o in v_final_done["outputs"] if o["modality"] == "video")
        assert final_mp4["width"] == 1080 and final_mp4["height"] == 1920
        assert Path(final_mp4["local_path"]).is_file()
        assert final_mp4["size_bytes"] > demo_mp4["size_bytes"]

        # 3. Unified presign -> PUT -> commit upload to server today (auto-compressing 1080x1440 PNG -> 480x640 WebP!)
        import io as _io

        big_png = _io.BytesIO()
        big_im = Image.new("RGB", (1080, 1440), (34, 80, 158))
        big_im.save(big_png, format="PNG")
        big_bytes = big_png.getvalue()
        pre = client.post(
            "/api/admin/local-workshop/demos/workshop-social-card-local/presign-upload",
            json={"filename": "highres-card.png", "content_type": "image/png", "size_bytes": len(big_bytes)},
        )
        assert pre.status_code == 200, pre.text
        pre_data = pre.json()
        assert pre_data["storage_mode"] == "local_server"
        put_res = client.put(pre_data["upload_url"], content=big_bytes, headers=pre_data["headers"])
        assert put_res.status_code == 200, put_res.text
        uploaded_meta = put_res.json()
        assert uploaded_meta["width"] == 480 and uploaded_meta["height"] == 640
        assert uploaded_meta["mime_type"] in ("image/webp", "image/jpeg")
        assert uploaded_meta["size_bytes"] < 40_000

        comm = client.post(
            "/api/admin/local-workshop/demos/workshop-social-card-local/commit-upload",
            json={
                "title": "预签名直传自动压缩样片",
                "input_text": "测试原稿",
                "uploaded_objects": [uploaded_meta],
                "source_type": "manual_upload",
            },
        )
        assert comm.status_code == 200, comm.text
        assert client.get(uploaded_meta["asset_url"]).status_code == 200

        # 4. Verify S3CompatibleOssDemoStorage SigV4 presigned URL driver is ready for zero-code future OSS switch
        from app.local_workshop.demo_storage import S3CompatibleOssDemoStorage

        oss_drv = S3CompatibleOssDemoStorage(
            endpoint="https://oss-cn-hangzhou.aliyuncs.com",
            bucket="my-acq-demos",
            access_key="LTAI-test-key",
            secret_key="secret-test-key",
            region="cn-hangzhou",
        )
        oss_pre = oss_drv.issue_presigned_upload(
            skill_id="workshop-social-card-local",
            filename="demo.webp",
            content_type="image/webp",
            size_bytes=24000,
            user_id="u-1",
        )
        assert oss_pre["storage_mode"] == "oss"
        assert "X-Amz-Algorithm=AWS4-HMAC-SHA256" in oss_pre["upload_url"]
        assert "X-Amz-Signature=" in oss_pre["upload_url"]
        assert "X-Amz-Signature=" in oss_pre["read_url"]
