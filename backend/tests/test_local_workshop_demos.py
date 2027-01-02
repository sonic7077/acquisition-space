"""End-to-end tests for Fixed Skill Demos:
- Realistic business preset generation for Pilot Skills & all 13 Legacy Studio copies
- Authenticated image/video Range 206 streaming + path traversal & admin isolation
- Studio dry-run verification auto-demo + 1-click pin from job + manual upload/default/delete
- Customer-level Skill selective save pinning the chosen revision output as its own fixed Demo
"""
from __future__ import annotations

import hashlib
import importlib.util
import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select

from app.db import ExecutorNode, Record, User, now, uid
from app.main import create_app
from app.security import password_hash

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "executor"))
import vcat_agent  # noqa: E402


def _seed(app):
    ts = now()
    with app.state.Session.begin() as db:
        admin = db.scalar(select(User).where(User.username == "admin"))
        assert admin is not None
        admin_id = admin.id
        db.add(
            User(
                id=uid(),
                username="member_demo",
                name="普通队员",
                role="member",
                password_hash=password_hash("Pass123456!"),
                active=True,
            )
        )
        db.add(
            Record(
                id="kb-demo-1",
                kind="knowledge",
                owner_id=admin_id,
                payload={
                    "title": "重疾险保额规划与理赔实操标准",
                    "path": "1-产品知识/重疾险保额规划.md",
                    "category_id": "product",
                    "category_path": "1-产品知识/重疾险保额规划",
                    "status": "verified",
                    "text": "35岁家庭经济支柱建议按年收入3至5倍加3年刚性房贷负债配置重疾险保额。",
                    "hash": hashlib.sha256(b"kb-demo-1").hexdigest(),
                },
                created_at=ts,
                updated_at=ts,
            )
        )
    return admin_id


