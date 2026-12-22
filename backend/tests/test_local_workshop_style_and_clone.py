"""End-to-end tests for Priorities 1, 2 & 3:
- Priority 1: Semantic brand primary color -> WCAG 2.1 contrast-safe palette across cards & videos
- Priority 2: Reference image visual DNA extraction -> Style Overlay guiding existing mature Skills
- Priority 3: Dedicated `workshop-style-clone-local` Skill + preset Demo + Customer Skill saving
"""
from __future__ import annotations

import hashlib
import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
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
                username="member_style",
                name="普通队员",
                role="member",
                password_hash=password_hash("Pass123456!"),
                active=True,
            )
        )
        return admin.id


def _create_runner(app, client: TestClient, owner_id: str, state_dir: Path) -> vcat_agent.VcatAgentRunner:
    secret = "vcat_node_style_secret_123"
    secret_hash = hashlib.sha256(secret.encode()).hexdigest()
    with app.state.Session.begin() as db:
        db.add(
            ExecutorNode(
                id="node-style-1",
                name="风格验证本机",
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
        mcp_url="http://127.0.0.1:19995/mcp",
        mcp_token="",
        state_dir=state_dir,
        node_secret=secret,
        node_id="node-style-1",
        node_name="风格验证本机",
        local_port=18936,
        server_http_client=client,
    )
    runner.heartbeat_once()
    return runner


def _make_split_header_reference_png() -> bytes:
    """Synthesize a 3:4 reference poster with deep emerald top banner + light paper bottom."""
    img = Image.new("RGB", (600, 800), (245, 248, 246))
    draw = ImageDraw.Draw(img)
    # Bold deep emerald header band -> triggers split_header & emerald primary extraction
    draw.rectangle([0, 0, 600, 220], fill=(16, 118, 84))
    draw.rectangle([48, 280, 552, 400], fill=(255, 255, 255), outline=(16, 118, 84), width=4)
    draw.rectangle([48, 440, 552, 560], fill=(255, 255, 255), outline=(16, 118, 84), width=4)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_brand_primary_color_wcag_palette_and_feedback_color_overlay(tmp_path: Path):
    app = create_app(tmp_path / "data")
    admin_id = _seed(app)

    # Non-admin member can preview palette but cannot access admin-only studio endpoints (403)
    with TestClient(app) as mclient:
        _login(mclient, "member_style", "Pass123456!")
        assert mclient.post("/api/admin/local-workshop/palette/preview", json={"primary_color": "#22509E"}).status_code == 200
        assert mclient.get("/api/admin/local-workshop/studio/skills").status_code == 403

    with TestClient(app) as client:
        _login(client)
        runner = _create_runner(app, client, admin_id, tmp_path / "agent_state")

        # 1. WCAG contrast verification across light, dark, and bright neon yellow primaries
        for hx, mode in [("#22509E", "light"), ("#FACC15", "light"), ("#EAB308", "dark"), ("#226448", "auto")]:
            res = client.post("/api/admin/local-workshop/palette/preview", json={"primary_color": hx, "tone_mode": mode})
            assert res.status_code == 200, res.text
            pal = res.json()["palette"]
            assert pal["ink_contrast"] >= 4.5, f"Low ink contrast for {hx}/{mode}: {pal}"
            assert pal["accent_contrast"] >= 4.5, f"Low accent contrast for {hx}/{mode}: {pal}"

        # 2. Run social card with custom primary color #226448 (light)
        j0 = client.post(
            "/api/admin/local-workshop/jobs",
            json={
                "skill_id": "workshop-social-card-local",
                "node_id": "node-style-1",
                "title": "家庭保障健康森绿定制卡",
                "source_text": "第一配齐百万医疗险。\n第二做足重疾险保额。\n第三做好健康告知留痕。\n第四定期检视家庭保单。",
                "options": {
                    "primary_color": "#226448",
                    "tone_mode": "light",
                    "deck_format": "xhs_3x4",
                    "max_cards": 3,
                },
                "auto_install_packs": False,
            },
        ).json()
        assert runner.poll_once(lanes="skill_exec") is True
        j0_done = client.get(f"/api/admin/local-workshop/jobs/{j0['job_id']}").json()
        assert j0_done["status"] == "succeeded"
        assert len(j0_done["outputs"]) >= 2

        # 3. Natural-language color + tone + layout feedback updates overlay & renders cleanly
        ref = client.post(
            f"/api/admin/local-workshop/jobs/{j0['job_id']}/refine",
            json={"feedback_text": "主色调改成 #9F1239，深色底，改成上下撞色分栏风"},
        )
        assert ref.status_code == 200, ref.text
        j1 = ref.json()["job"]
        ov = j1["applied_overlay"]["style_overrides"]
        assert ov["primary_color"] == "#9F1239"
        assert ov["tone_mode"] == "dark"
        assert ov["layout_archetype"] == "split_header"
        assert runner.poll_once(lanes="skill_exec") is True
        j1_done = client.get(f"/api/admin/local-workshop/jobs/{j1['job_id']}").json()
        assert j1_done["status"] == "succeeded"


def test_style_reference_overlay_and_dedicated_style_clone_skill(tmp_path: Path):
    app = create_app(tmp_path / "data")
    admin_id = _seed(app)

    with TestClient(app) as client:
        _login(client)
        runner = _create_runner(app, client, admin_id, tmp_path / "agent_state")

        # 1. Verify overview includes brand_color_presets, layout_archetypes, and workshop-style-clone-local with Demo
        ov = client.get("/api/admin/local-workshop/overview").json()
        assert len(ov["brand_color_presets"]) >= 6
        assert len(ov["layout_archetypes"]) >= 4
        clone_sk = next(s for s in ov["skills"] if s["id"] == "workshop-style-clone-local")
        assert clone_sk["default_demo"] is not None
        assert len(clone_sk["default_demo"]["outputs"]) >= 2
        assert client.get(clone_sk["default_demo"]["outputs"][0]["asset_url"]).status_code == 200

        # 2. Priority 2: Upload reference image -> deterministic Pillow extraction + authenticated thumbnail
        ref_png = _make_split_header_reference_png()
        ana = client.post(
            "/api/admin/local-workshop/style-reference/analyze",
            data={"use_vlm": "false"},
            files={"file": ("emerald-split-ref.png", ref_png, "image/png")},
        )
        assert ana.status_code == 200, ana.text
        prof = ana.json()
        assert prof["ref_id"].startswith("sref-")
        assert prof["aspect_ratio"] == "3:4"
        assert prof["deck_format"] == "xhs_3x4"
        assert prof["layout_archetype"] == "split_header"
        assert prof["palette"]["ink_contrast"] >= 4.5
        assert client.get(prof["preview_url"]).status_code == 200

        # Apply reference image as Style Overlay to an EXISTING mature skill (workshop-social-card-local)
        j_mature = client.post(
            "/api/admin/local-workshop/jobs",
            json={
                "skill_id": "workshop-social-card-local",
                "node_id": "node-style-1",
                "title": "成熟 Skill 套用参考图风格引导",
                "source_text": "先保大人后保小孩。\n先保障后储蓄理财。\n先保额后保障期限。",
                "options": {"style_reference_id": prof["ref_id"], "max_cards": 3},
                "auto_install_packs": False,
            },
        ).json()
        assert j_mature["applied_overlay"]["style_overrides"]["primary_color"] == prof["primary_color"]
        assert j_mature["applied_overlay"]["style_overrides"]["layout_archetype"] == "split_header"
        assert runner.poll_once(lanes="skill_exec") is True
        assert client.get(f"/api/admin/local-workshop/jobs/{j_mature['job_id']}").json()["status"] == "succeeded"

        # 3. Priority 3: Run dedicated `workshop-style-clone-local` Skill with new text + reference image
        j_clone = client.post(
            "/api/admin/local-workshop/jobs",
            json={
                "skill_id": "workshop-style-clone-local",
                "node_id": "node-style-1",
                "title": "40岁家庭财务安全垫三步法",
                "source_text": (
                    "第一步：预留6至12个月家庭刚性应急生活费。\n"
                    "第二步：配齐百万医疗险、重疾险与定期寿险兜底极端风险。\n"
                    "第三步：用写进合同的长期确定现金流锁定教育金与养老底仓。\n"
                    "第四步：超过5年不用的闲钱再做长期分散配置。"
                ),
                "options": {"style_reference_id": prof["ref_id"], "max_cards": 3},
                "auto_install_packs": False,
            },
        ).json()
        assert j_clone["plan_audit"]["passed"] is True
        assert j_clone["plan_audit"]["contains_skill_source"] is False
        assert runner.poll_once(lanes="skill_exec") is True
        j_clone_done = client.get(f"/api/admin/local-workshop/jobs/{j_clone['job_id']}").json()
        assert j_clone_done["status"] == "succeeded"
        assert len(j_clone_done["outputs"]) >= 2

        # Save cloned style as a reusable Customer Skill with its own fixed Demo
        sess_id = j_clone_done["revision_session_id"]
        saved = client.post(
            f"/api/admin/local-workshop/revisions/{sess_id}/save-customer-skill",
            json={
                "revision_no": 0,
                "name": "我的森绿上下分栏爆款仿版",
                "scope_type": "user",
                "save_as_demo": True,
            },
        )
        assert saved.status_code == 200, saved.text
        sb = saved.json()
        assert sb["demo"] is not None
        assert sb["demo"]["source_type"] == "customer_revision"
        assert client.get(sb["demo"]["outputs"][0]["asset_url"]).status_code == 200
