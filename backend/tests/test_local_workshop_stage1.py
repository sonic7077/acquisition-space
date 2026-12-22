"""Stage 1 end-to-end verification for hybrid cloud-control + local-execution Local Workshop."""
from __future__ import annotations

import hashlib
from pathlib import Path
import shutil
import sys
import threading

from fastapi.testclient import TestClient
import httpx
import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.db import ExecutorNode, Record, User, now, uid
from backend.app.local_workshop.skills import audit_execution_plan
from backend.app.main import create_app
from backend.app.security import password_hash
from executor import vcat_agent


def _login(client: TestClient, username: str, password: str) -> None:
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text


def _seed_users_and_assets(app) -> tuple[str, str]:
    ts = now()
    with app.state.Session.begin() as db:
        admin = db.query(User).filter(User.role == "admin").first()
        assert admin is not None
        admin_id = admin.id
        member_id = uid()
        db.add(
            User(
                id=member_id,
                username="member_ws",
                name="测试队员",
                role="member",
                password_hash=password_hash("Pass123456!"),
                active=True,
            )
        )
        # Seed a verified knowledge document for KB enrichment verification
        db.add(
            Record(
                id="kb-ins-001",
                kind="knowledge",
                owner_id=admin_id,
                payload={
                    "title": "家庭重疾险保额测算口径",
                    "path": "2-产品知识/重疾险/家庭重疾险保额测算口径.md",
                    "category_id": "product",
                    "category_path": "2-产品知识/重疾险",
                    "status": "verified",
                    "text": "家庭主力重疾险保额建议按年收入的3至5倍配置，覆盖3年康复期收入损失及医疗自费缺口，等待期常见为90天或180天。",
                    "hash": hashlib.sha256(b"kb-ins-001").hexdigest(),
                },
                created_at=ts,
                updated_at=ts,
            )
        )
        # Seed an existing platform draft text to reuse as input
        db.add(
            Record(
                id="draft-existing-001",
                kind="drafts",
                owner_id=admin_id,
                payload={
                    "title": "家庭主力重疾险到底买多少保额合适",
                    "status": "approved",
                    "body": "很多家庭配置重疾险时只看保费不看保额。\n其实保额核心看家庭年收入和康复周期。\n买对额度才能在风险来临时真正兜底。",
                },
                created_at=ts,
                updated_at=ts,
            )
        )
    return admin_id, member_id


def _create_paired_runner(app, client: TestClient, owner_id: str, state_dir: Path, *, node_id: str = "node-ws-1") -> vcat_agent.VcatAgentRunner:
    secret = "vcat_node_ws_test_secret_12345"
    secret_hash = hashlib.sha256(secret.encode()).hexdigest()
    with app.state.Session.begin() as db:
        db.add(
            ExecutorNode(
                id=node_id,
                name="管理员测试本机",
                node_scope="client_local",
                owner_user_id=owner_id,
                transport_mode="agent_relay",
                secret_hash=secret_hash,
                status="online",
                vcat_version="3.6.1",
                last_heartbeat_at=now(),
                capabilities_json={},
            )
        )
    runner = vcat_agent.VcatAgentRunner(
        server_url="http://testserver",
        mcp_url="http://127.0.0.1:19999/mcp",  # intentionally unreachable to prove workshop works without Xiaovmao MCP
        mcp_token="",
        state_dir=state_dir,
        node_secret=secret,
        node_id=node_id,
        node_name="管理员测试本机",
        local_port=18911,
        server_http_client=client,
    )
    runner.heartbeat_once()
    return runner


def test_execution_plan_security_audit_blocks_shell_and_secrets():
    with pytest.raises(ValueError, match="未授权的端侧原子操作"):
        audit_execution_plan({"steps": [{"step_id": "s1", "op": "exec_shell", "params": {"cmd": "rm -rf /"}}]})

    with pytest.raises(ValueError, match="禁止包含敏感字段"):
        audit_execution_plan({
            "steps": [{"step_id": "s1", "op": "media.probe", "params": {"skill_prompt": "secret prompt"}}],
        })


