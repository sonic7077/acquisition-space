"""Tests for Unified Media Studio Version Tree, 0-AI Visual Restyle, Personal Brand Visual & SettingsPage OSS reuse."""
from __future__ import annotations

from pathlib import Path
from fastapi.testclient import TestClient

from backend.app.main import create_app
from backend.app.db import Record, now, uid
from backend.app.local_workshop.demo_storage import (
    PlatformOssDemoStorageAdapter,
    get_workshop_cos_client,
)


def _login(client: TestClient, username: str, password: str) -> dict[str, str]:
    res = client.post("/api/auth/login", json={"username": username, "password": password})
    assert res.status_code == 200, res.text
    return {}


def _seed_draft(app, owner_id: str, *, skill: str = "tietu-writer", title: str = "35岁家庭重疾险配置避坑指南") -> str:
    draft_id = uid()
    ts = now()
    with app.state.Session() as db:
        db.add(
            Record(
                id=draft_id,
                kind="drafts",
                owner_id=owner_id,
                payload={
                    "title": title,
                    "cover": title,
                    "skill": skill,
                    "version": 1,
                    "approved_version": 1,
                    "content": (
                        "先大人后小孩：家庭经济支柱才是孩子最大的保单。\n"
                        "先保障后理财：医疗险、意外险、重疾险先打好底，再考虑长期储蓄。\n"
                        "保额优先于期限：35岁建议重疾保额至少覆盖3到5年收入。\n"
                        "健康告知如实填写：切忌隐瞒体检异常导致后续理赔纠纷。"
                    ),
                },
                created_at=ts,
                updated_at=ts,
            )
        )
        db.commit()
    return draft_id


