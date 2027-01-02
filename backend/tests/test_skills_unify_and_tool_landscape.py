"""Regression suite for Skills unification, zero auto-server-fallback, tool-landscape DB tables,
Jaycen v5 pixel pack/op, Markmap clean whiteboard & 3-line badge parity, Guizang multi-page cards,
and 7 newly onboarded Skills.
"""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tarfile
import wave

from fastapi import HTTPException
from fastapi.testclient import TestClient
import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app import pixel_media as pm
from backend.app.db import Record, User, now
from backend.app.local_workshop import packs as ws_packs
from backend.app.local_workshop import studio as ws_studio
from backend.app.local_workshop.timeline_bundler import build_timeline_dispatch_payload, prepare_pixel_bundle
from backend.app.main import create_app
from executor import skill_runtime as sr


def _login(client: TestClient) -> None:
    r = client.post("/api/auth/login", json={"username": "admin", "password": "admin"})
    assert r.status_code == 200, r.text


def _seed_draft(app) -> tuple[str, str]:
    ts = now()
    with app.state.Session.begin() as db:
        admin = db.query(User).filter(User.role == "admin").first()
        assert admin is not None
        db.add(
            Record(
                id="draft-unify-01",
                kind="drafts",
                owner_id=admin.id,
                payload={
                    "title": "家庭重疾险避坑指南",
                    "status": "approved",
                    "version": 1,
                    "body": "第一条：先保大人再保小孩。\n第二条：百万医疗险和重疾险不能互相替代。\n第三条：保额优先覆盖3到5年收入损失。\n第四条：健康告知必须如实填写。",
                },
                created_at=ts,
                updated_at=ts,
            )
        )
        return admin.id, "draft-unify-01"