def test_admin_only_isolation_and_reusable_inputs(tmp_path: Path):
    app = create_app(tmp_path / "data")
    _seed_users_and_assets(app)

    # Non-admin member can access overview/inputs with admin catalogs hidden, but cannot bootstrap packs (403)
    with TestClient(app) as member_client:
        _login(member_client, "member_ws", "Pass123456!")
        mem_ov = member_client.get("/api/admin/local-workshop/overview")
        assert mem_ov.status_code == 200
        assert mem_ov.json()["pack_catalog"] == {}
        assert mem_ov.json()["downloads_catalog"] == {}
        assert member_client.get("/api/admin/local-workshop/inputs").status_code == 200
        assert member_client.post("/api/admin/local-workshop/packs/bootstrap", json={}).status_code == 403

    # Admin can inspect overview & existing platform texts
    with TestClient(app) as admin_client:
        _login(admin_client, "admin", "admin")
        ov = admin_client.get("/api/admin/local-workshop/overview")
        assert ov.status_code == 200, ov.text
        data = ov.json()
        assert len(data["skills"]) >= 3

        inp = admin_client.get("/api/admin/local-workshop/inputs")
        assert inp.status_code == 200, inp.text
        texts = inp.json()["texts"]
        assert any(t["ref_id"] == "draft:draft-existing-001" for t in texts)