def test_personal_brand_visual_all_roles_and_unified_card_tree(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("WORKSHOP_DEMO_STORAGE", "local_server")
    app = create_app(tmp_path)
    client = TestClient(app)
    admin_hdr = _login(client, "admin", "admin")

    # 1. Admin can configure personal brand visual defaults (previously blocked on PersonalSettingsPage)
    r_get = client.get("/api/me/brand-visual", headers=admin_hdr)
    assert r_get.status_code == 200, r_get.text
    assert r_get.json()["scope"] == "personal"

    r_put = client.put(
        "/api/me/brand-visual",
        headers=admin_hdr,
        json={"primary_color": "#226448", "surface_mode": "light", "layout_archetype": "editorial_framed", "enabled": True},
    )
    assert r_put.status_code == 200, r_put.text
    assert r_put.json()["primary_color"] == "#226448"

    me = client.get("/api/auth/me", headers=admin_hdr).json()
    draft_id = _seed_draft(app, me["id"], skill="tietu-writer")

    # 2. Fetch unified tree -> excludes workshop-style-clone-local, inherits brand_visual, recommends xhs_cards_3x4
    tree_res = client.get(f"/api/media-studio/drafts/{draft_id}/tree?modality=card&version=1", headers=admin_hdr)
    assert tree_res.status_code == 200, tree_res.text
    tree_data = tree_res.json()
    assert tree_data["default_preset_id"] == "xhs_cards_3x4"
    assert tree_data["brand_visual"]["primary_color"] == "#226448"
    tpl_ids = {t["id"] for t in tree_data["templates"]}
    assert "workshop-style-clone-local" not in tpl_ids

    # 3. Create root Demo node v0 (server fallback)
    r_v0 = client.post(
        f"/api/media-studio/drafts/{draft_id}/nodes",
        headers=admin_hdr,
        json={"modality": "card", "draft_version": 1, "force_server_fallback": True},
    )
    assert r_v0.status_code == 200, r_v0.text
    v0 = r_v0.json()["node"]
    assert v0["version_label"] == "v0"
    assert v0["style_overlay"]["brand_primary_color"] == "#226448"
    assert v0["demo_status"] == "succeeded"
    assert len(v0["demo_outputs"]) >= 2
    # Preview file is served with HTTP 200
    f_res = client.get(v0["demo_outputs"][0]["preview_url"], headers=admin_hdr)
    assert f_res.status_code == 200
    assert len(f_res.content) > 500

    # 4. ⚡ 0 AI Visual Restyle from v0 -> v1 (changing color & dark surface MUST be 0 AI & keep exact content_manifest)
    r_v1 = client.post(
        f"/api/media-studio/nodes/{v0['node_id']}/restyle",
        headers=admin_hdr,
        json={"brand_primary_color": "#C8442C", "brand_surface_mode": "dark", "font_scale": 1.12, "force_server_fallback": True},
    )
    assert r_v1.status_code == 200, r_v1.text
    v1 = r_v1.json()["node"]
    assert v1["version_label"] == "v1"
    assert v1["parent_node_id"] == v0["node_id"]
    assert v1["channel_type"] == "visual_restyle"
    assert v1["ai_invoked"] is False
    assert v1["tts_reused"] is True
    assert v1["content_manifest"] == v0["content_manifest"]
    assert v1["style_overlay"]["brand_primary_color"] == "#C8442C"
    assert v1["style_overlay"]["brand_surface_mode"] == "dark"

    # 5. Branching: refine v1 visually via natural language -> v1.1 STILL 0 AI!
    r_v11 = client.post(
        f"/api/media-studio/nodes/{v1['node_id']}/refine",
        headers=admin_hdr,
        json={"feedback_text": "换成浅色底，字号更大一点", "force_server_fallback": True},
    )
    assert r_v11.status_code == 200, r_v11.text
    v11 = r_v11.json()["node"]
    assert v11["version_label"] == "v1.1"
    assert v11["ai_invoked"] is False
    assert v11["channel_type"] == "visual_restyle"

    # 6. Branch from v0 semantically -> v2 invokes AI semantic path & adjusts page count to 3!
    r_v2 = client.post(
        f"/api/media-studio/nodes/{v0['node_id']}/refine",
        headers=admin_hdr,
        json={"feedback_text": "把文案精简缩成3页并更犀利", "force_server_fallback": True},
    )
    assert r_v2.status_code == 200, r_v2.text
    v2 = r_v2.json()["node"]
    assert v2["version_label"] == "v2"
    assert v2["ai_invoked"] is True
    assert v2["channel_type"] == "semantic_refine"
    assert len(v2["content_manifest"]["cards"]) == 3

    # 7. 0 AI Multi-size formal export on v1 (2 presets + custom size)
    r_exp = client.post(
        f"/api/media-studio/nodes/{v1['node_id']}/export-finals",
        headers=admin_hdr,
        json={
            "preset_ids": ["xhs_cards_3x4", "moments_square_1x1"],
            "custom_spec": {"width": 1200, "height": 1200, "image_format": "png"},
            "force_server_fallback": True,
        },
    )
    assert r_exp.status_code == 200, r_exp.text
    exports = r_exp.json()["exports"]
    assert len(exports) == 3
    for e in exports:
        assert e["ai_invoked"] is False
        assert e["status"] == "succeeded"
        assert len(e["outputs"]) >= 1

    # 8. Deliver high-res formal export to draft Assets; fake/demo ID must be rejected
    r_bad = client.post(
        f"/api/media-studio/nodes/{v1['node_id']}/exports/demo-fake-id/deliver",
        headers=admin_hdr,
        json={},
    )
    assert r_bad.status_code == 404

    first_export_id = exports[0]["export_id"]
    r_del = client.post(
        f"/api/media-studio/nodes/{v1['node_id']}/exports/{first_export_id}/deliver",
        headers=admin_hdr,
        json={},
    )
    assert r_del.status_code == 200, r_del.text
    del_data = r_del.json()
    assert del_data["ok"] is True
    assert del_data["recommended_platform"] == "小红书"
    assert del_data["content_type"] == "image"
    assert len(del_data["attached_asset_ids"]) >= 2

    # 9. Star v1 as personal reusable template -> visible in /api/me/brand-visual & editable/deletable
    r_star = client.post(
        f"/api/media-studio/nodes/{v1['node_id']}/save-template",
        headers=admin_hdr,
        json={"name": "我的暗黑朱红卡片", "summary": "实测爆款配色", "pin_demo": True},
    )
    assert r_star.status_code == 200, r_star.text
    tpl_id = r_star.json()["template"]["id"]
    bv_after = client.get("/api/me/brand-visual", headers=admin_hdr).json()
    assert any(t["id"] == tpl_id for t in bv_after["my_templates"])

    r_patch = client.patch(f"/api/me/templates/{tpl_id}", headers=admin_hdr, json={"name": "暗黑朱红高对比模板"})
    assert r_patch.status_code == 200
    assert r_patch.json()["name"] == "暗黑朱红高对比模板"

    r_rm = client.delete(f"/api/me/templates/{tpl_id}", headers=admin_hdr)
    assert r_rm.status_code == 200


def test_unified_video_tree_0ai_restyle_and_export(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("WORKSHOP_DEMO_STORAGE", "local_server")
    app = create_app(tmp_path)
    client = TestClient(app)
    admin_hdr = _login(client, "admin", "admin")
    me = client.get("/api/auth/me", headers=admin_hdr).json()
    draft_id = _seed_draft(app, me["id"], skill="douyin-writer", title="2026年金险复利真相")

    r_v0 = client.post(
        f"/api/media-studio/drafts/{draft_id}/nodes",
        headers=admin_hdr,
        json={"modality": "video", "draft_version": 1, "force_server_fallback": True},
    )
    assert r_v0.status_code == 200, r_v0.text
    v0 = r_v0.json()["node"]
    assert v0["modality"] == "video"
    assert v0["demo_status"] == "succeeded"
    assert len(v0["demo_outputs"]) >= 1

    # 0-AI color restyle on video node -> 0 AI, TTS reused!
    r_v1 = client.post(
        f"/api/media-studio/nodes/{v0['node_id']}/restyle",
        headers=admin_hdr,
        json={"brand_primary_color": "#22509E", "brand_surface_mode": "dark", "safe_area": "douyin", "force_server_fallback": True},
    )
    assert r_v1.status_code == 200, r_v1.text
    v1 = r_v1.json()["node"]
    assert v1["ai_invoked"] is False
    assert v1["tts_reused"] is True
    assert v1["content_manifest"] == v0["content_manifest"]


def test_workshop_reuses_platform_settings_oss_without_env_vars(tmp_path: Path, monkeypatch):
    for k in ("WORKSHOP_DEMO_STORAGE", "WORKSHOP_OSS_BUCKET", "WORKSHOP_OSS_ACCESS_KEY", "WORKSHOP_OSS_SECRET_KEY", "ACQ_COS_BUCKET", "ACQ_COS_SECRET_ID", "ACQ_COS_SECRET_KEY"):
        monkeypatch.delenv(k, raising=False)
    app = create_app(tmp_path)
    # Persist unified OSS config in SettingsPage Record (simulating admin configuring SettingsPage -> 对象存储 OSS)
    with app.state.Session() as db:
        enc_sk = app.state.secrets.encrypt("dummy-secret-key-for-unit-test")
        db.add(
            Record(
                id="system-settings",
                kind="system_settings",
                owner_id="system",
                payload={
                    "oss": {
                        "enabled": True,
                        "provider": "tencent_cos",
                        "bucket": "huoke-workshop-1303033034",
                        "endpoint": "https://cos.ap-beijing.myqcloud.com",
                        "region": "ap-beijing",
                        "prefix": "acq",
                        "access_key_id": "AKID_UNIT_TEST",
                        "access_key_secret_encrypted": enc_sk,
                    }
                },
                created_at=now(),
                updated_at=now(),
            )
        )
        db.commit()

    client_obj = get_workshop_cos_client(tmp_path)
    assert isinstance(client_obj, PlatformOssDemoStorageAdapter)
    desc = client_obj.describe()
    assert desc["cos_enabled"] is True
    assert desc["source"] == "platform_settings_oss"
    assert desc["bucket"] == "huoke-workshop-1303033034"
    assert client_obj.make_object_key("skill-a", "demo.webp") == "acq/workshop-demos/skill-a/demo.webp"


def test_local_extracted_audio_transcript_and_studio_template_sync(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("WORKSHOP_DEMO_STORAGE", "local_server")
    app = create_app(tmp_path)
    client = TestClient(app)
    admin_hdr = _login(client, "admin", "admin")
    me = client.get("/api/auth/me", headers=admin_hdr).json()

    # 1. Seed material & mock transcribe_uploaded_media_file to verify local_extracted_audio metadata flow
    mat_id = uid()
    ts = now()
    with app.state.Session() as db:
        db.add(
            Record(
                id=mat_id,
                kind="materials",
                owner_id=me["id"],
                payload={"title": "本机零上传抽轨测试素材", "body": "", "source_url": "https://example.com/v/1"},
                created_at=ts,
                updated_at=ts,
            )
        )
        # Seed a studio-published card template to verify Phase 3 sync into Unified Media Studio
        db.add(
            Record(
                id="studio-copy-test-card",
                kind="workshop_studio_skills",
                owner_id=me["id"],
                payload={
                    "id": "studio-copy-test-card",
                    "name": "高净值财税图解卡片（副本）",
                    "description": "管理员准入中心新上架模板",
                    "status": "lab_published",
                    "execution_mode": "client_hybrid",
                    "tags": {
                        "input_modalities": ["text"],
                        "output_modalities": ["card_images"],
                        "target_channels": ["xiaohongshu"],
                    },
                },
                created_at=ts,
                updated_at=ts,
            )
        )
        db.commit()

    import backend.app.integrations.transcript as transcript_mod

    monkeypatch.setattr(
        transcript_mod,
        "transcribe_uploaded_media_file",
        lambda _app, _raw, _fn: "这是通过本机抽离的 16kHz 轻量音频转写得到的完整逐字稿。",
    )
    r_tr = client.post(
        f"/api/materials/{mat_id}/transcript/manual",
        headers=admin_hdr,
        files={"file": ("demo.extracted.mp3", b"ID3-fake-audio-bytes" * 100, "audio/mpeg")},
        data={"source_mode": "local_extracted_audio", "original_size_bytes": str(200 * 1024 * 1024)},
    )
    assert r_tr.status_code == 200, r_tr.text
    tr_data = r_tr.json()
    assert tr_data["source"] == "local_extracted_audio"
    assert "本机零上传抽轨转写完成" in tr_data["stage"]
    assert "节省" in tr_data["stage"]

    # 2. Verify studio-published skill appears directly in Unified Media Studio template picker
    draft_id = _seed_draft(app, me["id"], skill="tietu-writer")
    tree_res = client.get(f"/api/media-studio/drafts/{draft_id}/tree?modality=card&version=1", headers=admin_hdr)
    assert tree_res.status_code == 200
    tpl_ids = {t["id"] for t in tree_res.json()["templates"]}
    assert "studio-copy-test-card" in tpl_ids