def test_no_auto_server_fallback_in_pixel_media_and_media_tree(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("ACQUISITION_AUTO_DEMOS", "0")
    app = create_app(tmp_path / "data")
    admin_id, draft_id = _seed_draft(app)

    # 1. pixel_media.generate refuses automatic server fallback when no thick client is online
    monkeypatch.setattr(pm, "llm_director_ready", lambda *_: True)
    monkeypatch.setattr(pm, "lanshu_runtime_ready", lambda: True)
    monkeypatch.setattr(pm, "markmap_runtime_ready", lambda: True)
    monkeypatch.setattr(pm, "generate_minimax_narration", lambda *a, **kw: pytest.fail("Should fail before TTS when no client online"))
    for scheme in ("flat", "markmap", "lanshu", "pixel"):
        with pytest.raises(pm.RenderError, match="已关闭自动回落服务器渲染"):
            pm.generate(
                tmp_path / f"work-{scheme}",
                {"scheme": scheme, "requested_by": admin_id, "render_mode": "auto"},
                lambda *_: None,
                app=app,
            )

    # 2. Explicit manual transition switch `render_mode='cloud_only'` still bypasses client dispatch
    assert pm._try_render_timeline_via_client(
        app,
        tmp_path / "work-cloud",
        {"scheme": "flat", "requested_by": admin_id, "render_mode": "cloud_only"},
        lambda *_: None,
    ) is False

    # 3. media_tree refuses automatic server fallback when no thick client is online (409)
    with TestClient(app) as client:
        _login(client)
        r_fail = client.post(
            f"/api/media-studio/drafts/{draft_id}/nodes",
            json={"modality": "card", "draft_version": 1},
        )
        assert r_fail.status_code == 409, r_fail.text
        assert "已关闭自动回落服务器渲染" in r_fail.text

        # Explicit transition flag `force_server_fallback=True` still works
        r_ok = client.post(
            f"/api/media-studio/drafts/{draft_id}/nodes",
            json={"modality": "card", "draft_version": 1, "force_server_fallback": True},
        )
        assert r_ok.status_code == 200, r_ok.text
        assert r_ok.json()["node"]["execution_mode"] == "server_fallback"


def test_tool_landscape_tables_api_and_importer_skill(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("ACQUISITION_AUTO_DEMOS", "0")
    app = create_app(tmp_path / "data")
    with TestClient(app) as client:
        _login(client)

        snap = client.get("/api/admin/local-workshop/tool-landscape")
        assert snap.status_code == 200, snap.text
        data = snap.json()
        tool_ids = {t["tool_id"] for t in data["client_tools"]}
        assert {"media.ffmpeg", "browser.chromium_cdp", "runtime.python_pixel_jaycen"}.issubset(tool_ids)

        skill_ids = {s["skill_id"] for s in data["skill_demands"]}
        assert {
            "workshop-timeline-flat",
            "workshop-timeline-markmap",
            "workshop-timeline-lanshu",
            "copy-pixel-explainer",
            "copy-baoyu-xhs-images",
            "copy-baoyu-infographic",
            "copy-baoyu-cover-image",
            "copy-42-mofang",
            "copy-gameworld-science-koubo",
            "copy-kepu-caption-formula",
            "copy-writing-agent-pro",
        }.issubset(skill_ids)

        # Verify enriched UI table fields on both Skills list (Table 1) and Client Tools (Table 2)
        flat_sk = next(s for s in data["skill_demands"] if s["skill_id"] == "workshop-timeline-flat")
        assert flat_sk["supports_thick_client"] is True
        assert "text" in flat_sk["input_modalities"]
        assert "video_landscape" in flat_sk["output_modalities"]
        assert len(flat_sk["required_tools"]) >= 3
        assert all(rt.get("tool_name") for rt in flat_sk["required_tools"])

        mofang_sk = next(s for s in data["skill_demands"] if s["skill_id"] == "copy-42-mofang")
        assert mofang_sk["supports_thick_client"] is False
        assert "wechat_mp" in mofang_sk["target_channels"]

        ff_tool = next(t for t in data["client_tools"] if t["tool_id"] == "media.ffmpeg")
        assert isinstance(ff_tool.get("cos_artifacts"), list) and len(ff_tool["cos_artifacts"]) >= 3
        assert isinstance(ff_tool.get("used_by_skills"), list) and len(ff_tool["used_by_skills"]) >= 4

        # Register a new Skill demanding an uncovered tool -> shows up in domain_summary.uncovered_tools
        r_put_sk = client.put(
            "/api/admin/local-workshop/tool-landscape/skills/custom-3d-blender",
            json={
                "skill_name": "3D 渲染实验",
                "execution_mode": "client_hybrid",
                "modality": "video",
                "required_tools": [
                    {"tool_id": "render.blender_cli", "domain": "3d_rendering", "purpose": "3D 场景渲染", "mandatory": True}
                ],
                "notes": "待评估是否扩充 3D 工具栈",
            },
        )
        assert r_put_sk.status_code == 200, r_put_sk.text

        snap2 = client.get("/api/admin/local-workshop/tool-landscape").json()
        dom_3d = next((d for d in snap2["domain_summary"] if d["domain"] == "3d_rendering"), None)
        assert dom_3d is not None
        assert "render.blender_cli" in dom_3d["uncovered_tools"]
        assert dom_3d["skill_count"] == 1

        # Add the tool to Table 1 -> uncovered gap clears
        r_put_tool = client.put(
            "/api/admin/local-workshop/tool-landscape/tools/render.blender_cli",
            json={
                "name": "Blender CLI",
                "domain": "3d_rendering",
                "pack_id": "pack-blender",
                "size_mb_estimate": 320.0,
                "status": "active",
            },
        )
        assert r_put_tool.status_code == 200, r_put_tool.text
        snap3 = client.get("/api/admin/local-workshop/tool-landscape").json()
        dom_3d_after = next(d for d in snap3["domain_summary"] if d["domain"] == "3d_rendering")
        assert dom_3d_after["uncovered_tools"] == []

    # Dedicated importer skill exists and specifies cost-comparison human decision gate
    skill_md = ROOT / "skills" / "skill-onboarding-importer" / "SKILL.md"
    assert skill_md.is_file()
    md_text = skill_md.read_text(encoding="utf-8")
    assert "GET /api/admin/local-workshop/tool-landscape" in md_text
    assert "保留原工具" in md_text and "更换现有工具" in md_text or "改用现有工具" in md_text
    assert "绝不静默降级效果" in md_text


def test_markmap_clean_whiteboard_and_three_line_badge_parity():
    layout = {
        "nodes": [
            {"i": 0, "depth": 0, "text": "保险配置核心"},
            {"i": 1, "depth": 1, "text": "百万医疗险保额200万"},
            {"i": 2, "depth": 1, "text": "重疾险覆盖3年收入损失"},
        ]
    }
    timing = {"total": 20.0, "sentences": []}
    raw_sb = {
        "shots": [{"at": {"t": 0.0}, "fit": "all", "dur": 0.0}, {"at": {"t": 2.0}, "fit": [1, 2], "dur": 0.8}],
        "strokes": [
            {"kind": "sticky", "targets": [1], "text": "重点记住", "at": {"t": 3.0}},
            {"kind": "arrow", "from": 1, "to": 2, "at": {"t": 6.0}},
            {"kind": "label", "targets": [2], "text": "避坑", "at": {"t": 9.0}},
            {"kind": "circle", "targets": [1], "at": {"t": 11.0}},
        ],
    }
    persona = {
        "name": "张明",
        "industry": "保险经纪人",
        "org": "明亚保险经纪",
        "license_no": "执业证号 202600018888",
    }

    sb_clean = sr._mm_sanitize_and_solve_storyboard(
        raw_sb, layout, timing, owner_persona=persona, markmap_style="clean", badge_enabled=True
    )
    clean_kinds = {st["kind"] for st in sb_clean["strokes"]}
    assert clean_kinds.issubset({"highlight", "underline", "circle", "strike"})
    assert sb_clean["badge"] is not False
    assert sb_clean["badge"]["name"] == "张明"
    assert sb_clean["badge"]["role"] == "保险经纪人"
    assert sb_clean["badge"]["org"] == "明亚保险经纪"
    assert sb_clean["badge"]["license_no"] == "执业证号 202600018888"

    sb_no_badge = sr._mm_sanitize_and_solve_storyboard(
        raw_sb, layout, timing, owner_persona=persona, markmap_style="rich", badge_enabled=False
    )
    assert sb_no_badge["badge"] is False
    rich_kinds = {st["kind"] for st in sb_no_badge["strokes"]}
    assert "sticky" in rich_kinds or "arrow" in rich_kinds


def test_pack_pixel_jaycen_and_dispatch_plan(tmp_path: Path):
    data_dir = tmp_path / "data"
    art = ws_packs.ensure_pack_artifact(data_dir, "pack-pixel-jaycen", "noarch")
    assert art is not None
    arch_path = ws_packs.packs_root(data_dir) / art["relative_path"]
    assert arch_path.is_file()
    with tarfile.open(arch_path, "r:gz") as tar:
        names = set(tar.getnames())
    assert "manifest.json" in names
    assert "scripts/pixel_video.py" in names
    assert "scripts/pixkit.py" in names
    assert "scripts/jaycen_bridge.py" in names
    assert "scripts/jaycen_upstream/fonts/Zpix.ttf" in names

    # Prepare pixel bundle & build audited render.pixel_video dispatch payload
    work = tmp_path / "pixel_work"
    work.mkdir()
    with wave.open(str(work / "narration.wav"), "wb") as wf:
        wf.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        wf.writeframes(bytes([7, 0, 249, 255]) * 16000)
    (work / "captions.json").write_text(json.dumps([[0.0, 2.0, "像素测试讲解"]]), encoding="utf-8")
    spec = {"title": "像素测试", "body": "像素测试讲解", "scheme": "pixel", "variant": "arcade", "aspect_ratio": "16:9"}
    bundle = prepare_pixel_bundle(work, spec)
    assert bundle["engine"] == "pixel"
    dispatch = build_timeline_dispatch_payload(
        data_dir=data_dir,
        job_id="px-test-1",
        bundle_info=bundle,
        node_info={"platform_key": "macos_arm64", "installed_packs": {}},
        render_tier="demo",
    )
    assert dispatch["plan"]["steps"][0]["op"] == "render.pixel_video"
    assert "pack-pixel-jaycen" in dispatch["plan"]["pack_requirements"]
    assert "render.pixel_video" in sr.ALLOWED_ATOMIC_OPS


def test_guizang_multipage_lanshu_deadcode_removed_framevideo_guard_and_7_new_skills():
    # 1. Dead fake compile_lanshu_html_video_plan must be removed
    assert not hasattr(ws_studio, "compile_lanshu_html_video_plan")

    # 2. Guizang compiles multi-page 3:4 carousel (>= 2 snapshot steps)
    gz_plan = ws_studio.compile_guizang_html_card_plan(
        job_id="gz-1",
        skill_id="copy-guizang-social-card",
        title="买保险先看这四条",
        source_text="第一条：先保大人再保小孩。\n第二条：医疗险和重疾险互补。\n第三条：保额覆盖三到五年收入。\n第四条：健康告知必须如实。",
        options={"render_tier": "demo"},
    )
    assert len(gz_plan["steps"]) >= 2
    assert all(s["op"] == "render.html_snapshot" for s in gz_plan["steps"])
    assert gz_plan["steps"][0]["params"]["width"] == 540
    assert gz_plan["steps"][0]["params"]["height"] == 720

    # 3. FrameVideo polish refuses missing video input instead of faking text PPT
    with pytest.raises(HTTPException) as exc_info:
        ws_studio.compile_studio_skill_plan(
            {"id": "copy-framevideo-compositor", "compiler_kind": "framevideo_polish"},
            job_id="fv-1",
            title="数字人测试",
            source_text="口播文案",
            video_token=None,
        )
    assert exc_info.value.status_code == 422

    # 4. All 7 newly onboarded Skills exist in LEGACY_SKILL_CATALOG as cloud_only with zero local packs
    by_sid = {item["skill_id"]: item for item in ws_studio.LEGACY_SKILL_CATALOG}
    expected_new = [
        "copy-baoyu-xhs-images",
        "copy-baoyu-infographic",
        "copy-baoyu-cover-image",
        "copy-42-mofang",
        "copy-gameworld-science-koubo",
        "copy-kepu-caption-formula",
        "copy-writing-agent-pro",
    ]
    for sid in expected_new:
        assert sid in by_sid, f"Missing newly onboarded skill {sid}"
        assert by_sid[sid]["execution_mode"] == "cloud_only"
        assert by_sid[sid]["required_packs"] == []


def test_tool_cos_artifacts_table3_no_runtime_build_and_local_prune(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("ACQUISITION_AUTO_DEMOS", "0")

    class _FakeCos:
        bucket = "test-bucket-123"
        region = "ap-beijing"

        def __init__(self) -> None:
            self.objects: dict[str, bytes] = {}

        def get_object_bytes(self, key: str, **_kw):
            return self.objects.get(key)

        def head_object(self, key: str):
            raw = self.objects.get(key)
            return {"size_bytes": len(raw)} if raw is not None else None

        def put_object(self, key: str, data: bytes, **_kw):
            self.objects[key] = bytes(data)

        def put_file(self, key: str, path: Path, **_kw):
            self.objects[key] = Path(path).read_bytes()

        def download_to_file(self, key: str, dest: Path):
            raw = self.objects.get(key)
            if raw is None:
                return False
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(raw)
            return True

    fake_cos = _FakeCos()

    # 1. Verify domestic PyPI mirrors are prioritized ahead of files.pythonhosted.org
    cands = ws_packs._candidate_wheel_urls(ws_packs.FALLBACK_IMAGEIO_FFMPEG_WHEELS["windows_x64"]["url"])
    assert "mirrors.cloud.tencent.com/pypi/packages/" in cands[0]
    assert "mirrors.aliyun.com/pypi/packages/" in cands[1]
    assert "files.pythonhosted.org" in cands[-1]

    # 2. When COS is active, ensure_pack_artifact refuses runtime download/build by default
    from backend.app.local_workshop import tool_landscape as ws_tl
    data_dir = tmp_path / "data_cos"
    monkeypatch.setattr(ws_packs, "get_workshop_cos_client", lambda *_a, **_kw: fake_cos)
    monkeypatch.setattr(ws_tl, "get_workshop_cos_client", lambda *_a, **_kw: fake_cos)
    called = []
    art_missing = ws_packs.ensure_pack_artifact(
        data_dir,
        "pack-media-core",
        "windows_x64",
        allow_remote_fetch=True,
        wheel_fetcher=lambda u, d: called.append(u),
    )
    assert art_missing is None
    assert called == [], "Must NOT download/build pack at runtime when COS is active"

    # 3. Explicit prebuild uploads to COS and prunes local .tar.gz off server disk
    art_pj = ws_packs.ensure_pack_artifact(
        data_dir,
        "pack-pixel-jaycen",
        "noarch",
        allow_runtime_build=True,
    )
    assert art_pj is not None
    assert art_pj["storage_mode"] == "oss"
    assert art_pj["cos_object_key"].endswith("pack-pixel-jaycen-1.1.1-noarch.tar.gz")
    # Local .tar.gz must be pruned after COS upload; only catalog.json remains on server disk
    assert not (ws_packs.packs_root(data_dir) / art_pj["relative_path"]).exists()
    assert (ws_packs.packs_root(data_dir) / "catalog.json").is_file()

    # 4. Table 3 API exposes tool_cos_artifacts + cos_coverage_summary + sync endpoint
    app = create_app(data_dir)
    with TestClient(app) as client:
        _login(client)
        snap = client.get("/api/admin/local-workshop/tool-landscape").json()
        assert "tool_cos_artifacts" in snap
        assert "cos_coverage_summary" in snap
        pj_row = next(r for r in snap["tool_cos_artifacts"] if r["pack_id"] == "pack-pixel-jaycen")
        assert pj_row["status"] == "ready"
        assert pj_row["tool_id"] == "runtime.python_pixel_jaycen"
        assert pj_row["bucket"] == "test-bucket-123"
        assert pj_row["cos_url"].startswith("https://test-bucket-123.cos.ap-beijing.myqcloud.com/")

        win_row = next(
            r for r in snap["tool_cos_artifacts"] if r["pack_id"] == "pack-media-core" and r["platform"] == "windows_x64"
        )
        assert win_row["status"] == "missing"

        sync_r = client.post("/api/admin/local-workshop/tool-landscape/cos-artifacts/sync")
        assert sync_r.status_code == 200, sync_r.text
        assert sync_r.json()["ready_count"] >= 1