def test_stage1_full_hybrid_chain_kb_cards_ffmpeg_and_local_preview(tmp_path: Path):
    app = create_app(tmp_path / "data")
    admin_id, _ = _seed_users_and_assets(app)

    with TestClient(app) as client:
        _login(client, "admin", "admin")
        runner = _create_paired_runner(app, client, admin_id, tmp_path / "agent_state")

        # 1. Verify heartbeat reported local workshop capabilities even when Xiaovmao MCP is offline
        ov = client.get("/api/admin/local-workshop/overview").json()
        assert len(ov["nodes"]) == 1
        node_info = ov["nodes"][0]
        assert node_info["workshop_ready"] is True
        assert node_info["skill_runner_protocol"] == "v1"
        assert node_info["mcp_ready"] is False

        # 2. Flow 1: Existing text -> Cloud KB enrichment (knowledge_policy, zero client payload)
        kb_job = client.post(
            "/api/admin/local-workshop/jobs",
            json={
                "skill_id": "workshop-text-kb-enrich",
                "title": "家庭主力重疾险保额建议",
                "source_text": "很多家庭配置重疾险只看保费，其实核心应该看年收入倍数和等待期。",
                "options": {"target_channel": "xiaohongshu", "enrich_goal": "事实与数据补全"},
            },
        )
        assert kb_job.status_code == 200, kb_job.text
        kb_data = kb_job.json()
        assert kb_data["status"] == "succeeded"
        assert kb_data["plan_audit"]["contains_skill_source"] is False
        assert any(h["id"] == "kb-ins-001" for h in kb_data["knowledge_hits"])
        enriched_text = kb_data["outputs"][0]["text"]
        assert "[kb-ins-001]" in enriched_text

        # Confirm enriched text immediately shows up in reusable inputs for chaining
        inp_after_kb = client.get("/api/admin/local-workshop/inputs").json()
        assert any(t["source_type"] == "workshop_output" for t in inp_after_kb["texts"])

        # 3. Flow 2: Chained enriched text -> Local Social Card (built-in Pillow, zero extra pack)
        card_job_resp = client.post(
            "/api/admin/local-workshop/jobs",
            json={
                "skill_id": "workshop-social-card-local",
                "node_id": "node-ws-1",
                "title": "重疾险保额 3 步算清",
                "source_text": enriched_text,
                "options": {"theme": "bone_vermilion", "deck_format": "xhs_3x4", "max_cards": 3},
                "auto_install_packs": False,
            },
        )
        assert card_job_resp.status_code == 200, card_job_resp.text
        card_job = card_job_resp.json()
        assert card_job["plan_audit"]["contains_skill_source"] is False
        assert card_job["plan_audit"]["atomic_ops"] == ["image.render_social_cards"]

        # Execute on local agent skill_exec lane
        assert runner.poll_once(lanes="skill_exec") is True
        card_done = client.get(f"/api/admin/local-workshop/jobs/{card_job['job_id']}").json()
        assert card_done["status"] == "succeeded", card_done
        assert len(card_done["outputs"]) >= 2
        first_card = card_done["outputs"][0]
        assert Path(first_card["local_path"]).is_file()
        assert first_card["width"] == 1080 and first_card["height"] == 1440

        # Verify 127.0.0.1 HTTP Range streaming preview endpoint with signed HMAC ticket
        ticket_resp = client.post("/api/ops/my-agent/local-ticket", json={"node_id": "node-ws-1"})
        assert ticket_resp.status_code == 200, ticket_resp.text
        tk = ticket_resp.json()["ticket"]

        helper_srv = vcat_agent.start_local_helper_server(runner, port=0)
        try:
            actual_port = helper_srv.server_address[1]
            preview_url = f"http://127.0.0.1:{actual_port}/local/workshop/preview/{first_card['local_asset_id']}?ticket={tk}"
            with httpx.Client(trust_env=False, timeout=10.0) as hc:
                r_full = hc.get(preview_url)
                assert r_full.status_code == 200
                assert r_full.headers["content-type"].startswith("image/png")
                assert len(r_full.content) == first_card["size_bytes"]

                r_range = hc.get(preview_url, headers={"Range": "bytes=0-127"})
                assert r_range.status_code == 206
                assert len(r_range.content) == 128
                assert r_range.headers["content-range"].startswith("bytes 0-127/")
        finally:
            helper_srv.shutdown()
            helper_srv.server_close()

        # 4. Flow 3: Bootstrap server-hosted plugin packs + Range download + Lazy install + FFmpeg video + Chained video polish
        boot = client.post("/api/admin/local-workshop/packs/bootstrap", json={"force": True})
        assert boot.status_code == 200, boot.text
        boot_data = boot.json()
        media_art = (boot_data["catalog"]["packs"]["pack-media-core"]["artifacts"] or {})
        if not media_art:
            pytest.skip("当前测试宿主未检测到 ffmpeg，跳过实机 FFmpeg 编码段验证")

        # Verify Range partial download on server-hosted plugin pack endpoint
        plat_key, art_info = next(iter(media_art.items()))
        dl_path = art_info["download_path"]
        r_pack_part = client.get(
            dl_path,
            headers={"Authorization": f"Bearer {runner.node_secret}", "Range": "bytes=0-511"},
        )
        assert r_pack_part.status_code == 206
        assert len(r_pack_part.content) == 512
        assert r_pack_part.headers["x-pack-sha256"] == art_info["sha256"]

        # Dispatch video assembly skill BEFORE pack-media-core is installed -> triggers automatic lazy install!
        vid_job_resp = client.post(
            "/api/admin/local-workshop/jobs",
            json={
                "skill_id": "workshop-media-video-local",
                "node_id": "node-ws-1",
                "title": "重疾险保额短视频",
                "source_text": enriched_text,
                "media_ref_id": f"workshop_output:{first_card['output_record_id']}",
                "options": {"theme": "arcade", "aspect_ratio": "9:16", "seconds_per_slide": 1.5},
                "auto_install_packs": True,
            },
        )
        assert vid_job_resp.status_code == 200, vid_job_resp.text
        vid_job = vid_job_resp.json()
        assert any(p["pack_id"] == "pack-media-core" for p in vid_job["planned_packs"])

        assert runner.poll_once(lanes="skill_exec") is True
        vid_done = client.get(f"/api/admin/local-workshop/jobs/{vid_job['job_id']}").json()
        assert vid_done["status"] == "succeeded", vid_done
        assert "pack-media-core" in runner.plugin_manager.list_installed()
        vid_out = next(o for o in vid_done["outputs"] if o["modality"] == "video")
        assert Path(vid_out["local_path"]).is_file()
        assert Path(vid_out["local_path"]).stat().st_size > 1000

        # 5. Chain the generated local MP4 back into workshop-media-video-local (video_polish path!)
        polish_resp = client.post(
            "/api/admin/local-workshop/jobs",
            json={
                "skill_id": "workshop-media-video-local",
                "node_id": "node-ws-1",
                "title": "二次加标题条精修成片",
                "media_ref_id": f"workshop_output:{vid_out['output_record_id']}",
                "options": {"theme": "editorial", "aspect_ratio": "9:16"},
                "auto_install_packs": False,
            },
        )
        assert polish_resp.status_code == 200, polish_resp.text
        polish_job = polish_resp.json()
        assert "media.video_polish" in polish_job["plan_audit"]["atomic_ops"]

        assert runner.poll_once(lanes="skill_exec") is True
        polish_done = client.get(f"/api/admin/local-workshop/jobs/{polish_job['job_id']}").json()
        assert polish_done["status"] == "succeeded", polish_done
        polished_vid = next(o for o in polish_done["outputs"] if o["modality"] == "video")
        assert Path(polished_vid["local_path"]).is_file()
        assert Path(polished_vid["local_path"]).stat().st_size > 1000
