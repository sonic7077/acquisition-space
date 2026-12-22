"""End-to-end verification for multi-round feedback revision chains & selective Customer Skill Overlays."""
from __future__ import annotations

import hashlib
from pathlib import Path
import sys

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.db import ExecutorNode, Record, User, now, uid
from backend.app.local_workshop.overlays import sanitize_overlay
from backend.app.main import create_app
from backend.app.security import password_hash
from executor import vcat_agent


def _login(client: TestClient, username: str = "admin", password: str = "admin") -> None:
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text


def _seed(app) -> str:
    ts = now()
    with app.state.Session.begin() as db:
        admin = db.query(User).filter(User.role == "admin").first()
        assert admin is not None
        admin_id = admin.id
        db.add(
            User(
                id=uid(),
                username="member_ov",
                name="测试队员",
                role="member",
                password_hash=password_hash("Pass123456!"),
                active=True,
            )
        )
        db.add(
            Record(
                id="kb-ov-case-1",
                kind="knowledge",
                owner_id=admin_id,
                payload={
                    "title": "三口之家重疾险理赔真实案例",
                    "path": "3-案例库/重疾理赔.md",
                    "category_id": "cases",
                    "category_path": "3-案例库/重疾理赔",
                    "status": "verified",
                    "text": "张先生35岁年入30万，配置100万重疾保额，确诊后获赔100万有效覆盖3年康复收入缺口。",
                    "hash": hashlib.sha256(b"kb-ov-case-1").hexdigest(),
                },
                created_at=ts,
                updated_at=ts,
            )
        )
    return admin_id


