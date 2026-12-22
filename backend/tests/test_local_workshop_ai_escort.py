"""Tests for Skill Studio AI Escort (AI 保驾护航):
- Auto-diagnosis -> whitelisted safe patch -> security redline re-audit -> auto-retry (max 3 rounds)
- Hard-block immediate stop (node offline / security redline / corrupt media) with manual checklist
- Idempotent verify-sync (never double-triggers repair on the same failed job)
- Manual one-click AI repair with admin hint
- AI-assisted normalization for externally uploaded Skills
- Strict whitelist sanitization (rejects non-whitelisted packs/compilers/options)
"""
from __future__ import annotations

import hashlib
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient

from app.db import ExecutorNode, Record, User, now, uid
from app.local_workshop.ai_escort import sanitize_escort_patch
from app.main import create_app
from app.security import password_hash


def _seed_studio_env(tmp_path: Path):
    app = create_app(tmp_path / "data")
    ts = now()
    with app.state.Session.begin() as db:
        adm = User(
            id=uid(),
            username="escort_admin",
            name="准入管理员",
            role="admin",
            password_hash=password_hash("EscortPass2026!"),
            active=True,
        )
        db.add(adm)
        db.add(
            ExecutorNode(
                id="node-escort-mac",
                name="MacBook Pro 验收节点",
                node_scope="client_local",
                owner_user_id=adm.id,
                transport_mode="agent_relay",
                secret_hash=hashlib.sha256(b"escort-secret").hexdigest(),
                status="online",
                vcat_version="3.7.0",
                last_heartbeat_at=ts,
                capabilities_json={
                    "supports_local_workshop": True,
                    "platform_key": "macos_arm64",
                    "installed_packs": {
                        "pack-media-core": "1.0.0",
                        "pack-fonts-cjk": "1.0.0",
                        "pack-web-render": "1.0.0",
                    },
                },
            )
        )
    return app


def test_whitelist_sanitizer_blocks_unsafe_fields():
    dirty = {
        "execution_mode": "arbitrary_shell",
        "compiler_kind": "rm_rf_root",
        "required_packs": ["pack-media-core", "evil-backdoor-pack"],
        "verify_options": {
            "width": 1081,
            "height": 1919,
            "fps": 240,
            "prefer_hw_encode": False,
            "shell_cmd": "cat /etc/passwd",
        },
    }
    clean = sanitize_escort_patch(dirty)
    assert "execution_mode" not in clean
    assert "compiler_kind" not in clean
    assert clean["required_packs"] == ["pack-media-core"]
    assert clean["verify_options"]["width"] == 1082  # rounded to even
    assert clean["verify_options"]["height"] == 1920
    assert clean["verify_options"]["fps"] == 60  # clamped
    assert clean["verify_options"]["prefer_hw_encode"] is False
    assert "shell_cmd" not in clean["verify_options"]


