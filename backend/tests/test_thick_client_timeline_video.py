"""Unit & integration tests for thick-client browser timeline video rendering (flat / markmap / lanshu)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import sys
import tarfile
import time
import wave

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
EXECUTOR_DIR = ROOT / "executor"
if str(EXECUTOR_DIR) not in sys.path:
    sys.path.insert(0, str(EXECUTOR_DIR))

import skill_runtime as sr  # noqa: E402
from backend.app.local_workshop.packs import (  # noqa: E402
    STANDARD_PACK_SPECS,
    _build_fonts_web,
    load_pack_catalog,
)
from backend.app.local_workshop.render_profiles import (  # noqa: E402
    DEMO_PROFILE_SPEC,
    infer_plan_primary_modality,
    resolve_render_spec,
    retarget_master_plan,
)
from backend.app.local_workshop.skills import ALLOWED_ATOMIC_OPS  # noqa: E402
from backend.app.local_workshop.timeline_bundler import (  # noqa: E402
    build_timeline_dispatch_payload,
    prepare_flat_bundle,
)
from backend.app.pixel_media import job_lane  # noqa: E402


def _make_silent_wav(path: Path, duration_sec: float = 2.0, sr_hz: int = 48000) -> Path:
    n_frames = int(duration_sec * sr_hz)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr_hz)
        wf.writeframes(b"\x00\x00" * n_frames)
    return path


def test_pack_fonts_web_spec_and_build(tmp_path: Path):
    assert "pack-fonts-web" in STANDARD_PACK_SPECS
    assert "render.timeline_video" in ALLOWED_ATOMIC_OPS
    assert "render.timeline_video" in sr.ALLOWED_ATOMIC_OPS

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True)
    # Create a tiny synthetic @fontsource-variable/noto-sans-sc structure to test deterministic web font packing
    nm = data_dir / "video-runtime" / "lanshu" / "node_modules"
    sans_dir = nm / "@fontsource-variable" / "noto-sans-sc"
    (sans_dir / "files").mkdir(parents=True)
    (sans_dir / "files" / "noto-sans-sc-0.woff2").write_bytes(b"wOF2FAKEFONTBYTES" * 16)
    (sans_dir / "index.css").write_text(
        '@font-face { font-family: "Noto Sans SC Variable"; src: url("./files/noto-sans-sc-0.woff2") format("woff2"); }\n',
        encoding="utf-8",
    )

    catalog = load_pack_catalog(data_dir)
    status, info = _build_fonts_web(data_dir, catalog, force=True)
    assert status == "built"
    assert isinstance(info, dict)
    assert info["pack_id"] == "pack-fonts-web"
    assert "sans" in info["font_keys"]

    art = catalog["packs"]["pack-fonts-web"]["artifacts"]["noarch"]
    archive = data_dir / "plugin-packs" / art["relative_path"]
    assert archive.is_file()
    with tarfile.open(archive, "r:gz") as tf:
        names = set(tf.getnames())
        assert "manifest.json" in names
        assert "fonts/catalog.json" in names
        assert "fonts/sans/index.css" in names
        assert "fonts/sans/files/noto-sans-sc-0.woff2" in names
        css = tf.extractfile("fonts/sans/index.css").read().decode("utf-8")
        assert "/__fonts__/sans/files/noto-sans-sc-0.woff2" in css
        assert '"Noto Sans SC"' in css


def test_host_capabilities_advertise_timeline_video_v2(tmp_path: Path):
    state_dir = tmp_path / "agent-state"
    pm = sr.PluginManager(state_dir)
    caps = sr.detect_host_capabilities(state_dir, pm)
    assert caps["skill_runner_protocol"] == "v2"
    assert "render.timeline_video" in caps["supported_ops"]
    assert caps["timeline_video_engines"] == ["flat", "markmap", "lanshu"]


def test_prepare_flat_bundle_and_dispatch_payload(tmp_path: Path):
    work = tmp_path / "pm-job-flat"
    work.mkdir(parents=True)
    _make_silent_wav(work / "narration.wav", duration_sec=3.0)
    (work / "captions.json").write_text(
        json.dumps([
            [0.0, 1.5, "60岁父母买医疗险先查续保条款"],
            [1.5, 3.0, "预算4000元一年对比三栏账单"],
        ], ensure_ascii=False),
        encoding="utf-8",
    )
    spec = {
        "title": "60岁父母怎么买医疗险",
        "body": "60岁父母买医疗险先查续保条款，预算4000元一年对比三栏账单。",
        "scheme": "flat",
        "variant": "vector",
        "prompt": "不要配乐",
    }

    bundle_info = prepare_flat_bundle(work, spec)
    assert bundle_info["engine"] == "flat"
    assert bundle_info["entry_html"] == "index.html"
    archive = Path(bundle_info["bundle_archive"])
    audio = Path(bundle_info["audio_file"])
    assert archive.is_file()
    assert audio.is_file()
    # Compact bundle without BGM or fonts (< 500 KB)
    assert archive.stat().st_size < 500 * 1024

    with tarfile.open(archive, "r:gz") as tf:
        names = set(tf.getnames())
        assert "index.html" in names
        assert "plan.json" in names
        assert "fonts.css" in names
        assert "engine/flat_player.js" in names
        assert "stagekit/lib.js" in names
        assert not any("relax_science.m4a" in n for n in names)
        fonts_css = tf.extractfile("fonts.css").read().decode("utf-8")
        assert "/__fonts__/sans/index.css" in fonts_css

    data_dir = tmp_path / "server-data"
    data_dir.mkdir()
    dispatch = build_timeline_dispatch_payload(
        data_dir=data_dir,
        job_id="pm-job-flat",
        bundle_info=bundle_info,
        node_info={
            "platform_key": "macos_arm64",
            "installed_packs": {"pack-media-core": {"version": "1.0.0"}, "pack-web-render": {"version": "1.1.0"}},
            "system_browsers": [{"kind": "chrome", "eligible": True, "major": 135}],
        },
        generate_covers=True,
        upload_to_server=True,
    )
    assert dispatch["plan"]["protocol_version"] == "v2"
    assert dispatch["plan"]["steps"][0]["op"] == "render.timeline_video"
    assert len(dispatch["media_refs"]) == 2
    assert dispatch["cloud_upload"]["enabled"] is True
    assert set(dispatch["cloud_upload"]["targets"].keys()) == {"video", "portrait", "landscape"}


def test_pixel_media_client_lane_routing():
    assert job_lane({"scheme": "framevideo"}) == "cloud"
    assert job_lane({"scheme": "flat"}) == "local"
    assert job_lane({"scheme": "flat", "prefer_client_lane": True}) == "cloud"
    assert job_lane({"scheme": "markmap", "prefer_client_lane": True}) == "cloud"
    assert job_lane({"scheme": "lanshu", "prefer_client_lane": True}) == "cloud"
    assert job_lane({"scheme": "pixel", "prefer_client_lane": True}) == "local"


def test_cdp_render_timeline_video_smoke_if_browser_available(tmp_path: Path):
    """Real Chrome CDP smoke render (12 frames) when host Chrome/Edge + ffmpeg are installed."""
    state_dir = tmp_path / "agent-state"
    pm = sr.PluginManager(state_dir)
    assets = sr.LocalAssetRegistry(state_dir)
    runner = sr.SkillRunner(state_dir, pm, assets)
    if runner._select_render_browser(min_major=120) is None:
        pytest.skip("当前环境未检测到可用 Chrome/Edge (>=120)")
    try:
        runner._resolve_ffmpeg_for_timeline()
    except RuntimeError:
        pytest.skip("当前环境未检测到 FFmpeg")

    work = tmp_path / "flat-smoke"
    work.mkdir(parents=True)
    _make_silent_wav(work / "narration.wav", duration_sec=2.0)
    (work / "captions.json").write_text(json.dumps([[0.0, 2.0, "测试平涂矢量端侧渲染"]]), encoding="utf-8")
    bundle_info = prepare_flat_bundle(
        work,
        {"title": "端侧渲染冒烟测试", "body": "测试平涂矢量端侧渲染。", "prompt": "不要配乐"},
    )

    plan = {
        "protocol_version": "v2",
        "job_id": "smoke-flat-real",
        "pack_requirements": {},
        "steps": [
            {
                "step_id": "render_video",
                "op": "render.timeline_video",
                "params": {
                    "engine": "flat",
                    "bundle_archive": str(bundle_info["bundle_archive"]),
                    "audio_file": str(bundle_info["audio_file"]),
                    "entry_html": "index.html",
                    "width": 1920,
                    "height": 1080,
                    "fps": 30,
                    "max_frames": 12,
                    "covers": {"enabled": True, "title": "端侧平涂测试封面", "ratios": ["portrait", "landscape"]},
                },
            }
        ],
    }
    res = runner.run_plan(
        job_id="smoke-flat-real",
        plan=plan,
        ensure_packs=[],
        download_pack_fn=lambda *a, **k: None,
        progress_cb=lambda *a: None,
    )
    roles = {o.get("role"): o for o in res["outputs"]}
    assert "video" in roles and Path(roles["video"]["local_path"]).stat().st_size > 4096
    assert "portrait" in roles and roles["portrait"]["width"] == 900
    assert "landscape" in roles and roles["landscape"]["width"] == 1200
    assert res["metrics"]["frame_count"] == 12
    assert res["metrics"]["engine"] == "flat"


def test_demo_tier_dispatch_and_zero_ai_retarget(tmp_path: Path):
    """Verify unified thick-client Demo spec (640x360@12fps) and zero-AI retarget to 1080p@30fps Final."""
    work = tmp_path / "flat-demo-spec"
    work.mkdir(parents=True)
    _make_silent_wav(work / "narration.wav", duration_sec=4.0)
    (work / "captions.json").write_text(json.dumps([[0.0, 4.0, "厚客户端统一低分辨率小样规格测试"]]), encoding="utf-8")
    bundle_info = prepare_flat_bundle(
        work,
        {"title": "小样规格测试", "body": "厚客户端统一低分辨率小样规格测试。", "prompt": "不要配乐"},
    )
    data_dir = tmp_path / "server-data"
    data_dir.mkdir()
    dispatch = build_timeline_dispatch_payload(
        data_dir=data_dir,
        job_id="pm-demo-spec",
        bundle_info=bundle_info,
        node_info={
            "platform_key": "macos_arm64",
            "installed_packs": {"pack-media-core": {"version": "1.0.0"}, "pack-web-render": {"version": "1.1.0"}},
            "system_browsers": [{"kind": "chrome", "eligible": True, "major": 135}],
        },
        render_tier="demo",
        generate_covers=False,
        upload_to_server=False,
    )
    plan = dispatch["plan"]
    assert infer_plan_primary_modality(plan) == "video"
    step_params = plan["steps"][0]["params"]
    assert step_params["render_tier"] == "demo"
    assert step_params["canvas_width"] == 1920 and step_params["canvas_height"] == 1080
    assert (step_params["width"], step_params["height"]) == DEMO_PROFILE_SPEC["video"]["default_sizes"]["16:9"]
    assert step_params["fps"] == DEMO_PROFILE_SPEC["video"]["fps"]
    assert "max_duration_sec" not in step_params
    assert step_params["encode"]["crf"] == DEMO_PROFILE_SPEC["video"]["crf"]
    assert step_params["encode"]["preset"] == DEMO_PROFILE_SPEC["video"]["ffmpeg_preset"]
    assert step_params["encode"]["target_bitrate_kbps"] == DEMO_PROFILE_SPEC["video"]["target_bitrate_kbps"]
    assert step_params["encode"]["audio_bitrate_kbps"] == DEMO_PROFILE_SPEC["video"]["audio_bitrate_kbps"]
    assert step_params["encode"]["audio_channels"] == 1
    assert "max_file_mb" not in step_params["encode"]

    # Zero-AI retarget Demo -> 1080p Final
    final_spec = resolve_render_spec(
        render_tier="final",
        modality="video",
        aspect_ratio="16:9",
        platform_preset="channels_landscape_1080p",
    )
    final_plan = retarget_master_plan(plan, final_spec, new_job_id="pm-final-retargeted")
    f_params = final_plan["steps"][0]["params"]
    assert f_params["render_tier"] == "final"
    assert (f_params["width"], f_params["height"]) == (1920, 1080)
    assert f_params["fps"] == 30
    assert "max_duration_sec" not in f_params
    assert "max_file_mb" not in f_params["encode"]
    assert f_params["encode"]["audio_bitrate_kbps"] == 192
    assert f_params["encode"]["audio_channels"] == 2


def test_cdp_render_timeline_video_demo_tier_smoke_if_browser_available(tmp_path: Path):
    """Real Chrome CDP low-res Demo smoke render verifying 640x360@12fps demo-preview.mp4 output."""
    state_dir = tmp_path / "agent-state"
    pm = sr.PluginManager(state_dir)
    assets = sr.LocalAssetRegistry(state_dir)
    runner = sr.SkillRunner(state_dir, pm, assets)
    if runner._select_render_browser(min_major=120) is None:
        pytest.skip("当前环境未检测到可用 Chrome/Edge (>=120)")
    try:
        runner._resolve_ffmpeg_for_timeline()
    except RuntimeError:
        pytest.skip("当前环境未检测到 FFmpeg")

    work = tmp_path / "flat-demo-smoke"
    work.mkdir(parents=True)
    _make_silent_wav(work / "narration.wav", duration_sec=2.0)
    (work / "captions.json").write_text(json.dumps([[0.0, 2.0, "测试低分辨率Demo小样"]]), encoding="utf-8")
    bundle_info = prepare_flat_bundle(
        work,
        {"title": "端侧低分辨率小样", "body": "测试低分辨率Demo小样。", "prompt": "不要配乐"},
    )
    plan = {
        "protocol_version": "v2",
        "job_id": "smoke-flat-demo",
        "pack_requirements": {},
        "steps": [
            {
                "step_id": "render_video",
                "op": "render.timeline_video",
                "params": {
                    "engine": "flat",
                    "render_tier": "demo",
                    "bundle_archive": str(bundle_info["bundle_archive"]),
                    "audio_file": str(bundle_info["audio_file"]),
                    "entry_html": "index.html",
                    "canvas_width": 1920,
                    "canvas_height": 1080,
                    "width": 640,
                    "height": 360,
                    "fps": 12,
                    "max_duration_sec": 1.0,
                    "covers": {"enabled": False},
                },
            }
        ],
    }
    res = runner.run_plan(
        job_id="smoke-flat-demo",
        plan=plan,
        ensure_packs=[],
        download_pack_fn=lambda *a, **k: None,
        progress_cb=lambda *a: None,
    )
    roles = {o.get("role"): o for o in res["outputs"]}
    out_path = Path(roles["video"]["local_path"])
    assert out_path.name == "demo-preview.mp4"
    assert out_path.stat().st_size > 2048
    assert roles["video"]["width"] == 640
    assert roles["video"]["height"] == 360
    assert res["metrics"]["frame_count"] == 12
    assert res["metrics"]["fps"] == 12


@pytest.fixture
def workshop_providers(monkeypatch):
    """Controlled provider responses, real storyboard validation, packaging and browser render."""
    from backend.app import pixel_media, minimax_voice, video_director
    from backend.app.integrations import minimax_tts
    import math
    import struct

    def synth(work, spec, *_args):
        with wave.open(str(work / "narration.wav"), "wb") as wf:
            wf.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            wf.writeframes(b"".join(struct.pack("<h", int(1000 * math.sin(i / 8))) for i in range(64000)))
        (work / "captions.json").write_text(json.dumps([[0, 4, spec["body"]]]))

    def direct(*_, user_payload, **kwargs):
        body = json.loads(user_payload)["body"]
        if "第三" not in body:
            return None
        return json.dumps({"acts": [{"from": 0, "to": 4, "stage": "object_scene", "props": {
            "title": "核对三项保障",
            "items": [
                {"label": "核对清单", "anchor": "第一", "motion": "rise",
                 "layers": [["ink", "M18 8H82V92H18Z"], ["sky", "M28 26H72V34H28Z"]]},
                {"label": "核对范围", "anchor": "第二", "motion": "slide",
                 "layers": [["teal", "M10 33H45L56 20H90V78H10Z"], ["gold", "M18 45H81V66H18Z"]]},
                {"label": "核对条件", "anchor": "第三", "motion": "pulse",
                 "layers": [["gold", "M8 14H88V76H58L42 91V76H8Z"], ["ink", "M22 38H72V46H22Z"]]},
            ],
        }}]})

    for mod in (pixel_media, video_director):
        monkeypatch.setattr(mod, "llm_director_ready", lambda app: True)
    monkeypatch.setattr(minimax_voice, "resolve_job_minimax_config", lambda *_: {})
    monkeypatch.setattr(minimax_tts, "minimax_ready", lambda *_: True)
    monkeypatch.setattr(pixel_media, "generate_minimax_narration", synth)
    monkeypatch.setattr(video_director, "_call_director_llm", direct)


def test_normal_workshop_page_flow_flat_demo_and_zero_ai_final(tmp_path: Path, workshop_providers):
    """End-to-end normal Local Workshop page flow: POST /api/admin/local-workshop/jobs (demo) -> VcatAgentRunner -> render-final (0-AI)."""
    from executor import vcat_agent
    from backend.app.db import ExecutorNode, User, now
    from backend.app.main import create_app
    from backend.app.security import password_hash

    state_probe = tmp_path / "probe-state"
    pm_probe = sr.PluginManager(state_probe)
    runner_probe = sr.SkillRunner(state_probe, pm_probe, sr.LocalAssetRegistry(state_probe))
    if runner_probe._select_render_browser(min_major=120) is None:
        pytest.skip("当前环境未检测到可用 Chrome/Edge (>=120)")
    try:
        runner_probe._resolve_ffmpeg_for_timeline()
    except RuntimeError:
        pytest.skip("当前环境未检测到 FFmpeg")

    app = create_app(tmp_path / "data")
    ts = now()
    node_id = "node-tl-page-1"
    secret = "vcat_tl_page_secret_998877"
    with app.state.Session.begin() as db:
        admin = db.query(User).filter(User.role == "admin").first()
        assert admin is not None
        admin_id = admin.id
        db.add(ExecutorNode(
            id=node_id, name="测试厚客户端", node_scope="client_local",
            owner_user_id=admin_id, transport_mode="agent_relay",
            secret_hash=hashlib.sha256(secret.encode()).hexdigest(),
            status="online", vcat_version="3.8.0", last_heartbeat_at=ts, capabilities_json={},
        ))

    with TestClient(app) as client:
        assert client.post("/api/auth/login", json={"username": "admin", "password": "admin"}).status_code == 200
        # 1. Bootstrap server plugin packs (normal admin setup)
        boot = client.post("/api/admin/local-workshop/packs/bootstrap", json={"force": False, "include_cross_platform": False})
        assert boot.status_code == 200

        # 2. Boot real VcatAgentRunner paired to server
        agent = vcat_agent.VcatAgentRunner(
            server_url="http://testserver",
            mcp_url="http://127.0.0.1:19999/mcp",
            mcp_token="",
            state_dir=tmp_path / "agent_state",
            node_secret=secret,
            node_id=node_id,
            node_name="测试厚客户端",
            local_port=18922,
            server_http_client=client,
        )
        agent.heartbeat_once()

        # 3. Normal page flow: submit workshop-timeline-flat in Demo tier (render_tier="demo")
        create_res = client.post(
            "/api/admin/local-workshop/jobs",
            json={
                "skill_id": "workshop-timeline-flat",
                "node_id": node_id,
                "title": "页面流程平涂矢量小样测试",
                "source_text": "家庭买医疗险要看三大核心条款，第一看保证续保年限，第二看外购药清单，第三看住院前后门急诊。",
                "options": {"prompt": "不要配乐", "max_duration_sec": 1.5},
                "render_tier": "demo",
                "auto_install_packs": True,
            },
        )
        assert create_res.status_code == 200, create_res.text
        demo_job = create_res.json()
        assert demo_job["render_tier"] == "demo"
        assert demo_job["master_plan"]["steps"][0]["op"] == "render.timeline_video"
        assert demo_job["master_plan"]["steps"][0]["params"]["width"] == 640
        assert demo_job["master_plan"]["steps"][0]["params"]["height"] == 360
        assert demo_job["master_plan"]["steps"][0]["params"]["fps"] == 12
        assert len(demo_job["master_media_refs"]) == 2

        # 4. Real thick client polls & executes the Demo job end-to-end
        assert agent.poll_once() is True

        # 5. Page polls job status and gets demo-preview.mp4 output
        done_res = client.get(f"/api/admin/local-workshop/jobs/{demo_job['job_id']}")
        assert done_res.status_code == 200
        done_job = done_res.json()
        assert done_job["status"] == "succeeded", done_job.get("error_message")
        assert done_job["render_tier"] == "demo"
        vid_out = next((o for o in done_job["outputs"] if o.get("modality") == "video"), None)
        assert vid_out is not None
        assert vid_out["width"] == 640 and vid_out["height"] == 360
        assert Path(vid_out["local_path"]).name == "demo-preview.mp4"
        assert Path(vid_out["local_path"]).stat().st_size > 2048

        # 6. Normal page flow: 0-AI upgrade Demo -> 1080p Final via /render-final
        final_res = client.post(
            f"/api/admin/local-workshop/jobs/{demo_job['job_id']}/render-final",
            json={"platform_preset": "channels_landscape_1080p", "node_id": node_id},
        )
        assert final_res.status_code == 200, final_res.text
        final_job = final_res.json()
        assert final_job["zero_ai_retarget"] is True
        assert final_job["render_tier"] == "final"
        assert final_job["parent_demo_job_id"] == demo_job["job_id"]
        f_params = final_job["master_plan"]["steps"][0]["params"]
        assert (f_params["width"], f_params["height"], f_params["fps"]) == (1920, 1080, 30)
        assert "max_duration_sec" not in f_params
        assert len(final_job["master_media_refs"]) == 2
        bundle_path = app.state.data_dir / "pixel-media" / demo_job["job_id"] / demo_job["master_media_refs"][0]["filename"]
        bundle_path.write_bytes(b"changed")
        invalid = client.post(
            f"/api/admin/local-workshop/jobs/{demo_job['job_id']}/render-final",
            json={"platform_preset": "channels_landscape_1080p", "node_id": node_id},
        )
        assert invalid.status_code == 409


def test_skill_studio_refactor_and_unified_media_tree_flow(tmp_path: Path, workshop_providers):
    """End-to-end real user flow: Skill Studio import/refactor/publish -> Assets Unified Media Studio (Demo -> 0-AI Final)."""
    from executor import vcat_agent
    from backend.app.db import ExecutorNode, Record, User, now
    from backend.app.local_workshop.studio import STUDIO_SKILL_KIND
    from backend.app.main import create_app
    from backend.app.security import password_hash

    state_probe = tmp_path / "probe-state"
    pm_probe = sr.PluginManager(state_probe)
    runner_probe = sr.SkillRunner(state_probe, pm_probe, sr.LocalAssetRegistry(state_probe))
    if runner_probe._select_render_browser(min_major=120) is None:
        pytest.skip("当前环境未检测到可用 Chrome/Edge (>=120)")
    try:
        runner_probe._resolve_ffmpeg_for_timeline()
    except RuntimeError:
        pytest.skip("当前环境未检测到 FFmpeg")

    app = create_app(tmp_path / "data")
    ts = now()
    node_id = "node-ums-1"
    draft_id = "draft-ums-flat-1"
    secret = "vcat_ums_test_secret_112233"
    with app.state.Session.begin() as db:
        admin = db.query(User).filter(User.role == "admin").first()
        assert admin is not None
        admin_id = admin.id
        db.add(ExecutorNode(
            id=node_id, name="内容模块厚客户端", node_scope="client_local",
            owner_user_id=admin_id, transport_mode="agent_relay",
            secret_hash=hashlib.sha256(secret.encode()).hexdigest(),
            status="online", vcat_version="3.8.0", last_heartbeat_at=ts, capabilities_json={},
        ))
        db.add(Record(
            id=draft_id, kind="drafts", owner_id=admin_id,
            payload={
                "title": "统一工作台平涂矢量验证",
                "cover": "统一工作台平涂矢量验证",
                "version": 1,
                "skill": "short-video-writer",
                "status": "approved",
                "content": "买保险前先算三笔账，第一看家庭应急储备，第二看医疗保额，第三看续保条件。",
            },
            created_at=ts, updated_at=ts,
        ))

    with TestClient(app) as client:
        assert client.post("/api/auth/login", json={"username": "admin", "password": "admin"}).status_code == 200
        assert client.post("/api/admin/local-workshop/packs/bootstrap", json={"force": False, "include_cross_platform": False}).status_code == 200

        # 1. Skill Studio: import read-only copies for flat, markmap, lanshu -> refactor -> publish flat copy
        imp = client.post(
            "/api/admin/local-workshop/studio/import/legacy",
            json={"legacy_ids": ["flat-vector-video", "markmap-mindmap-video", "lanshu-explainer-video"]},
        )
        assert imp.status_code == 200, imp.text
        ref = client.post(
            "/api/admin/local-workshop/studio/skills/copy-flat-vector-video/refactor",
            json={},
        )
        assert ref.status_code == 200, ref.text
        with app.state.Session.begin() as db:
            row = db.get(Record, "copy-flat-vector-video")
            assert row is not None and row.kind == STUDIO_SKILL_KIND
            row.payload = {**row.payload, "status": "lab_published"}

        # 2. Boot paired thick client
        agent = vcat_agent.VcatAgentRunner(
            server_url="http://testserver",
            mcp_url="http://127.0.0.1:19999/mcp",
            mcp_token="",
            state_dir=tmp_path / "agent_state",
            node_secret=secret,
            node_id=node_id,
            node_name="内容模块厚客户端",
            local_port=18944,
            server_http_client=client,
        )
        agent.heartbeat_once()

        # 3. Assets -> Unified Media Studio tree shows published copy-flat-vector-video and deduplicates pilot
        tree0 = client.get(f"/api/media-studio/drafts/{draft_id}/tree?modality=video&version=1")
        assert tree0.status_code == 200, tree0.text
        tpl_ids = {t["id"] for t in tree0.json()["templates"]}
        assert "copy-flat-vector-video" in tpl_ids
        assert "workshop-timeline-flat" not in tpl_ids

        # 4. Create root node via normal Assets Unified Media Studio API (Demo 640x360@12fps)
        create_node = client.post(
            f"/api/media-studio/drafts/{draft_id}/nodes",
            json={
                "modality": "video",
                "draft_version": 1,
                "skill_id": "copy-flat-vector-video",
                "style_overlay": {"prompt": "不要配乐", "max_duration_sec": 1.5},
            },
        )
        assert create_node.status_code == 200, create_node.text
        node_data = create_node.json()["node"]
        assert node_data["execution_mode"] == "local_agent"
        assert node_data["timeline_scheme"] == "flat"
        assert node_data["demo_status"] in ("preparing", "queued")
        assert node_data["demo_render_spec"]["width"] == 640
        assert node_data["demo_render_spec"]["height"] == 360
        assert node_data["demo_render_spec"]["fps"] == 12

        # Wait for async cloud preparation to finish dispatching to thick client
        deadline = time.monotonic() + 30.0
        cur_node = node_data
        while cur_node["demo_status"] == "preparing" and time.monotonic() < deadline:
            time.sleep(0.15)
            tree_poll = client.get(f"/api/media-studio/drafts/{draft_id}/tree?modality=video&version=1").json()
            cur_node = next(n for n in tree_poll["nodes"] if n["node_id"] == node_data["node_id"])
        assert cur_node["demo_status"] == "queued", cur_node.get("demo_error")

        # 5. Thick client executes Demo job
        assert agent.poll_once() is True
        tree1 = client.get(f"/api/media-studio/drafts/{draft_id}/tree?modality=video&version=1").json()
        done_node = next(n for n in tree1["nodes"] if n["node_id"] == node_data["node_id"])
        assert done_node["demo_status"] == "succeeded"
        vid_out = next(o for o in done_node["demo_outputs"] if o.get("modality") == "video")
        assert vid_out["width"] == 640 and vid_out["height"] == 360
        assert Path(vid_out["local_path"]).name == "demo-preview.mp4"

        # 6. Export 1080p Final with 0-AI via Unified Media Studio API
        exp = client.post(
            f"/api/media-studio/nodes/{node_data['node_id']}/export-finals",
            json={"preset_ids": ["channels_landscape_1080p"]},
        )
        assert exp.status_code == 200, exp.text
        exp_item = exp.json()["exports"][0]
        assert exp_item["ai_invoked"] is False
        assert exp_item["tts_reused"] is True
        assert exp_item["render_spec"]["width"] == 1920
        assert exp_item["render_spec"]["height"] == 1080
        assert exp_item["render_spec"]["fps"] == 30
        for archive in (app.state.data_dir / "pixel-media").glob("*/timeline-bundle.tar.gz"):
            archive.unlink()
        invalid = client.post(
            f"/api/media-studio/nodes/{node_data['node_id']}/export-finals",
            json={"preset_ids": ["channels_landscape_1080p"], "force": True},
        )
        assert invalid.status_code == 409 and "小样" in invalid.text


def test_video_multi_timestamp_comments_parsing_and_refine():
    """Verify multi-timestamp video comments ('XXXX秒附近修改意见:') route to semantic refinement & preserve all notes."""
    from backend.app.local_workshop.media_tree import (
        is_visual_only_feedback,
        parse_timestamp_comments,
    )

    comment = (
        "12.5秒附近修改意见: 这里画面切太快，希望多停留突出对比数字\n"
        "68秒附近修改意见: 字体颜色可以更亮一点，并强调续保条件"
    )
    assert is_visual_only_feedback(comment) is False
    parsed = parse_timestamp_comments(comment)
    assert parsed == [
        {"sec": 12.5, "note": "这里画面切太快，希望多停留突出对比数字"},
        {"sec": 68.0, "note": "字体颜色可以更亮一点，并强调续保条件"},
    ]


def test_async_timeline_node_preparing_non_blocking_and_export_guard(tmp_path: Path, monkeypatch):
    """Verify timeline video node creation returns immediately in preparing state, blocks premature export, then dispatches."""
    import threading
    from backend.app.db import ExecutorNode, Record, User, now
    from backend.app.local_workshop import media_tree as mt
    from backend.app.main import create_app

    app = create_app(tmp_path / "data")
    ts = now()
    node_id = "node-async-1"
    draft_id = "draft-async-1"
    secret = "vcat_async_test_secret_998877"
    with app.state.Session.begin() as db:
        admin = db.query(User).filter(User.role == "admin").first()
        assert admin is not None
        admin_id = admin.id
        db.add(ExecutorNode(
            id=node_id,
            name="异步测试厚客户端",
            node_scope="client_local",
            owner_user_id=admin_id,
            transport_mode="agent_relay",
            secret_hash=hashlib.sha256(secret.encode()).hexdigest(),
            status="online",
            vcat_version="3.8.0",
            last_heartbeat_at=ts,
            capabilities_json={
                "supports_local_workshop": True,
                "local_port": 18899,
                "platform_key": "macos_arm64",
                "installed_packs": {"pack-media-core": {"version": "1.0.0"}, "pack-web-render": {"version": "1.0.0"}},
            },
        ))
        db.add(Record(
            id=draft_id,
            kind="drafts",
            owner_id=admin_id,
            payload={
                "title": "异步准备回归测试",
                "cover": "异步准备回归测试",
                "version": 1,
                "skill": "short-video-writer",
                "status": "approved",
                "content": "这是一段用于测试异步准备与进度回写的口播稿件内容。",
            },
            created_at=ts,
            updated_at=ts,
        ))

    started_ev = threading.Event()
    release_ev = threading.Event()

    def _fake_prepare(
        app_arg,
        db_arg,
        user_arg,
        *,
        job_id,
        scheme,
        title,
        body,
        style_overlay,
        render_spec,
        node_info,
        existing_timeline_bundle=None,
        rebuild_storyboard=False,
        progress_cb=None,
    ):
        if callable(progress_cb):
            progress_cb("narrating", 35, "测试阶段：配音合成中")
        started_ev.set()
        release_ev.wait(timeout=5.0)
        plan = {
            "protocol_version": "v2",
            "job_id": job_id,
            "skill_id": f"workshop-timeline-video-{scheme}",
            "pack_requirements": {},
            "optional_packs": [],
            "steps": [{"step_id": "render_video", "op": "render.timeline_video", "params": {"engine": scheme}}],
        }
        return plan, [], {"engine": scheme, "entry_html": "index.html", "bundle_job_id": job_id}

    monkeypatch.setattr(mt, "_prepare_media_tree_timeline_plan", _fake_prepare)

    with TestClient(app) as client:
        assert client.post("/api/auth/login", json={"username": "admin", "password": "admin"}).status_code == 200
        t0 = time.monotonic()
        res = client.post(
            f"/api/media-studio/drafts/{draft_id}/nodes",
            json={"modality": "video", "draft_version": 1, "skill_id": "workshop-timeline-markmap"},
        )
        elapsed = time.monotonic() - t0
        assert res.status_code == 200, res.text
        assert elapsed < 2.0
        node_data = res.json()["node"]
        assert node_data["demo_status"] == "preparing"
        assert node_data["timeline_scheme"] == "markmap"

        assert started_ev.wait(timeout=3.0)
        # Export must be rejected with 409 while still preparing
        exp_premature = client.post(
            f"/api/media-studio/nodes/{node_data['node_id']}/export-finals",
            json={"preset_ids": ["channels_landscape_1080p"]},
        )
        assert exp_premature.status_code == 409

        # Release background preparation -> node transitions to queued with demo_job_id
        release_ev.set()
        deadline = time.monotonic() + 5.0
        cur = node_data
        while cur["demo_status"] == "preparing" and time.monotonic() < deadline:
            time.sleep(0.05)
            tree = client.get(f"/api/media-studio/drafts/{draft_id}/tree?modality=video&version=1").json()
            cur = next(n for n in tree["nodes"] if n["node_id"] == node_data["node_id"])
        assert cur["demo_status"] == "queued"
        assert cur["demo_job_id"]
        assert cur["execution_mode"] == "local_agent"


def test_heartbeat_liveness_and_local_queue_time_fields(tmp_path: Path):
    """Verify 180s heartbeat tolerance, active-lease liveness, fast_keepalive heartbeat, and queue started_at/eta/finish fields."""
    from datetime import datetime, timedelta, timezone
    from executor import vcat_agent
    from backend.app.db import AgentCommand, ExecutorNode, Record, User, now
    from backend.app.local_workshop.service import list_workshop_nodes
    from backend.app.main import create_app

    app = create_app(tmp_path / "data")
    node_id = "node-hb-queue-1"
    secret = "vcat_hb_queue_secret_445566"
    stale_150s = (datetime.now(timezone.utc) - timedelta(seconds=150)).isoformat()
    stale_240s = (datetime.now(timezone.utc) - timedelta(seconds=240)).isoformat()
    future_lease = (datetime.now(timezone.utc) + timedelta(minutes=8)).isoformat()
    started_iso = (datetime.now(timezone.utc) - timedelta(seconds=42)).isoformat()
    action_id = "workshop-ws-queue-time-1"

    with app.state.Session.begin() as db:
        admin = db.query(User).filter(User.role == "admin").first()
        assert admin is not None
        admin_id = admin.id
        db.add(ExecutorNode(
            id=node_id,
            name="心跳保活验证节点",
            node_scope="client_local",
            owner_user_id=admin_id,
            transport_mode="agent_relay",
            secret_hash=hashlib.sha256(secret.encode()).hexdigest(),
            status="online",
            vcat_version="3.8.0",
            last_heartbeat_at=stale_150s,
            capabilities_json={"supports_local_workshop": True, "local_port": 18899},
        ))
        # 150s heartbeat age is within the 180s window -> still workshop_ready
        nodes_150 = list_workshop_nodes(db, user=admin)
        assert nodes_150 and nodes_150[0]["workshop_ready"] is True

        # Even if heartbeat is 240s old, an active leased command keeps the node reachable
        n_row = db.get(ExecutorNode, node_id)
        assert n_row is not None
        n_row.last_heartbeat_at = stale_240s
        db.add(AgentCommand(
            id="cmd-queue-time-1",
            node_id=node_id,
            action_id=action_id,
            tool_name="skill_plan_run",
            arguments_json={},
            media_refs_json=[],
            lane="skill_exec",
            status="leased",
            lease_until=future_lease,
            created_at=started_iso,
            updated_at=started_iso,
        ))
        db.add(Record(
            id="ws-queue-time-1",
            kind="workshop_jobs",
            owner_id=admin_id,
            payload={
                "job_id": "ws-queue-time-1",
                "action_id": action_id,
                "command_id": "cmd-queue-time-1",
                "skill_id": "workshop-timeline-markmap",
                "skill_name": "思维导图视频",
                "execution_mode": "client_hybrid",
                "node_id": node_id,
                "node_name": "心跳保活验证节点",
                "status": "queued",
                "stage": "queued",
                "percent": 10,
                "title": "队列时间展示测试",
                "render_tier": "demo",
                "render_spec": {"preset_label": "快速小样"},
                "created_by": admin_id,
                "created_at": started_iso,
            },
            created_at=started_iso,
            updated_at=started_iso,
        ))
        db.flush()
        nodes_leased = list_workshop_nodes(db, user=admin)
        assert nodes_leased and nodes_leased[0]["workshop_ready"] is True
        assert nodes_leased[0]["has_active_lease"] is True

    with TestClient(app) as client:
        assert client.post("/api/auth/login", json={"username": "admin", "password": "admin"}).status_code == 200
        # Report progress via agent helper (auto-extracts eta_seconds from message)
        agent = vcat_agent.VcatAgentRunner(
            server_url="http://testserver",
            mcp_url="http://127.0.0.1:19999/mcp",
            mcp_token="",
            state_dir=tmp_path / "agent_state_hb",
            node_secret=secret,
            node_id=node_id,
            node_name="心跳保活验证节点",
            local_port=18955,
            server_http_client=client,
        )
        agent._report_progress(
            action_id,
            "rendering",
            message="本机渲染 300/1000 帧（25.0 fps · 预计剩余 95s）",
            percent=57,
            extend_lease_sec=600,
        )
        # Fast keepalive heartbeat succeeds cleanly without blocking on account snapshot
        hb_res = agent.heartbeat_once(fast_keepalive=True)
        assert hb_res["ok"] is True

        q = client.get("/api/admin/local-workshop/queue").json()
        assert q.get("server_now")
        assert len(q["running"]) == 1
        item = q["running"][0]
        assert item["job_id"] == "ws-queue-time-1"
        assert item["started_at"] is not None
        assert item["elapsed_sec"] is not None and item["elapsed_sec"] >= 0
        assert item["eta_seconds"] is not None and 80 <= item["eta_seconds"] <= 96
        assert item["estimated_finish_at"] is not None


def test_pack_audio_assets_and_web_render_v12_build(tmp_path: Path):
    """Verify pack-audio-assets (noarch), pack-web-render@1.2.0, and pack-asr-local buildable spec."""
    from backend.app.local_workshop.packs import (
        _build_audio_assets,
        _build_web_render,
        build_markmap_timeline_browser_js,
    )

    assert "pack-audio-assets" in STANDARD_PACK_SPECS
    assert STANDARD_PACK_SPECS["pack-audio-assets"]["arch_scoped"] is False
    assert STANDARD_PACK_SPECS["pack-audio-assets"]["buildable"] is True
    assert STANDARD_PACK_SPECS["pack-web-render"]["default_version"] == "1.2.0"
    assert STANDARD_PACK_SPECS["pack-asr-local"]["buildable"] is True

    browser_js = build_markmap_timeline_browser_js()
    assert "window.__buildMarkmapTimeline" in browser_js
    assert "fs.readFileSync" not in browser_js

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True)
    catalog = load_pack_catalog(data_dir)

    st_aud, info_aud = _build_audio_assets(data_dir, catalog, force=True)
    assert st_aud == "built"
    assert isinstance(info_aud, dict)
    aud_art = catalog["packs"]["pack-audio-assets"]["artifacts"]["noarch"]
    aud_archive = data_dir / "plugin-packs" / aud_art["relative_path"]
    assert aud_archive.is_file()
    with tarfile.open(aud_archive, "r:gz") as tf:
        names = set(tf.getnames())
        assert "manifest.json" in names
        assert "bgm/relax_science.m4a" in names
        assert "sfx/render_sfx.py" in names
        assert any(n.startswith("sfx/synth/") and n.endswith(".py") for n in names)

    st_wr, _ = _build_web_render(data_dir, catalog, force=True)
    assert st_wr == "built"
    wr_art = catalog["packs"]["pack-web-render"]["artifacts"]["noarch"]
    assert wr_art["version"] == "1.2.0"
    wr_archive = data_dir / "plugin-packs" / wr_art["relative_path"]
    with tarfile.open(wr_archive, "r:gz") as tf:
        names = set(tf.getnames())
        assert "markmap/build_timeline_browser.js" in names
        assert "markmap/player_core.js" in names
        manifest = json.loads(tf.extractfile("manifest.json").read().decode("utf-8"))
        assert manifest["entries"]["markmap_build_timeline_js"] == "markmap/build_timeline_browser.js"
        assert manifest["entries"]["markmap_player_core_js"] == "markmap/player_core.js"


def test_client_preprocess_capability_negotiation_and_backward_compat(tmp_path: Path):
    """Verify new clients get lightweight client_preprocess bundles while legacy clients get pre-mixed bundles."""
    from backend.app.local_workshop.timeline_bundler import (
        client_supports_preprocess,
        prepare_timeline_bundle,
    )

    state_dir = tmp_path / "agent-state"
    pm = sr.PluginManager(state_dir)
    caps = sr.detect_host_capabilities(state_dir, pm)
    assert set(caps["timeline_client_preprocess"]) >= {
        "flat_audio",
        "lanshu_asr",
        "lanshu_audio",
        "markmap_measure",
        "markmap_audio",
    }
    assert isinstance(caps["asr_local_ready"], bool)
    assert client_supports_preprocess(caps, "flat_audio") is True
    assert client_supports_preprocess({}, "flat_audio") is False

    # 1. New client -> client_preprocess=True (skips cloud SFX/mix, includes audio_spec.json + narration.m4a)
    work_new = tmp_path / "flat-new"
    work_new.mkdir(parents=True)
    _make_silent_wav(work_new / "narration.wav", duration_sec=3.0)
    (work_new / "captions.json").write_text(json.dumps([[0.0, 3.0, "能力协商测试：新客户端轻量打包"]]), encoding="utf-8")
    spec = {"title": "能力协商测试", "body": "能力协商测试：新客户端轻量打包。", "prompt": ""}
    new_bundle = prepare_timeline_bundle("flat", work_new, spec, node_info=caps)
    assert new_bundle["client_preprocess"] is True
    assert Path(new_bundle["audio_file"]).name == "narration.m4a"
    with tarfile.open(new_bundle["bundle_archive"], "r:gz") as tf:
        names = set(tf.getnames())
        assert "audio_spec.json" in names
        audio_spec = json.loads(tf.extractfile("audio_spec.json").read().decode("utf-8"))
        assert audio_spec["engine"] == "flat"
        assert audio_spec["enable_bgm"] is True

    # Dispatch payload requests pack-audio-assets for flat client_preprocess
    data_dir = tmp_path / "server-data"
    data_dir.mkdir()
    dispatch_new = build_timeline_dispatch_payload(
        data_dir=data_dir,
        job_id="job-flat-cp",
        bundle_info=new_bundle,
        node_info={
            **caps,
            "installed_packs": {"pack-media-core": {"version": "1.0.0"}, "pack-web-render": {"version": "1.2.0"}},
            "system_browsers": [{"kind": "chrome", "eligible": True, "major": 135}],
        },
        generate_covers=False,
        upload_to_server=False,
    )
    assert "pack-audio-assets" in dispatch_new["plan"]["optional_packs"]
    assert any(p["pack_id"] == "pack-audio-assets" for p in dispatch_new["ensure_packs"])

    # 2. Legacy client -> client_preprocess=False (pre-mixed mix.m4a, no audio_spec.json)
    work_old = tmp_path / "flat-old"
    work_old.mkdir(parents=True)
    _make_silent_wav(work_old / "narration.wav", duration_sec=3.0)
    (work_old / "captions.json").write_text(json.dumps([[0.0, 3.0, "旧客户端兼容测试"]]), encoding="utf-8")
    old_bundle = prepare_timeline_bundle("flat", work_old, spec, node_info={})
    assert old_bundle["client_preprocess"] is False
    assert Path(old_bundle["audio_file"]).name == "mix.m4a"
    with tarfile.open(old_bundle["bundle_archive"], "r:gz") as tf:
        assert "audio_spec.json" not in set(tf.getnames())


def test_flat_client_preprocess_real_cdp_mix_and_render(tmp_path: Path):
    """End-to-end client-side Flat SFX synthesis + 3-track BGM ducking mix + Chrome CDP render."""
    from backend.app.local_workshop.packs import _build_audio_assets

    state_dir = tmp_path / "agent-state"
    pm = sr.PluginManager(state_dir)
    assets = sr.LocalAssetRegistry(state_dir)
    runner = sr.SkillRunner(state_dir, pm, assets)
    if runner._select_render_browser(min_major=120) is None:
        pytest.skip("当前环境未检测到可用 Chrome/Edge (>=120)")
    try:
        runner._resolve_ffmpeg_for_timeline()
    except RuntimeError:
        pytest.skip("当前环境未检测到 FFmpeg")

    # Build & install pack-audio-assets into client PluginManager
    srv_data = tmp_path / "srv-data"
    srv_data.mkdir()
    catalog = load_pack_catalog(srv_data)
    st_aud, _ = _build_audio_assets(srv_data, catalog, force=True)
    assert st_aud == "built"
    art = catalog["packs"]["pack-audio-assets"]["artifacts"]["noarch"]
    archive_bytes = (srv_data / "plugin-packs" / art["relative_path"]).read_bytes()

    class _FakeResp:
        status_code = 200
        headers = {"Content-Length": str(len(archive_bytes))}

        def iter_bytes(self, chunk_size=65536):
            yield archive_bytes

    pm.install_pack(
        pack_id="pack-audio-assets",
        version=art["version"],
        download_path="/fake",
        expected_sha256=art["sha256"],
        download_fn=lambda *a: _FakeResp(),
    )

    work = tmp_path / "flat-cp-real"
    work.mkdir(parents=True)
    _make_silent_wav(work / "narration.wav", duration_sec=3.0)
    (work / "captions.json").write_text(
        json.dumps([[0.0, 1.5, "本机合成拟真音效测试"], [1.5, 3.0, "背景音乐自动闪避混音"]]),
        encoding="utf-8",
    )
    bundle_info = prepare_flat_bundle(
        work,
        {"title": "客户端混音实测", "body": "本机合成拟真音效测试，背景音乐自动闪避混音。", "prompt": ""},
        client_preprocess=True,
    )
    assert bundle_info["client_preprocess"] is True
    assert Path(bundle_info["audio_file"]).name == "narration.m4a"

    plan = {
        "protocol_version": "v2",
        "job_id": "flat-cp-cdp",
        "pack_requirements": {},
        "steps": [
            {
                "step_id": "render_video",
                "op": "render.timeline_video",
                "params": {
                    "engine": "flat",
                    "render_tier": "demo",
                    "bundle_archive": str(bundle_info["bundle_archive"]),
                    "audio_file": str(bundle_info["audio_file"]),
                    "entry_html": "index.html",
                    "width": 640,
                    "height": 360,
                    "fps": 12,
                    "max_frames": 8,
                    "covers": {"enabled": False},
                },
            }
        ],
    }
    res = runner.run_plan(
        job_id="flat-cp-cdp",
        plan=plan,
        ensure_packs=[],
        download_pack_fn=lambda *a, **k: None,
        progress_cb=lambda *a: None,
    )
    assert res["metrics"]["client_preprocessed"] is True
    assert res["metrics"]["audio_mixed_on_client"] is True
    assert res["metrics"]["frame_count"] == 8
    vid = next(o for o in res["outputs"] if o.get("role") == "video")
    assert Path(vid["local_path"]).stat().st_size > 2048


def test_lanshu_client_preprocess_whisper_alignment_and_cdp_seek_fix(tmp_path: Path):
    """Verify whisper.cpp JSON parsing, client Lanshu word alignment + sound_bed mix, and GSAP circular seek_template CDP fix."""
    # 1. Unit test whisper.cpp -ojf & -oj JSON parsing
    ojf_words = sr._parse_whisper_cpp_json({
        "transcription": [
            {
                "tokens": [
                    {"text": "[_BEG_]", "offsets": {"from": 0, "to": 0}},
                    {"text": "保险", "offsets": {"from": 100, "to": 450}},
                    {"text": "收入", "offsets": {"from": 460, "to": 820}},
                    {"text": "结构", "offsets": {"from": 850, "to": 1200}},
                ]
            }
        ]
    })
    assert ojf_words == [[0.1, 0.45, "保险"], [0.46, 0.82, "收入"], [0.85, 1.2, "结构"]]

    oj_words = sr._parse_whisper_cpp_json({
        "transcription": [
            {"timestamps": {"from": "00:00:00,200", "to": "00:00:01,000"}, "text": "核心原则"}
        ]
    })
    assert len(oj_words) == 4
    assert oj_words[0][0] == 0.2 and oj_words[-1][1] == 1.0

    # 2. Full client preprocessing + real Chrome CDP render with circular GSAP-like timeline.time() return value
    state_dir = tmp_path / "agent-state"
    pm = sr.PluginManager(state_dir)
    assets = sr.LocalAssetRegistry(state_dir)
    runner = sr.SkillRunner(state_dir, pm, assets)
    if runner._select_render_browser(min_major=120) is None:
        pytest.skip("当前环境未检测到可用 Chrome/Edge (>=120)")
    try:
        runner._resolve_ffmpeg_for_timeline()
    except RuntimeError:
        pytest.skip("当前环境未检测到 FFmpeg")

    # Install a synthetic pack-asr-local with a mock whisper_cli outputting -ojf JSON
    fake_asr_dir = state_dir / "plugins" / "pack-asr-local" / "1.0.0"
    (fake_asr_dir / "bin").mkdir(parents=True)
    (fake_asr_dir / "models").mkdir(parents=True)
    fake_model = fake_asr_dir / "models" / "ggml-tiny.bin"
    fake_model.write_bytes(b"GGMLFAKE" * 32)
    fake_cli = fake_asr_dir / "bin" / "whisper-cli"
    fake_cli.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        "args = sys.argv[1:]\n"
        "out_prefix = args[args.index('-of') + 1]\n"
        "payload = {'transcription': [{'tokens': ["
        "{'text': '[_BEG_]', 'offsets': {'from': 0, 'to': 0}},"
        "{'text': '同样', 'offsets': {'from': 120, 'to': 380}},"
        "{'text': '卖保险', 'offsets': {'from': 410, 'to': 880}},"
        "{'text': '收入', 'offsets': {'from': 920, 'to': 1320}},"
        "{'text': '差在哪', 'offsets': {'from': 1350, 'to': 1850}}"
        "]}]}\n"
        "with open(out_prefix + '.json', 'w', encoding='utf-8') as f:\n"
        "    json.dump(payload, f, ensure_ascii=False)\n",
        encoding="utf-8",
    )
    fake_cli.chmod(0o755)
    (fake_asr_dir / "manifest.json").write_text(
        json.dumps({
            "pack_id": "pack-asr-local",
            "version": "1.0.0",
            "entries": {"whisper_cli": "bin/whisper-cli", "model": "models/ggml-tiny.bin"},
        }),
        encoding="utf-8",
    )
    ledger = pm._load_ledger()
    ledger.setdefault("packs", {}).setdefault("pack-asr-local", {})["1.0.0"] = {
        "version": "1.0.0",
        "dir": str(fake_asr_dir),
        "sha256": "fake",
        "entries": {"whisper_cli": "bin/whisper-cli", "model": "models/ggml-tiny.bin"},
    }
    pm._save_ledger(ledger)

    # Create a minimal lanshu bundle whose window.__timelines.main.time(t) returns a circular object (like GSAP Timeline!)
    bundle_dir = tmp_path / "lanshu-bundle"
    (bundle_dir / "lib").mkdir(parents=True)
    story = {
        "title": "蓝书端侧高精度对齐测试",
        "duration": 2.0,
        "chapters": [{"n": 1, "key": "part-1", "title": "开篇", "start": 0.0, "end": 2.0}],
        "lines": [
            {
                "i": 1,
                "text": "同样卖保险收入差在哪",
                "start": 0.0,
                "end": 1.9,
                "words": sr._lanshu_words_at("同样卖保险收入差在哪", 0.0, 1.9),
                "visual": {"layout": "hero", "cue_at": 0.2},
            }
        ],
    }
    (bundle_dir / "lib" / "story.js").write_text(f"window.STORY = {json.dumps(story)};\n", encoding="utf-8")
    (bundle_dir / "lanshu_preprocess.json").write_text(
        json.dumps({
            "engine": "lanshu",
            "style": "editorial",
            "kit": "v1-editorial",
            "duration_sec": 2.0,
            "enable_word_alignment": True,
            "options": {"music": True},
            "persona": None,
            "beats": [],
            "story": story,
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    (bundle_dir / "index.html").write_text(
        """<!doctype html><html><body style="margin:0;background:#16202a;color:#fff;font-size:48px;display:flex;align-items:center;justify-content:center;width:1920px;height:1080px;">
        <div id="stage">INIT</div>
        <script src="lib/story.js"></script>
        <script>
        const tl = { _t: 0, duration() { return 2.0; }, time(t) { this._t = t; document.getElementById('stage').textContent = 'T=' + t.toFixed(2) + ' W0=' + (window.STORY.lines[0].words[0][1]); return this; } };
        tl.self = tl; // Circular reference that previously broke CDP Runtime.evaluate returnByValue!
        window.__timelines = { main: tl };
        </script></body></html>""",
        encoding="utf-8",
    )
    voice_wav = _make_silent_wav(tmp_path / "lanshu_voice.wav", duration_sec=2.0)

    plan = {
        "protocol_version": "v2",
        "job_id": "lanshu-cp-cdp",
        "pack_requirements": {},
        "steps": [
            {
                "step_id": "render_video",
                "op": "render.timeline_video",
                "params": {
                    "engine": "lanshu",
                    "render_tier": "demo",
                    "bundle_dir": str(bundle_dir),
                    "audio_file": str(voice_wav),
                    "entry_html": "index.html",
                    "width": 640,
                    "height": 360,
                    "fps": 12,
                    "max_frames": 8,
                    "covers": {"enabled": False},
                },
            }
        ],
    }
    res = runner.run_plan(
        job_id="lanshu-cp-cdp",
        plan=plan,
        ensure_packs=[],
        download_pack_fn=lambda *a, **k: None,
        progress_cb=lambda *a: None,
    )
    assert res["metrics"]["client_preprocessed"] is True
    assert res["metrics"]["audio_mixed_on_client"] is True
    assert res["metrics"]["word_alignment"] == "client_whisper_cpp_word_alignment"
    assert res["metrics"]["frame_count"] == 8
    # Confirm lib/story.js was updated with whisper word timestamps (first word at 0.12s instead of 0.0s!)
    updated_story_js = (bundle_dir / "lib" / "story.js").read_text(encoding="utf-8")
    assert "0.12" in updated_story_js
    vid = next(o for o in res["outputs"] if o.get("role") == "video")
    assert Path(vid["local_path"]).stat().st_size > 2048


def test_markmap_client_preprocess_cdp_measure_v8_timeline_and_render(tmp_path: Path):
    """Verify client-side Markmap Chrome CDP measure + Python storyboard + Chrome V8 build_timeline + player assembly + render."""
    from backend.app.local_workshop.packs import build_markmap_timeline_browser_js

    state_dir = tmp_path / "agent-state"
    pm = sr.PluginManager(state_dir)
    assets = sr.LocalAssetRegistry(state_dir)
    runner = sr.SkillRunner(state_dir, pm, assets)
    if runner._select_render_browser(min_major=120) is None:
        pytest.skip("当前环境未检测到可用 Chrome/Edge (>=120)")
    try:
        runner._resolve_ffmpeg_for_timeline()
    except RuntimeError:
        pytest.skip("当前环境未检测到 FFmpeg")

    # Build a synthetic mindmap.html with a real <markmap-view> shadowRoot SVG matching @markmap/cli cards DOM
    bundle_dir = tmp_path / "mm-client-bundle"
    bundle_dir.mkdir(parents=True)
    outline_md = "---\ntitle: 测试导图\n---\n# 家庭医疗险三步选法\n## 第一看续保\n- 保证续保20年\n## 第二看外购药\n- 写进主险条款\n"
    (bundle_dir / "outline.md").write_text(outline_md, encoding="utf-8")
    (bundle_dir / "fonts.css").write_text("", encoding="utf-8")
    (bundle_dir / "build_timeline_browser.js").write_text(build_markmap_timeline_browser_js(), encoding="utf-8")
    (bundle_dir / "player_core.js").write_text(
        "window.__duration = (window.__TIMELINE__ && window.__TIMELINE__.meta && window.__TIMELINE__.meta.videoDuration) || 3.0;\n"
        "window.__seek = function(t) { document.body.dataset.t = String(t); };\n"
        "window.__ready = true;\n",
        encoding="utf-8",
    )
    (bundle_dir / "markmap_preprocess.json").write_text(
        json.dumps({
            "engine": "markmap",
            "timing": {
                "total": 4.0,
                "sentences": [
                    {
                        "text": "家庭医疗险先看保证续保20年，再看外购药是否写进主险条款。",
                        "start": 0.0,
                        "end": 4.0,
                        "clauses": [
                            {"text": "家庭医疗险先看保证续保20年", "start": 0.0, "end": 2.0},
                            {"text": "再看外购药是否写进主险条款", "start": 2.0, "end": 4.0},
                        ],
                    }
                ],
            },
            "ai_plan": None,
            "owner_persona": {"name": "测试顾问", "industry": "保险规划"},
            "large_captions": False,
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    (bundle_dir / "mindmap.html").write_text(
        """<!doctype html><html><head><meta charset="utf-8"></head><body style="margin:0;background:#faf8f4;">
        <markmap-view></markmap-view>
        <script>
        (function(){
          const mv = document.querySelector('markmap-view');
          const sr = mv.attachShadow({ mode: 'open' });
          const ns = 'http://www.w3.org/2000/svg';
          const svg = document.createElementNS(ns, 'svg');
          svg.setAttribute('width', '1920');
          svg.setAttribute('height', '1080');
          const topG = document.createElementNS(ns, 'g');
          topG.setAttribute('transform', 'translate(0,0) scale(1)');
          const items = [
            ['n0', '家庭医疗险三步选法', 80, 460],
            ['n1', '第一看续保', 420, 320],
            ['n2', '保证续保20年', 740, 320],
            ['n3', '第二看外购药', 420, 580],
            ['n4', '写进主险条款', 740, 580],
          ];
          items.forEach(([id, txt, x, y]) => {
            const g = document.createElementNS(ns, 'g');
            g.setAttribute('data-node-id', id);
            g.setAttribute('transform', `matrix(1 0 0 1 ${x} ${y})`);
            const r = document.createElementNS(ns, 'rect');
            r.setAttribute('x', '0'); r.setAttribute('y', '-24'); r.setAttribute('width', '240'); r.setAttribute('height', '48');
            r.setAttribute('fill', '#fff'); r.setAttribute('stroke', '#333');
            const t = document.createElementNS(ns, 'text');
            t.setAttribute('x', '16'); t.setAttribute('y', '6'); t.setAttribute('font-size', '22');
            t.textContent = txt;
            g.appendChild(r); g.appendChild(t);
            topG.appendChild(g);
          });
          svg.appendChild(topG);
          sr.appendChild(svg);
        })();
        </script></body></html>""",
        encoding="utf-8",
    )
    voice_wav = _make_silent_wav(tmp_path / "mm_voice.wav", duration_sec=4.0)

    plan = {
        "protocol_version": "v2",
        "job_id": "mm-cp-cdp",
        "pack_requirements": {},
        "steps": [
            {
                "step_id": "render_video",
                "op": "render.timeline_video",
                "params": {
                    "engine": "markmap",
                    "render_tier": "demo",
                    "bundle_dir": str(bundle_dir),
                    "audio_file": str(voice_wav),
                    "entry_html": "player.html",
                    "width": 640,
                    "height": 360,
                    "fps": 12,
                    "max_frames": 8,
                    "covers": {"enabled": False},
                },
            }
        ],
    }
    res = runner.run_plan(
        job_id="mm-cp-cdp",
        plan=plan,
        ensure_packs=[],
        download_pack_fn=lambda *a, **k: None,
        progress_cb=lambda *a: None,
    )
    assert res["metrics"]["client_preprocessed"] is True
    assert res["metrics"]["audio_mixed_on_client"] is True
    assert res["metrics"]["frame_count"] == 8
    player_html = bundle_dir / "player.html"
    assert player_html.is_file()
    html_text = player_html.read_text(encoding="utf-8")
    assert "window.__LAYOUT__" in html_text
    assert "window.__TIMELINE__" in html_text
    assert "保证续保20年" in html_text
    vid = next(o for o in res["outputs"] if o.get("role") == "video")
    assert Path(vid["local_path"]).stat().st_size > 2048