def _login(client: TestClient, username: str = "admin", password: str = "admin"):
    resp = client.post("/api/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text


def _create_runner(app, client: TestClient, owner_id: str, state_dir: Path) -> vcat_agent.VcatAgentRunner:
    secret = "vcat_node_demo_secret_12345"
    secret_hash = hashlib.sha256(secret.encode()).hexdigest()
    with app.state.Session.begin() as db:
        db.add(
            ExecutorNode(
                id="node-demo-1",
                name="测试本机节点",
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
        mcp_url="http://127.0.0.1:19996/mcp",
        mcp_token="",
        state_dir=state_dir,
        node_secret=secret,
        node_id="node-demo-1",
        node_name="测试本机节点",
        local_port=18935,
        server_http_client=client,
    )
    runner.heartbeat_once()
    return runner


def _make_sample_png_bytes(color=(34, 100, 72)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (320, 420), color=color).save(buf, format="PNG")
    return buf.getvalue()


def test_preset_realistic_demos_and_authenticated_range_streaming(tmp_path: Path):
    app = create_app(tmp_path / "data")
    _seed(app)

    # 1. Non-admin member can read demos but cannot bootstrap/manage demos (403)
    with TestClient(app) as mclient:
        _login(mclient, "member_demo", "Pass123456!")
        assert mclient.get("/api/admin/local-workshop/demos/workshop-social-card-local").status_code == 200
        assert mclient.post("/api/admin/local-workshop/demos/bootstrap", json={"force": False}).status_code == 403

    with TestClient(app) as client:
        _login(client)

        # 2. Loading overview automatically initializes realistic business default Demos for all Pilot Skills
        ov = client.get("/api/admin/local-workshop/overview").json()
        skills_by_id = {s["id"]: s for s in ov["skills"]}

        # Text KB skill has realistic business input & KB-cited output
        kb_sk = skills_by_id["workshop-text-kb-enrich"]
        assert kb_sk["default_demo"] is not None
        assert "重疾险" in kb_sk["default_demo"]["input_sample"]["text"]
        assert "[kb-" in kb_sk["default_demo"]["outputs"][0]["text"]

        # Social card skill has 2 rendered style demo sets in unified ultra-light WebP Demo standard (480x640 WebP)
        card_sk = skills_by_id["workshop-social-card-local"]
        assert len(card_sk["demos"]) == 2
        first_card = card_sk["default_demo"]["outputs"][0]
        assert first_card["modality"] == "image"
        assert first_card["width"] == 480 and first_card["height"] == 640
        assert first_card["asset_url"].startswith("/api/admin/local-workshop/demos/workshop-social-card-local/assets/")
        img_resp = client.get(first_card["asset_url"])
        assert img_resp.status_code == 200
        assert img_resp.headers["content-type"].startswith(("image/webp", "image/jpeg", "image/png"))
        assert img_resp.headers.get("accept-ranges") == "bytes"
        assert img_resp.headers.get("etag")
        assert 2000 < len(img_resp.content) < 250_000
        # Repeat preview with ETag returns 304 Not Modified (0 bytes server bandwidth!)
        r304 = client.get(first_card["asset_url"], headers={"If-None-Match": img_resp.headers["etag"]})
        assert r304.status_code == 304

        # Media video skill has real rendered video (or frame fallback) with Range 206 streaming!
        vid_sk = skills_by_id["workshop-media-video-local"]
        assert vid_sk["default_demo"] is not None
        vid_outs = vid_sk["default_demo"]["outputs"]
        vid_asset = next((o for o in vid_outs if o["modality"] == "video"), vid_outs[0])
        full_resp = client.get(vid_asset["asset_url"])
        assert full_resp.status_code == 200
        total_len = len(full_resp.content)
        assert total_len > 1024

        # Verify HTTP Range 206 Partial Content
        r206 = client.get(vid_asset["asset_url"], headers={"Range": "bytes=0-1023"})
        assert r206.status_code == 206
        assert r206.headers["content-range"] == f"bytes 0-1023/{total_len}"
        assert len(r206.content) == 1024
        assert r206.content == full_resp.content[:1024]

        # Verify 416 on out-of-bounds range
        r416 = client.get(vid_asset["asset_url"], headers={"Range": f"bytes={total_len + 100}-{total_len + 200}"})
        assert r416.status_code == 416

        # Verify path traversal blocked
        bad = client.get("/api/admin/local-workshop/demos/workshop-social-card-local/assets/..%2Fsystem.db")
        assert bad.status_code in (400, 403, 404)


def test_studio_verify_auto_demo_manual_upload_and_customer_skill_demo(tmp_path: Path):
    app = create_app(tmp_path / "data")
    admin_id = _seed(app)

    with TestClient(app) as client:
        _login(client)
        runner = _create_runner(app, client, admin_id, tmp_path / "agent_state")

        # 1. Import all 13 legacy Studio copies and verify every copy gets a realistic default Demo
        imp = client.post("/api/admin/local-workshop/studio/import/legacy", json={"import_all": True})
        assert imp.status_code == 200
        studio_list = client.get("/api/admin/local-workshop/studio/skills").json()["skills"]
        assert len(studio_list) >= 13
        for s in studio_list:
            assert s["default_demo"] is not None, f"Missing default demo for {s['id']}"
            assert len(s["default_demo"]["outputs"]) >= 1

        # 2. Refactor & verify a cloud Studio skill -> verified test output automatically becomes default Demo!
        cloud_sk = next(s for s in studio_list if s["execution_mode"] == "cloud_only")
        assert client.post(f"/api/admin/local-workshop/studio/skills/{cloud_sk['id']}/refactor", json={}).status_code == 200
        ver = client.post(
            f"/api/admin/local-workshop/studio/skills/{cloud_sk['id']}/verify",
            json={
                "title": "养老年金险真实测算案例",
                "source_text": "40岁客户年存5万做养老底仓，结合已核验知识库讲清确定现金流与流动性。",
            },
        )
        assert ver.status_code == 200, ver.text
        v_data = ver.json()
        assert v_data["auto_demo"] is not None
        assert v_data["auto_demo"]["source_type"] == "studio_verify"
        assert v_data["skill"]["default_demo"]["source_type"] == "studio_verify"
        assert "养老年金险" in v_data["skill"]["default_demo"]["input_sample"]["title"]

        # 3. Manual upload of custom fixed PNG Demo + switch default + delete
        png_bytes = _make_sample_png_bytes((20, 80, 140))
        up = client.post(
            f"/api/admin/local-workshop/demos/{cloud_sk['id']}/upload",
            data={
                "title": "人工上传精品小红书样图",
                "summary": "管理员精选真实爆款成品图",
                "input_title": "家庭保障体检清单",
                "input_text": "输入3条家庭保障核心原则，输出高转化小红书图",
                "output_text": "",
                "replace_existing": "false",
            },
            files=[("files", ("custom-sample.png", png_bytes, "image/png"))],
        )
        assert up.status_code == 200, up.text
        up_demo = up.json()["demo"]
        assert up_demo["source_type"] == "manual_upload"
        assert up_demo["outputs"][0]["width"] == 320
        assert client.get(up_demo["outputs"][0]["asset_url"]).status_code == 200

        # Delete uploaded demo & verify file cleaned up
        dl = client.delete(f"/api/admin/local-workshop/demos/{cloud_sk['id']}/{up_demo['demo_id']}")
        assert dl.status_code == 200
        assert client.get(up_demo["outputs"][0]["asset_url"]).status_code == 404

        # 4. Hybrid local card job -> refine -> save as Customer Skill with save_as_demo=True
        j0 = client.post(
            "/api/admin/local-workshop/jobs",
            json={
                "skill_id": "workshop-social-card-local",
                "node_id": "node-demo-1",
                "title": "家庭重疾险保额规划四要点",
                "source_text": (
                    "第一算家庭年收入倍数，建议按3至5倍规划保额兜底康复期。\n"
                    "第二算未来三年房贷车贷与子女教育等刚性家庭负债。\n"
                    "第三搭保证续保百万医疗险覆盖医院账单与院外抗癌特药。\n"
                    "第四优先做足当下家庭责任最重十年的保额再看保障期限。\n"
                    "第五如实完成健康告知，有体检异常优先走智能核保留痕。\n"
                    "第六夫妻互保搭配豁免责任，避免一方出险影响全家续费。"
                ),
                "options": {"theme": "bone_vermilion", "deck_format": "xhs_3x4", "max_cards": 4},
                "auto_install_packs": False,
            },
        ).json()
        assert runner.poll_once(lanes="skill_exec") is True
        assert client.get(f"/api/admin/local-workshop/jobs/{j0['job_id']}").json()["status"] == "succeeded"

        # Refine to midnight_gold + 3 pages
        ref = client.post(
            f"/api/admin/local-workshop/jobs/{j0['job_id']}/refine",
            json={"feedback_text": "换暗夜鎏金风格，字号放大一点，精简为3页"},
        )
        assert ref.status_code == 200, ref.text
        j1_id = ref.json()["job"]["job_id"]
        sess_id = ref.json()["revision_session"]["session_id"]
        assert runner.poll_once(lanes="skill_exec") is True
        j1_done = client.get(f"/api/admin/local-workshop/jobs/{j1_id}").json()
        assert j1_done["status"] == "succeeded"
        assert 2 <= len(j1_done["outputs"]) <= 3

        # Save Rev 1 as Customer Skill with save_as_demo=True
        saved = client.post(
            f"/api/admin/local-workshop/revisions/{sess_id}/save-customer-skill",
            json={
                "revision_no": 1,
                "name": "我的暗夜鎏金大字3页卡",
                "scope_type": "user",
                "save_as_demo": True,
            },
        )
        assert saved.status_code == 200, saved.text
        s_body = saved.json()
        assert s_body["demo"] is not None
        assert s_body["demo"]["source_type"] == "customer_revision"
        assert len(s_body["demo"]["outputs"]) == len(j1_done["outputs"])
        assert s_body["demo"]["recommended_options"]["theme"] == "midnight_gold"

        # Overview returns the Customer Skill with its own dedicated Demo immediately viewable!
        ov2 = client.get("/api/admin/local-workshop/overview").json()
        cs = next(c for c in ov2["customer_skills"] if c["id"] == s_body["id"])
        assert cs["default_demo"]["source_type"] == "customer_revision"
        assert not cs["default_demo"].get("inherited_from_parent")
        demo_img_url = cs["default_demo"]["outputs"][0]["asset_url"]
        assert client.get(demo_img_url).status_code == 200

        # Saving without save_as_demo falls back cleanly to parent official Demo (inherited_from_parent=True)
        saved_no_demo = client.post(
            f"/api/admin/local-workshop/revisions/{sess_id}/save-customer-skill",
            json={
                "revision_no": 1,
                "name": "仅保存覆写不单独存Demo",
                "scope_type": "user",
                "save_as_demo": False,
            },
        ).json()
        ov3 = client.get("/api/admin/local-workshop/overview").json()
        cs2 = next(c for c in ov3["customer_skills"] if c["id"] == saved_no_demo["id"])
        assert cs2["default_demo"] is not None
        assert cs2["default_demo"].get("inherited_from_parent") is True


def _make_sample_mp4_bytes(color=(30, 120, 210)) -> bytes:
    import av
    import numpy as np

    buf = io.BytesIO()
    with av.open(buf, mode="w", format="mp4") as container:
        stream = container.add_stream("libx264", rate=10)
        stream.width = 320
        stream.height = 180
        stream.pix_fmt = "yuv420p"
        arr = np.full((180, 320, 3), color, dtype=np.uint8)
        for _ in range(10):
            frame = av.VideoFrame.from_ndarray(arr, format="rgb24")
            for pkt in stream.encode(frame):
                container.mux(pkt)
        for pkt in stream.encode():
            container.mux(pkt)
    return buf.getvalue()


def test_demo_dedicated_cover_upload_presign_backfill_and_cos_hydration(tmp_path: Path, monkeypatch):
    from sqlalchemy.orm.attributes import flag_modified
    from app.local_workshop.demos import DEMO_RECORD_KIND, _demo_record_id, _hydrate_demo_urls

    app = create_app(tmp_path / "data")
    _seed(app)

    mp4_bytes = _make_sample_mp4_bytes((24, 96, 180))
    cover_png = _make_sample_png_bytes((210, 75, 40))

    with TestClient(app) as client:
        _login(client)

        # 1. Preset video & image demos automatically carry persistent static `cover`
        ov = client.get("/api/admin/local-workshop/overview").json()
        skills_by_id = {s["id"]: s for s in ov["skills"]}
        vid_demo = skills_by_id["workshop-media-video-local"]["default_demo"]
        assert vid_demo["cover"] is not None
        assert vid_demo["cover"]["modality"] == "image"
        assert client.get(vid_demo["cover"]["asset_url"]).status_code == 200
        card_demo = skills_by_id["workshop-social-card-local"]["default_demo"]
        assert card_demo["cover"] is not None
        assert card_demo["cover"]["asset_url"] == card_demo["outputs"][0]["asset_url"]

        # 2. Manual upload: video WITH explicit cover_file keeps cover separate from outputs & cleans up on delete
        up_manual = client.post(
            "/api/admin/local-workshop/demos/workshop-media-video-local/upload",
            data={"title": "人工封面+真实视频Demo", "summary": "独立小图测试"},
            files=[
                ("files", ("real-demo.mp4", mp4_bytes, "video/mp4")),
                ("cover_file", ("thumb.png", cover_png, "image/png")),
            ],
        )
        assert up_manual.status_code == 200, up_manual.text
        dm_manual = up_manual.json()["demo"]
        assert len(dm_manual["outputs"]) == 1
        assert dm_manual["outputs"][0]["modality"] == "video"
        assert dm_manual["cover"]["source"] == "manual_cover"
        assert dm_manual["cover"]["modality"] == "image"
        assert dm_manual["outputs"][0]["poster_url"] == dm_manual["cover"]["asset_url"]
        assert client.get(dm_manual["cover"]["asset_url"]).status_code == 200
        assert client.get(dm_manual["outputs"][0]["asset_url"]).status_code == 200

        # Deleting the demo cleans up BOTH video and dedicated cover file
        del_r = client.delete(f"/api/admin/local-workshop/demos/workshop-media-video-local/{dm_manual['demo_id']}")
        assert del_r.status_code == 200
        assert client.get(dm_manual["cover"]["asset_url"]).status_code == 404
        assert client.get(dm_manual["outputs"][0]["asset_url"]).status_code == 404

        # 3. Manual upload: video WITHOUT cover_file auto-extracts a static cover at write time
        up_auto = client.post(
            "/api/admin/local-workshop/demos/workshop-media-video-local/upload",
            data={"title": "无封面自动抽帧视频Demo"},
            files=[("files", ("auto-demo.mp4", mp4_bytes, "video/mp4"))],
        )
        assert up_auto.status_code == 200, up_auto.text
        dm_auto = up_auto.json()["demo"]
        assert len(dm_auto["outputs"]) == 1
        assert dm_auto["cover"]["source"] == "auto_video_frame"
        assert dm_auto["outputs"][0]["poster_url"] == dm_auto["cover"]["asset_url"]
        assert client.get(dm_auto["cover"]["asset_url"]).status_code == 200

        # 4. Presign -> PUT direct-upload -> commit-upload:
        #    (a) Video PUT automatically returns extracted cover; commit attaches it cleanly
        ps_v = client.post(
            "/api/admin/local-workshop/demos/workshop-media-video-local/presign-upload",
            json={"filename": "presign-demo.mp4", "content_type": "video/mp4", "size_bytes": len(mp4_bytes)},
        )
        assert ps_v.status_code == 200, ps_v.text
        put_v = client.put(ps_v.json()["upload_url"], content=mp4_bytes, headers={"Content-Type": "video/mp4"})
        assert put_v.status_code == 200, put_v.text
        v_obj = put_v.json()
        assert v_obj["modality"] == "video"
        assert isinstance(v_obj.get("cover"), dict) and v_obj["cover"]["asset_url"]
        assert v_obj.get("poster_url") == v_obj["cover"]["asset_url"]

        cm_auto = client.post(
            "/api/admin/local-workshop/demos/workshop-media-video-local/commit-upload",
            json={"title": "预签名视频自动封面", "uploaded_objects": [v_obj]},
        )
        assert cm_auto.status_code == 200, cm_auto.text
        dm_ps_auto = cm_auto.json()["demo"]
        assert dm_ps_auto["cover"]["asset_url"] == v_obj["cover"]["asset_url"]
        assert dm_ps_auto["outputs"][0]["poster_url"] == v_obj["cover"]["asset_url"]

        #    (b) Video PUT + explicit cover_object overrides auto cover without polluting outputs
        ps_c = client.post(
            "/api/admin/local-workshop/demos/workshop-media-video-local/presign-upload",
            json={"filename": "custom-cover.png", "content_type": "image/png", "size_bytes": len(cover_png)},
        )
        assert ps_c.status_code == 200, ps_c.text
        put_c = client.put(ps_c.json()["upload_url"], content=cover_png, headers={"Content-Type": "image/png"})
        assert put_c.status_code == 200, put_c.text
        c_obj = put_c.json()
        cm_explicit = client.post(
            "/api/admin/local-workshop/demos/workshop-media-video-local/commit-upload",
            json={"title": "预签名视频+独立手动小图", "uploaded_objects": [v_obj], "cover_object": c_obj},
        )
        assert cm_explicit.status_code == 200, cm_explicit.text
        dm_ps_exp = cm_explicit.json()["demo"]
        assert len(dm_ps_exp["outputs"]) == 1
        assert dm_ps_exp["cover"]["asset_url"] == c_obj["asset_url"]
        assert dm_ps_exp["cover"]["source"] == "manual_cover"
        assert dm_ps_exp["outputs"][0]["poster_url"] == c_obj["asset_url"]

        # 5. Legacy DB video Demo missing `cover` is automatically backfilled once by bootstrap/overview
        with app.state.Session.begin() as db:
            row = db.get(Record, _demo_record_id("workshop-media-video-local"))
            assert row is not None and row.kind == DEMO_RECORD_KIND
            p = dict(row.payload or {})
            for d in p.get("demos") or []:
                d.pop("cover", None)
                for o in d.get("outputs") or []:
                    o.pop("poster_url", None)
            row.payload = p
            flag_modified(row, "payload")

        bs = client.post("/api/admin/local-workshop/demos/bootstrap", json={"force": False})
        assert bs.status_code == 200, bs.text
        assert bs.json()["covers_backfilled"] >= 1
        after_demos = client.get("/api/admin/local-workshop/demos/workshop-media-video-local").json()["demos"]
        for d in after_demos:
            assert d.get("cover") and d["cover"]["asset_url"]
            assert client.get(d["cover"]["asset_url"]).status_code == 200

        # 6. COS URL hydration refreshes BOTH cover.asset_url and video.poster_url
        class _FakeCos:
            def presign_get_url(self, key: str, expires_in: int = 3600) -> str:
                return f"https://cos.example.test/{key}?exp={expires_in}"

        monkeypatch.setattr("app.local_workshop.demos.get_workshop_cos_client", lambda *_a, **_kw: _FakeCos())
        hydrated = _hydrate_demo_urls(
            [
                {
                    "demo_id": "d-cos",
                    "cover": {
                        "modality": "image",
                        "filename": "c.webp",
                        "object_key": "demos/sk/c.webp",
                        "storage_mode": "oss",
                        "asset_url": "https://old.example/c.webp",
                    },
                    "outputs": [
                        {
                            "modality": "video",
                            "filename": "v.mp4",
                            "object_key": "demos/sk/v.mp4",
                            "storage_mode": "oss",
                            "asset_url": "https://old.example/v.mp4",
                        }
                    ],
                }
            ]
        )
        assert hydrated[0]["cover"]["asset_url"] == "https://cos.example.test/demos/sk/c.webp?exp=3600"
        assert hydrated[0]["outputs"][0]["asset_url"] == "https://cos.example.test/demos/sk/v.mp4?exp=3600"
        assert hydrated[0]["outputs"][0]["poster_url"] == "https://cos.example.test/demos/sk/c.webp?exp=3600"