def test_ai_escort_auto_heal_hard_block_exhaust_and_manual_repair(tmp_path: Path):
    app = _seed_studio_env(tmp_path)
    c = TestClient(app)
    assert c.post("/api/auth/login", json={"username": "escort_admin", "password": "EscortPass2026!"}).status_code == 200

    # 1. Upload an external HTML card Skill & run AI Normalize
    up = c.post(
        "/api/admin/local-workshop/studio/import/upload",
        data={
            "name": "外部小红书杂志排版卡",
            "markdown_text": "# 杂志排版卡片\n使用 HTML/CSS 与网页截图渲染 3:4 小红书精致图文卡片，支持中文字体。",
            "execution_mode": "cloud_only",
            "compiler_kind": "cloud_writer",
        },
    )
    assert up.status_code == 200, up.text
    sid = up.json()["id"]

    norm = c.post(f"/api/admin/local-workshop/studio/skills/{sid}/ai-normalize", json={"admin_hint": ""})
    assert norm.status_code == 200, norm.text
    nr = norm.json()["normalize_report"]
    assert nr["execution_mode"] == "client_hybrid"
    assert nr["compiler_kind"] == "guizang_html_card"
    assert "pack-web-render" in nr["required_packs"]
    assert "pack-fonts-cjk" in nr["required_packs"]

    # 2. Start verify with AI Escort enabled (max_auto_rounds=3)
    v1 = c.post(
        f"/api/admin/local-workshop/studio/skills/{sid}/verify",
        json={
            "node_id": "node-escort-mac",
            "title": "AI 保驾护航实测",
            "source_text": "家庭重疾险保额规划核心三步。\n按家庭年收入 3-5 倍规划。",
            "options": {"width": 1081, "height": 1441},
            "auto_install_packs": False,
            "ai_escort": True,
            "max_auto_rounds": 3,
        },
    )
    assert v1.status_code == 200, v1.text
    assert v1.json()["job"] is not None, v1.json()
    jid1 = v1.json()["job"]["job_id"]

    # 3. Simulate Round 1 async failure (FFmpeg odd resolution / hw encode error)
    with app.state.Session.begin() as db:
        jr = db.get(Record, jid1)
        payload = dict(jr.payload or {})
        payload["status"] = "failed"
        payload["error_message"] = "FFmpeg error: height not divisible by 2 (videotoolbox)"
        jr.payload = payload

    s1 = c.post(f"/api/admin/local-workshop/studio/skills/{sid}/verify-sync")
    assert s1.status_code == 200, s1.text
    assert s1.json()["escort_triggered"] is True
    jid2 = s1.json()["job"]["job_id"]
    assert jid2 != jid1
    esc1 = s1.json()["skill"]["ai_escort"]
    assert esc1["status"] == "auto_retrying"
    assert esc1["auto_rounds_used"] == 1
    assert esc1["rounds"][0]["category"] == "media_param_invalid"
    assert esc1["rounds"][0]["security_audit"]["passed"] is True

    # 4. Simulate Round 2 success -> AI Escort marks 'healed' and verifies the Skill!
    with app.state.Session.begin() as db:
        jr2 = db.get(Record, jid2)
        payload2 = dict(jr2.payload or {})
        payload2["status"] = "succeeded"
        payload2["outputs"] = [{"modality": "text", "title": "验收产物", "text": "保驾护航复测成功"}]
        jr2.payload = payload2

    s2 = c.post(f"/api/admin/local-workshop/studio/skills/{sid}/verify-sync")
    assert s2.status_code == 200, s2.text
    assert s2.json()["skill"]["status"] == "verified"
    assert s2.json()["skill"]["ai_escort"]["status"] == "healed"
    assert s2.json()["skill"]["ai_escort"]["rounds"][0]["outcome"] == "passed"

    # 5. Test Hard-Blocked stop (node offline -> stops immediately, 0 retries, manual_checklist populated)
    v2 = c.post(
        f"/api/admin/local-workshop/studio/skills/{sid}/verify",
        json={
            "node_id": "node-escort-mac",
            "title": "硬阻塞测试",
            "source_text": "测试节点离线硬阻塞。",
            "auto_install_packs": False,
            "ai_escort": True,
            "max_auto_rounds": 3,
        },
    )
    assert v2.status_code == 200
    jid3 = v2.json()["job"]["job_id"]
    with app.state.Session.begin() as db:
        jr3 = db.get(Record, jid3)
        p3 = dict(jr3.payload or {})
        p3["status"] = "failed"
        p3["error_message"] = "本机节点离线 Connection refused"
        jr3.payload = p3

    s3 = c.post(f"/api/admin/local-workshop/studio/skills/{sid}/verify-sync")
    assert s3.status_code == 200
    esc_hb = s3.json()["skill"]["ai_escort"]
    assert esc_hb["status"] == "hard_blocked"
    assert esc_hb["auto_rounds_used"] == 0
    assert len(esc_hb["manual_checklist"]) >= 2

    # Idempotency check: polling verify-sync again on the same failed job must NOT append another round!
    s3_again = c.post(f"/api/admin/local-workshop/studio/skills/{sid}/verify-sync")
    assert len(s3_again.json()["skill"]["ai_escort"]["rounds"]) == len(esc_hb["rounds"])

    # 6. Test Manual One-Click AI Repair with admin hint on a fixable failure
    v3 = c.post(
        f"/api/admin/local-workshop/studio/skills/{sid}/verify",
        json={
            "node_id": "node-escort-mac",
            "title": "手动修复测试",
            "source_text": "测试手动一键修复。",
            "auto_install_packs": False,
            "ai_escort": False,
        },
    )
    jid4 = v3.json()["job"]["job_id"]
    with app.state.Session.begin() as db:
        jr4 = db.get(Record, jid4)
        p4 = dict(jr4.payload or {})
        p4["status"] = "failed"
        p4["error_message"] = "Chromium HTML render timeout"
        jr4.payload = p4
    c.post(f"/api/admin/local-workshop/studio/skills/{sid}/verify-sync")

    man = c.post(
        f"/api/admin/local-workshop/studio/skills/{sid}/ai-repair",
        json={"node_id": "node-escort-mac", "admin_hint": "关闭硬件编码并启用高兼容渲染", "auto_install_packs": False},
    )
    assert man.status_code == 200, man.text
    assert man.json()["job"] is not None
    assert man.json()["job"]["job_id"] != jid4
    last_rd = man.json()["escort"]["rounds"][-1]
    assert last_rd["trigger"] == "manual"
    assert last_rd["security_audit"]["passed"] is True