def _create_runner(app, client: TestClient, owner_id: str, state_dir: Path) -> vcat_agent.VcatAgentRunner:
    secret = "vcat_node_ov_secret_12345"
    secret_hash = hashlib.sha256(secret.encode()).hexdigest()
    with app.state.Session.begin() as db:
        db.add(
            ExecutorNode(
                id="node-ov-1",
                name="覆写验证本机",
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
        mcp_url="http://127.0.0.1:19997/mcp",
        mcp_token="",
        state_dir=state_dir,
        node_secret=secret,
        node_id="node-ov-1",
        node_name="覆写验证本机",
        local_port=18933,
        server_http_client=client,
    )
    runner.heartbeat_once()
    return runner


def test_overlay_sanitizer_blocks_unsafe_keys_and_preserves_verified_only():
    clean = sanitize_overlay({
        "prompt_rules": ["标题控制在12字内"],
        "style_overrides": {
            "theme": "midnight_gold",
            "font_scale": 9.9,        # clamped to 1.35
            "exec_shell": "rm -rf /", # stripped!
            "allowed_ops": ["shell"], # stripped!
        },
        "knowledge_policy": {
            "enabled": True,
            "verified_only": False,   # forced back to True!
        },
    })
    assert "exec_shell" not in clean["style_overrides"]
    assert "allowed_ops" not in clean["style_overrides"]
    assert clean["style_overrides"]["font_scale"] == 1.35
    assert clean["knowledge_policy"]["verified_only"] is True


def test_multi_round_feedback_ephemeral_invisibility_and_selective_customer_skill(tmp_path: Path):
    app = create_app(tmp_path / "data")
    _seed(app)

    # Non-admin member can view own customer-skills (empty) but cannot access admin-only studio endpoints
    with TestClient(app) as mclient:
        _login(mclient, "member_ov", "Pass123456!")
        res_mem = mclient.get("/api/admin/local-workshop/customer-skills")
        assert res_mem.status_code == 200
        assert res_mem.json()["items"] == []
        assert mclient.get("/api/admin/local-workshop/studio/skills").status_code == 403

    with TestClient(app) as client:
        _login(client)

        # 1. Initial run (Rev 0)
        j0 = client.post(
            "/api/admin/local-workshop/jobs",
            json={
                "skill_id": "workshop-text-kb-enrich",
                "title": "家庭经济支柱到底应该怎么配置重疾险才不踩坑",
                "source_text": "很多家庭配置重疾险不知道保额买多少合适，也不知道真实理赔怎么帮到家庭。",
            },
        ).json()
        assert j0["status"] == "succeeded"
        sess_id = j0["revision_session_id"]
        assert sess_id

        # 2. Round 1 feedback -> creates ephemeral Overlay #1
        r1 = client.post(
            f"/api/admin/local-workshop/jobs/{j0['job_id']}/refine",
            json={"feedback_text": "开头不要寒暄，直接用数字对比"},
        )
        assert r1.status_code == 200, r1.text
        j1 = r1.json()["job"]
        assert "开头不要寒暄，直接用数字对比" in j1["outputs"][0]["text"]

        # 3. Round 2 feedback -> accumulates Overlay #2 (keeps Rev 1 rule + adds Rev 2 rule)
        r2 = client.post(
            f"/api/admin/local-workshop/jobs/{j1['job_id']}/refine",
            json={"feedback_text": "标题精简到12字以内，多引用案例"},
        )
        assert r2.status_code == 200, r2.text
        j2 = r2.json()["job"]
        assert len(j2["title"]) <= 12
        assert "标题精简到12字以内，多引用案例" in j2["outputs"][0]["text"]
        assert "[kb-ov-case-1]" in j2["outputs"][0]["text"]

        # 4. Verify complete 3-round revision chain is recorded
        rev_resp = client.get(f"/api/admin/local-workshop/jobs/{j2['job_id']}/revisions").json()
        revs = rev_resp["revision_session"]["revisions"]
        assert [r["revision_no"] for r in revs] == [0, 1, 2]
        assert all(r["visibility"] == "ephemeral" for r in revs)

        # 5. CRITICAL: Unsaved ephemeral overlays MUST remain invisible during content creation!
        ov_before = client.get("/api/admin/local-workshop/overview").json()
        assert ov_before["customer_skills"] == []
        assert client.get("/api/admin/local-workshop/customer-skills").json()["items"] == []

        # 6. Explicitly save ONLY Round 2's overlay as a reusable Customer Skill
        saved = client.post(
            f"/api/admin/local-workshop/revisions/{sess_id}/save-customer-skill",
            json={"revision_no": 2, "name": "我的重疾案例短标题模板", "scope_type": "user"},
        )
        assert saved.status_code == 200, saved.text
        cskill = saved.json()
        cskill_id = cskill["id"]
        assert cskill["parent_skill_id"] == "workshop-text-kb-enrich"
        assert len(cskill["overlays"]["prompt_rules"]) == 2

        # Verify ONLY Rev 2 became visible; Rev 1 remains ephemeral & invisible; original skill untouched
        rev_after = client.get(f"/api/admin/local-workshop/jobs/{j2['job_id']}/revisions").json()["revision_session"]["revisions"]
        assert rev_after[1]["visibility"] == "ephemeral"
        assert rev_after[1]["saved_as_skill_id"] is None
        assert rev_after[2]["visibility"] == "saved_customer_skill"
        assert rev_after[2]["saved_as_skill_id"] == cskill_id

        ov_after = client.get("/api/admin/local-workshop/overview").json()
        assert len(ov_after["customer_skills"]) == 1
        assert ov_after["customer_skills"][0]["id"] == cskill_id

        # 7. Reuse the saved Customer Skill on a brand-new input text!
        reused = client.post(
            "/api/admin/local-workshop/jobs",
            json={
                "skill_id": cskill_id,
                "title": "这是一段故意写得很长的全新主题标题用于验证截断",
                "source_text": "新客户问35岁家庭重疾理赔到底能赔多少。",
            },
        ).json()
        assert reused["status"] == "succeeded"
        assert len(reused["title"]) <= 12
        assert "开头不要寒暄，直接用数字对比" in reused["outputs"][0]["text"]
        assert "标题精简到12字以内，多引用案例" in reused["outputs"][0]["text"]

        # 8. Update existing Customer Skill to v2, then rollback & delete
        upd = client.post(
            f"/api/admin/local-workshop/revisions/{sess_id}/save-customer-skill",
            json={"revision_no": 1, "name": "我的重疾案例短标题模板", "scope_type": "user", "update_existing_id": cskill_id},
        ).json()
        assert upd["version"] == 2
        assert len(upd["overlays"]["prompt_rules"]) == 1

        rb = client.post(f"/api/admin/local-workshop/customer-skills/{cskill_id}/rollback", json={"target_version": 1}).json()
        assert rb["version"] == 3
        assert len(rb["overlays"]["prompt_rules"]) == 2

        dl = client.delete(f"/api/admin/local-workshop/customer-skills/{cskill_id}")
        assert dl.status_code == 200
        assert client.get("/api/admin/local-workshop/customer-skills").json()["items"] == []


def test_hybrid_local_card_feedback_overlay_and_customer_skill_reuse(tmp_path: Path):
    app = create_app(tmp_path / "data")
    admin_id = _seed(app)

    with TestClient(app) as client:
        _login(client)
        runner = _create_runner(app, client, admin_id, tmp_path / "agent_state")

        # 1. Initial local social cards (default bone_vermilion, 4 cards)
        j0 = client.post(
            "/api/admin/local-workshop/jobs",
            json={
                "skill_id": "workshop-social-card-local",
                "node_id": "node-ov-1",
                "title": "重疾险保额规划四要点",
                "source_text": "第一看家庭年收入倍数。\n第二看房贷车贷负债。\n第三看子女教育刚性支出。\n第四看康复期生活费用。\n第五看医疗险互补搭配。",
                "options": {"theme": "bone_vermilion", "deck_format": "xhs_3x4", "max_cards": 4},
                "auto_install_packs": False,
            },
        ).json()
        assert runner.poll_once(lanes="skill_exec") is True
        j0_done = client.get(f"/api/admin/local-workshop/jobs/{j0['job_id']}").json()
        assert j0_done["status"] == "succeeded"

        # 2. Refine with visual/layout feedback -> midnight_gold + font_scale=1.18 + 3 cards
        ref = client.post(
            f"/api/admin/local-workshop/jobs/{j0['job_id']}/refine",
            json={"feedback_text": "换暗夜鎏金风格，字号放大一点，精简为3页"},
        )
        assert ref.status_code == 200, ref.text
        j1 = ref.json()["job"]
        assert j1["applied_overlay"]["style_overrides"]["theme"] == "midnight_gold"
        assert j1["applied_overlay"]["style_overrides"]["font_scale"] == 1.18
        assert j1["applied_overlay"]["style_overrides"]["max_cards"] == 3
        assert j1["plan_audit"]["contains_skill_source"] is False

        assert runner.poll_once(lanes="skill_exec") is True
        j1_done = client.get(f"/api/admin/local-workshop/jobs/{j1['job_id']}").json()
        assert j1_done["status"] == "succeeded"
        assert len(j1_done["outputs"]) <= 3
        assert Path(j1_done["outputs"][0]["local_path"]).is_file()

        # Confirm ephemeral overlay is invisible before explicit save
        assert client.get("/api/admin/local-workshop/customer-skills").json()["items"] == []

        # 3. Save Round 1 as Customer Skill & reuse on brand-new content
        cskill = client.post(
            f"/api/admin/local-workshop/revisions/{j0['revision_session_id']}/save-customer-skill",
            json={"revision_no": 1, "name": "暗夜鎏金大字3页小红书卡", "scope_type": "team"},
        ).json()
        j_new = client.post(
            "/api/admin/local-workshop/jobs",
            json={
                "skill_id": cskill["id"],
                "node_id": "node-ov-1",
                "title": "百万医疗险续保避坑指南",
                "source_text": "一定要看保证续保写进合同。\n看外购药是否100%报销。\n看免赔额是否全家共享。\n看重疾绿通服务条款。",
                "auto_install_packs": False,
            },
        ).json()
        assert j_new["applied_overlay"]["style_overrides"]["theme"] == "midnight_gold"
        assert j_new["applied_overlay"]["style_overrides"]["font_scale"] == 1.18
        assert runner.poll_once(lanes="skill_exec") is True
        j_new_done = client.get(f"/api/admin/local-workshop/jobs/{j_new['job_id']}").json()
        assert j_new_done["status"] == "succeeded"
        assert len(j_new_done["outputs"]) <= 3


def test_initial_feedback_on_first_run_and_rev0_customer_skill_save(tmp_path: Path):
    app = create_app(tmp_path / "data")
    admin_id = _seed(app)

    with TestClient(app) as client:
        _login(client)
        runner = _create_runner(app, client, admin_id, tmp_path / "agent_state")

        # 1. Cloud text Skill with upfront requirements directly on Rev 0
        j0 = client.post(
            "/api/admin/local-workshop/jobs",
            json={
                "skill_id": "workshop-text-kb-enrich",
                "title": "家庭经济支柱到底应该怎么规划重疾险才不踩坑",
                "source_text": "很多家庭配置重疾险不知道保额买多少合适，也不知道真实理赔怎么帮到家庭。",
                "initial_feedback": "开头直接用数字对比，标题控制在12字内，多结合客户案例",
            },
        )
        assert j0.status_code == 200, j0.text
        j0_body = j0.json()
        assert j0_body["status"] == "succeeded"
        assert len(j0_body["title"]) <= 12
        assert "开头直接用数字对比" in j0_body["outputs"][0]["text"]
        assert j0_body["applied_overlay"]["style_overrides"]["heading_max_chars"] == 12

        # Rev 0 records the upfront feedback & stays ephemeral (invisible in Skill creation)
        revs = client.get(f"/api/admin/local-workshop/jobs/{j0_body['job_id']}/revisions").json()["revision_session"]
        assert len(revs["revisions"]) == 1
        assert revs["revisions"][0]["revision_no"] == 0
        assert "开头直接用数字对比" in revs["revisions"][0]["feedback_text"]
        assert revs["revisions"][0]["visibility"] == "ephemeral"
        assert client.get("/api/admin/local-workshop/customer-skills").json()["items"] == []

        # Save Rev 0 directly as a reusable Customer Skill (no forced extra round needed!)
        saved0 = client.post(
            f"/api/admin/local-workshop/revisions/{revs['session_id']}/save-customer-skill",
            json={"revision_no": 0, "name": "一步到位数字对比案例版", "scope_type": "user", "save_as_demo": True},
        )
        assert saved0.status_code == 200, saved0.text
        assert saved0.json()["demo"] is not None
        assert len(client.get("/api/admin/local-workshop/customer-skills").json()["items"]) == 1

        # 2. Hybrid local card Skill with upfront requirements on Rev 0 + follow-up Rev 1 accumulation
        jc0 = client.post(
            "/api/admin/local-workshop/jobs",
            json={
                "skill_id": "workshop-social-card-local",
                "node_id": "node-ov-1",
                "title": "首次即带风格要求测试卡",
                "source_text": "第一算年收入。\n第二算房贷负债。\n第三配医疗险。\n第四配重疾险。",
                "render_tier": "demo",
                "initial_feedback": "换暗夜鎏金风格，字号放大一点，精简为3页",
                "auto_install_packs": False,
            },
        ).json()
        assert jc0["applied_overlay"]["style_overrides"]["theme"] == "midnight_gold"
        assert jc0["applied_overlay"]["style_overrides"]["font_scale"] == 1.18
        assert jc0["applied_overlay"]["style_overrides"]["max_cards"] == 3
        assert runner.poll_once(lanes="skill_exec") is True
        assert client.get(f"/api/admin/local-workshop/jobs/{jc0['job_id']}").json()["status"] == "succeeded"

        # Follow-up Rev 1 accumulates on top of Rev 0's upfront overlay
        jc1 = client.post(
            f"/api/admin/local-workshop/jobs/{jc0['job_id']}/refine",
            json={"feedback_text": "主色调改成 #226448"},
        ).json()["job"]
        assert jc1["applied_overlay"]["style_overrides"]["font_scale"] == 1.18
        assert jc1["applied_overlay"]["style_overrides"]["primary_color"] == "#226448"
        assert len(jc1["applied_overlay"]["prompt_rules"]) == 2
