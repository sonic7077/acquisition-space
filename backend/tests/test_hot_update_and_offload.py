"""Comprehensive tests for Package A (universal hot-updatable thick client) and Package B (full server offload)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys
import tarfile

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
EXECUTOR_DIR = REPO_ROOT / "executor"
if str(EXECUTOR_DIR) not in sys.path:
    sys.path.insert(0, str(EXECUTOR_DIR))

import skill_runtime as sr


def _build_signed_pack_tarball(
    tmp_path: Path,
    pack_id: str,
    version: str,
    files: dict[str, str],
    allowed_entrypoints: list[str] | None,
    *,
    include_file_hashes: bool = True,
) -> tuple[Path, str]:
    stage = tmp_path / f"stage_{pack_id}_{version}"
    stage.mkdir(parents=True, exist_ok=True)
    file_hashes: dict[str, str] = {}
    for rel, content in files.items():
        p = stage / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        file_hashes[rel] = hashlib.sha256(p.read_bytes()).hexdigest()

    manifest: dict = {
        "pack_id": pack_id,
        "version": version,
        "platform": "noarch",
        "entries": {},
    }
    if allowed_entrypoints is not None:
        manifest["allowed_entrypoints"] = allowed_entrypoints
    if include_file_hashes:
        manifest["file_hashes"] = file_hashes
    (stage / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    archive = tmp_path / f"{pack_id}-{version}.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        for item in sorted(stage.rglob("*")):
            if item.is_file():
                tar.add(item, arcname=str(item.relative_to(stage)))
    sha = hashlib.sha256(archive.read_bytes()).hexdigest()
    return archive, sha


def _install_local_archive(plugin_mgr: sr.PluginManager, pack_id: str, version: str, archive: Path, sha: str) -> Path:
    dest = plugin_mgr.plugins_dir / pack_id / version
    manifest = plugin_mgr._safe_extract_tar_gz(archive, dest)
    ledger = plugin_mgr._load_ledger()
    ledger.setdefault("packs", {}).setdefault(pack_id, {})[version] = {
        "dir": str(dest),
        "sha256": sha,
        "entries": manifest.get("entries") or {},
        "installed_at": "2027-01-01T00:00:00Z",
    }
    plugin_mgr._save_ledger(ledger)
    return dest


def test_plugin_run_signed_happy_path_and_output_registration(tmp_path: Path):
    state_dir = tmp_path / "agent_state"
    pm = sr.PluginManager(state_dir)
    assets = sr.LocalAssetRegistry(state_dir)
    runner = sr.SkillRunner(state_dir, pm, assets)

    archive, sha = _build_signed_pack_tarball(
        tmp_path,
        "pack-demo-rule",
        "1.0.0",
        {
            "scripts/engine.py": (
                "from pathlib import Path\n"
                "def render(ctx, args):\n"
                "    out = Path(ctx['output_dir']) / 'hello.txt'\n"
                "    out.write_text('ok:' + str(args.get('msg')), encoding='utf-8')\n"
                "    ctx['register_output'](out, modality='file', title='Demo Out', role='demo')\n"
                "    return {'echo': args.get('msg')}\n"
            )
        },
        allowed_entrypoints=["scripts/engine.py:render"],
    )
    _install_local_archive(pm, "pack-demo-rule", "1.0.0", archive, sha)

    plan = {
        "required_packs": [],
        "steps": [
            {
                "step_id": "s1",
                "op": "plugin.run_signed",
                "params": {
                    "pack_id": "pack-demo-rule",
                    "version": "1.0.0",
                    "expected_sha256": sha,
                    "entrypoint": "scripts/engine.py:render",
                    "args": {"msg": "signed-ok"},
                },
            }
        ],
    }
    res = runner.run_plan(
        job_id="job_signed_ok",
        plan=plan,
        ensure_packs=[],
        download_pack_fn=lambda *a, **k: None,
        progress_cb=lambda *_a: None,
    )
    assert len(res["outputs"]) == 1
    assert res["outputs"][0]["role"] == "demo"
    assert Path(res["outputs"][0]["local_path"]).read_text(encoding="utf-8") == "ok:signed-ok"


def test_plugin_run_signed_rejects_security_violations(tmp_path: Path):
    state_dir = tmp_path / "agent_state"
    pm = sr.PluginManager(state_dir)
    assets = sr.LocalAssetRegistry(state_dir)
    runner = sr.SkillRunner(state_dir, pm, assets)

    archive, sha = _build_signed_pack_tarball(
        tmp_path,
        "pack-sec-test",
        "1.0.0",
        {
            "scripts/good.py": (
                "from pathlib import Path\n"
                "def run(ctx, args):\n"
                "    if args.get('escape_output'):\n"
                "        bad = Path(ctx['output_dir']).parent / 'escaped.txt'\n"
                "        bad.write_text('x', encoding='utf-8')\n"
                "        ctx['register_output'](bad)\n"
                "    if args.get('bad_bin'):\n"
                "        ctx['run_pack_binary']('pack-nonexistent', 'sh', ['-c', 'echo hi'])\n"
                "    return {'ok': True}\n"
            ),
            "scripts/unlisted.py": "def evil(ctx, args): return {'evil': True}\n",
        },
        allowed_entrypoints=["scripts/good.py:run"],
    )
    pack_dir = _install_local_archive(pm, "pack-sec-test", "1.0.0", archive, sha)

    def _exec(params: dict):
        return runner.run_plan(
            job_id="job_sec",
            plan={"steps": [{"step_id": "s1", "op": "plugin.run_signed", "params": params}]},
            ensure_packs=[],
            download_pack_fn=lambda *a, **k: None,
            progress_cb=lambda *_a: None,
        )

    # 1. Missing or invalid SHA-256
    with pytest.raises(PermissionError, match="SHA-256"):
        _exec({"pack_id": "pack-sec-test", "expected_sha256": "", "entrypoint": "scripts/good.py:run"})

    # 2. Wrong SHA-256
    with pytest.raises(PermissionError, match="SHA-256"):
        _exec({"pack_id": "pack-sec-test", "expected_sha256": "0" * 64, "entrypoint": "scripts/good.py:run"})

    # 3. Unlisted entrypoint rejected
    with pytest.raises(PermissionError, match="allowed_entrypoints"):
        _exec({"pack_id": "pack-sec-test", "expected_sha256": sha, "entrypoint": "scripts/unlisted.py:evil"})

    # 4. Path traversal rejected
    with pytest.raises(PermissionError, match="越界"):
        _exec({"pack_id": "pack-sec-test", "expected_sha256": sha, "entrypoint": "../outside.py:run"})

    # 5. Output escaping output_dir rejected
    with pytest.raises(PermissionError, match="受控输出目录"):
        _exec({
            "pack_id": "pack-sec-test",
            "expected_sha256": sha,
            "entrypoint": "scripts/good.py:run",
            "args": {"escape_output": True},
        })

    # 6. Undeclared binary execution rejected
    with pytest.raises(PermissionError, match="可执行入口"):
        _exec({
            "pack_id": "pack-sec-test",
            "expected_sha256": sha,
            "entrypoint": "scripts/good.py:run",
            "args": {"bad_bin": True},
        })

    # 7. Tampered file on disk rejected via manifest file_hashes
    (pack_dir / "scripts/good.py").write_text("def run(ctx, args): return {'hacked': True}\n", encoding="utf-8")
    with pytest.raises(PermissionError, match="被篡改"):
        _exec({"pack_id": "pack-sec-test", "expected_sha256": sha, "entrypoint": "scripts/good.py:run"})


def test_runtime_policy_db_and_idle_silent_hot_upgrade(tmp_path: Path, monkeypatch):
    from fastapi.testclient import TestClient
    from backend.app.main import create_app

    app = create_app(tmp_path / "data")
    client = TestClient(app)

    # Login or seed admin user directly in DB and test API + heartbeat push
    from backend.app.db import User, now
    from backend.app.local_workshop.tool_landscape import get_runtime_policy, update_runtime_policy

    with app.state.Session() as db:
        p0 = get_runtime_policy(db)
        assert p0["auto_hot_upgrade"] is True
        assert p0["idle_upgrade_seconds"] == 60
        assert len(p0["policy_version"]) == 12

        admin = db.query(User).filter(User.role == "admin").first()
        if admin is None:
            admin = User(id="u_admin_policy", username="admin_policy", password_hash="x", role="admin", active=True)
            db.add(admin)
            db.commit()
        p1 = update_runtime_policy(
            db,
            admin,
            {
                "auto_hot_upgrade": True,
                "idle_upgrade_seconds": 30,
                "extra_browser_paths": ["/opt/custom/chrome-bin"],
            },
        )
        assert p1["idle_upgrade_seconds"] == 30
        assert p1["extra_browser_paths"] == ["/opt/custom/chrome-bin"]
        assert p1["policy_version"] != p0["policy_version"]

    # Client-side apply_runtime_policy + idle silent hot upgrade checks
    import vcat_agent as va

    applied = sr.apply_runtime_policy(p1)
    assert applied["idle_upgrade_seconds"] == 30
    assert applied["extra_browser_paths"] == ["/opt/custom/chrome-bin"]

    runner = va.VcatAgentRunner(
        state_dir=tmp_path / "vcat_state",
        server_url="http://127.0.0.1:8000",
        mcp_url="http://127.0.0.1:3199/mcp",
        mcp_token="test-token",
    )
    runner.runtime_policy = dict(p1)
    runner.last_expected_agent_version = "9.9.9"
    runner.last_expected_package_sha256 = "a" * 64
    runner.upgrade_target_path = tmp_path / "vcat_state" / "vcat_agent.py"

    # Busy node must NOT upgrade
    runner._active_skill_jobs = 1
    res_busy = runner.maybe_trigger_idle_hot_upgrade(now_mono=runner._idle_since_mono + 120, async_run=False)
    assert res_busy["triggered"] is False
    assert res_busy["reason"] == "busy_running_jobs"

    # Idle < threshold must NOT upgrade
    runner._active_skill_jobs = 0
    res_early = runner.maybe_trigger_idle_hot_upgrade(now_mono=runner._idle_since_mono + 10, async_run=False)
    assert res_early["triggered"] is False
    assert res_early["reason"] == "idle_window_not_reached"

    # Disabled by policy must NOT upgrade
    runner.runtime_policy["auto_hot_upgrade"] = False
    res_off = runner.maybe_trigger_idle_hot_upgrade(now_mono=runner._idle_since_mono + 120, async_run=False)
    assert res_off["triggered"] is False
    assert res_off["reason"] == "disabled_by_policy"

    # Enabled + idle >= threshold triggers upgrade once and never loops on same SHA
    runner.runtime_policy["auto_hot_upgrade"] = True
    called: list[dict] = []

    def _fake_upgrade(args):
        called.append(dict(args))
        return {"upgraded": True}

    monkeypatch.setattr(runner, "_handle_internal_self_upgrade", _fake_upgrade)
    res_go = runner.maybe_trigger_idle_hot_upgrade(now_mono=runner._idle_since_mono + 120, async_run=False)
    assert res_go["triggered"] is True
    assert len(called) == 1
    assert called[0]["target_version"] == "9.9.9"

    # Second call with same SHA must NOT re-trigger
    res_dup = runner.maybe_trigger_idle_hot_upgrade(now_mono=runner._idle_since_mono + 240, async_run=False)
    assert res_dup["triggered"] is False
    assert res_dup["reason"] == "already_attempted_or_running"


def test_signed_noarch_packs_build_and_execute_via_plugin_run_signed(tmp_path: Path):
    from backend.app.local_workshop import packs as ws_packs

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    catalog = ws_packs.load_pack_catalog(data_dir)
    assert catalog["packs"]["pack-web-render"]["latest_version"] == "1.3.0"
    assert catalog["packs"]["pack-pixel-jaycen"]["latest_version"] == "1.1.1"

    st_w, info_w = ws_packs._build_web_render(data_dir, catalog, force=True)
    assert st_w == "built"
    st_p, info_p = ws_packs._build_pixel_jaycen(data_dir, catalog, force=True)
    assert st_p == "built"

    # Install built pack-web-render@1.3.0 into a local PluginManager and execute its signed rules!
    state_dir = tmp_path / "agent_state"
    pm = sr.PluginManager(state_dir)
    assets = sr.LocalAssetRegistry(state_dir)
    runner = sr.SkillRunner(state_dir, pm, assets)

    web_art = catalog["packs"]["pack-web-render"]["artifacts"]["noarch"]
    web_archive = ws_packs.packs_root(data_dir) / web_art["relative_path"]
    _install_local_archive(pm, "pack-web-render", "1.3.0", web_archive, web_art["sha256"])

    res = runner.run_plan(
        job_id="job_web_rules",
        plan={
            "steps": [
                {
                    "step_id": "s_mm",
                    "op": "plugin.run_signed",
                    "params": {
                        "pack_id": "pack-web-render",
                        "version": "1.3.0",
                        "expected_sha256": web_art["sha256"],
                        "entrypoint": "rules/web_engine_rules.py:solve_markmap",
                        "args": {"markmap_style": "clean"},
                    },
                },
                {
                    "step_id": "s_ov",
                    "op": "plugin.run_signed",
                    "params": {
                        "pack_id": "pack-web-render",
                        "version": "1.3.0",
                        "expected_sha256": web_art["sha256"],
                        "entrypoint": "rules/web_engine_rules.py:build_presenter_overlay_html",
                        "args": {
                            "packaging_mode": "enhanced",
                            "title": "保险避坑 3 步法",
                            "accent_color": "#226448",
                            "callouts": [{"tag": "核心数据", "label": "省 30% 保费", "start_sec": 2.0, "end_sec": 5.0}],
                        },
                    },
                },
            ]
        },
        ensure_packs=[],
        download_pack_fn=lambda *a, **k: None,
        progress_cb=lambda *_a: None,
    )
    assert res["metrics"]["step_count"] == 2


def test_pack_pixel_jaycen_isolated_unpack_renders_object_scene(tmp_path: Path):
    """Extract built pack-pixel-jaycen@1.1.1 into an isolated directory with repo paths stripped
    and verify Jaycen v5 `object_scene` preflight/render succeeds without missing sibling modules
    (regression guard for Windows/Mac clean thick-client ModuleNotFoundError: content_objects).
    """
    import subprocess
    import tarfile

    from backend.app.local_workshop import packs as ws_packs

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    catalog = ws_packs.load_pack_catalog(data_dir)
    st_p, _ = ws_packs._build_pixel_jaycen(data_dir, catalog, force=True)
    assert st_p == "built"

    pj_art = catalog["packs"]["pack-pixel-jaycen"]["artifacts"]["noarch"]
    assert pj_art["version"] == "1.1.1"
    pj_archive = ws_packs.packs_root(data_dir) / pj_art["relative_path"]
    assert pj_archive.is_file()

    unpack_dir = tmp_path / "clean_agent_plugin"
    unpack_dir.mkdir(parents=True, exist_ok=True)
    with tarfile.open(pj_archive, "r:gz") as tf:
        names = tf.getnames()
        assert "scripts/content_objects.py" in names
        assert "scripts/jaycen_bridge.py" in names
        assert "scripts/pixel_video.py" in names
        tf.extractall(unpack_dir, filter="data")

    scripts_dir = unpack_dir / "scripts"
    upstream_dir = scripts_dir / "jaycen_upstream"
    smoke_code = f"""
import sys
# Strip repo source roots (preserving venv site-packages) so imports resolve strictly from unpacked pack-pixel-jaycen
sys.path = [p for p in sys.path if ("acquisition-space" not in p) or ("site-packages" in p) or ("dist-packages" in p)]
sys.path.insert(0, {str(upstream_dir)!r})
sys.path.insert(0, {str(scripts_dir)!r})

import pixel_video
import jaycen_bridge
import content_objects

sample_obj = {{
    "label": "医疗保单",
    "anchor": "医疗险",
    "at": 0.0,
    "motion": "rise",
    "layers": [
        ["white", "M 20 15 L 80 15 L 80 85 L 20 85 Z"],
        ["teal", "M 30 35 L 70 35 L 70 45 L 30 45 Z"],
    ],
}}
sprite = content_objects.render_pixel_object_sprite(sample_obj, 64, 0.5, variant="arcade")
assert sprite.size == (64, 64), f"unexpected sprite size {{sprite.size}}"

beat = {{
    "start": 0.0,
    "end": 4.0,
    "layout": "object_scene",
    "visual": "object_scene",
    "title": "医疗险三要点",
    "narration": "家庭医疗险看三处",
    "objects": [sample_obj],
}}
for var in ("arcade", "console", "quest"):
    frame = jaycen_bridge.render_jaycen_frame(
        var,
        "object_scene",
        "night_city",
        0.5,
        0.0,
        4.0,
        0.2,
        beat,
        (246, 198, 72),
        title="隔离解包冒烟",
    )
    assert isinstance(frame, dict) and frame.get("lo") is not None and frame["lo"].size == (480, 270), f"bad bundle for {{var}}: {{frame}}"
print("ISOLATED_PIXEL_PACK_OK")
"""
    proc = subprocess.run(
        [sys.executable, "-I", "-c", smoke_code],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, f"Isolated pack smoke failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert "ISOLATED_PIXEL_PACK_OK" in proc.stdout


def test_stale_installed_pack_110_triggers_auto_upgrade_to_111(tmp_path: Path):
    """Verify an existing Windows/Mac client with broken pack-pixel-jaycen@1.1.0 automatically
    receives ensure_packs for 1.1.1 on dispatch (and stops upgrading once 1.1.1 is installed).
    """
    from backend.app.local_workshop import packs as ws_packs
    from backend.app.local_workshop.timeline_bundler import build_timeline_dispatch_payload

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    catalog = ws_packs.load_pack_catalog(data_dir)
    ws_packs._build_pixel_jaycen(data_dir, catalog, force=True)
    ws_packs.save_pack_catalog(data_dir, catalog)

    bundle_tar = tmp_path / "pixel_bundle.tar.gz"
    bundle_tar.write_bytes(b"fake-tar")
    audio_wav = tmp_path / "narration.wav"
    audio_wav.write_bytes(b"fake-wav")
    bundle_info = {
        "engine": "pixel",
        "bundle_archive": bundle_tar,
        "audio_file": audio_wav,
        "duration_sec": 8.0,
        "aspect_ratio": "16:9",
    }

    # Case 1: Client already has stale 1.1.0 -> MUST emit ensure_packs for 1.1.1
    out_stale = build_timeline_dispatch_payload(
        data_dir=data_dir,
        job_id="job_pixel_upgrade",
        bundle_info=bundle_info,
        node_info={
            "platform_key": "windows_x64",
            "installed_packs": {
                "pack-media-core": {"version": "1.0.0"},
                "pack-pixel-jaycen": {"version": "1.1.0", "versions": ["1.1.0"]},
                "pack-fonts-cjk": {"version": "1.0.0"},
            },
        },
    )
    ensured_stale = {p["pack_id"]: p["version"] for p in out_stale["ensure_packs"]}
    assert ensured_stale.get("pack-pixel-jaycen") == "1.1.1"
    assert out_stale["plan"]["pack_requirements"]["pack-pixel-jaycen"] == "^1.1.1"

    # Case 2: Once client has 1.1.1 -> MUST NOT re-download pack-pixel-jaycen
    out_fresh = build_timeline_dispatch_payload(
        data_dir=data_dir,
        job_id="job_pixel_fresh",
        bundle_info=bundle_info,
        node_info={
            "platform_key": "windows_x64",
            "installed_packs": {
                "pack-media-core": {"version": "1.0.0"},
                "pack-pixel-jaycen": {"version": "1.1.1", "versions": ["1.1.0", "1.1.1"]},
                "pack-fonts-cjk": {"version": "1.0.0"},
            },
        },
    )
    ensured_fresh = {p["pack_id"]: p["version"] for p in out_fresh["ensure_packs"]}
    assert "pack-pixel-jaycen" not in ensured_fresh


def test_presenter_package_classic_vs_enhanced_and_zero_cost_compare(tmp_path: Path, monkeypatch):
    import shutil
    import subprocess

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("ffmpeg not available in host PATH")

    monkeypatch.setenv("ACQUISITION_TEST_FAST_FFMPEG", "1")
    # Generate a tiny 3-second synthetic talking-head video with tone audio
    raw_mp4 = tmp_path / "presenter-source.mp4"
    subprocess.run(
        [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "color=c=#334155:s=360x640:d=3:r=12",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "96k",
            str(raw_mp4),
        ],
        check=True,
    )
    assert raw_mp4.is_file()

    from backend.app.local_workshop.presenter_pipeline import run_local_presenter_package

    body_text = "第一点帮你省 30% 保费。第二点避开 3 个理赔坑。第三点记住等待期关键结论。"

    # 1. Classic mode: no callouts, no loudnorm, no 9-grid contact sheet
    out_classic = tmp_path / "out_classic"
    res_c = run_local_presenter_package(
        state_dir=tmp_path / "state_c",
        job_id="job_p_classic",
        input_file=raw_mp4,
        output_dir=out_classic,
        title="保险避坑 3 步法",
        body=body_text,
        packaging_mode="classic",
    )
    assert (out_classic / "video.mp4").is_file()
    assert (out_classic / "cover-portrait.png").is_file()
    assert (out_classic / "cover-landscape.png").is_file()
    assert not (out_classic / "contact-sheet-9.png").exists()
    assert res_c["packaging_metrics"]["packaging_mode"] == "classic"
    assert res_c["packaging_metrics"]["keypoint_callout_count"] == 0
    assert res_c["packaging_metrics"]["loudnorm_enabled"] is False
    assert res_c["packaging_metrics"]["contact_sheet_enabled"] is False

    # 2. Enhanced mode (lanshu-presenter Route 2): callouts + -16 LUFS + 9-grid contact sheet QC
    out_enh = tmp_path / "out_enh"
    res_e = run_local_presenter_package(
        state_dir=tmp_path / "state_e",
        job_id="job_p_enhanced",
        input_file=raw_mp4,
        output_dir=out_enh,
        title="保险避坑 3 步法",
        body=body_text,
        packaging_mode="enhanced",
    )
    assert (out_enh / "video.mp4").is_file()
    assert (out_enh / "cover-portrait.png").is_file()
    assert (out_enh / "cover-landscape.png").is_file()
    assert (out_enh / "contact-sheet-9.png").is_file()
    pm_e = res_e["packaging_metrics"]
    assert pm_e["packaging_mode"] == "enhanced"
    assert pm_e["keypoint_callout_count"] >= 2
    assert pm_e["loudnorm_enabled"] is True
    assert pm_e["target_lufs"] == -16.0
    assert pm_e["contact_sheet_enabled"] is True
    assert pm_e["checked_frames"] == 9
    assert pm_e["qc_passed"] is True


def test_b2_b3_b4_client_asr_mp3_passthrough_and_zero_node_markmap(tmp_path: Path, monkeypatch):
    from backend.app.local_workshop.client_asr import build_local_asr_transcribe_plan
    from backend.app.local_workshop import timeline_bundler as tb

    # B2: Zero-upload client ASR plan compiles extract_audio + asr.transcribe for video inputs
    plan = build_local_asr_transcribe_plan(
        data_dir=tmp_path / "data",
        job_id="asr_job_1",
        input_file_ref="@local:demo.mp4",
        language="zh",
        is_video=True,
        platform_key="macos_arm64",
    )
    ops = [s["op"] for s in plan["steps"]]
    assert ops == ["media.extract_audio", "asr.transcribe"]
    assert plan["steps"][1]["params"]["input_file"] == "@step:extract_audio.audio_path"

    # B4a: Minimax native narration.mp3 passthrough avoids server FFmpeg re-encode completely
    work = tmp_path / "work_mp3"
    work.mkdir()
    mp3_file = work / "narration.mp3"
    mp3_file.write_bytes(b"ID3" + b"\x00" * 512)
    wav_file = work / "narration.wav"
    wav_file.write_bytes(b"RIFF" + b"\x00" * 64)

    def _boom_ffmpeg(*_a, **_k):
        raise AssertionError("Should NOT call server FFmpeg when narration.mp3 already exists!")

    monkeypatch.setattr(tb, "_encode_raw_narration_m4a", _boom_ffmpeg)
    chosen = tb._resolve_client_narration_audio(work, wav_file, "ffmpeg")
    assert chosen == mp3_file

    # B4b: Zero-Node pure-Python browser Markmap HTML + client player_html injection
    html = tb._build_client_browser_markmap_html("# 保险避坑\n## 第一点\n- 省30%保费\n", title="保险避坑")
    assert 'data-client-markdown-render="1"' in html
    assert "__bootClientMarkmap" in html

    assembled = sr._assemble_markmap_player_html(
        html,
        {"nodes": []},
        {"meta": {}},
        "window.__playerCore = true;",
        "",
        browser_render_js="window.__renderMarkmapFromMarkdown = function(){};",
    )
    assert "__renderMarkmapFromMarkdown" in assembled
    assert "window.__bootClientMarkmap()" in assembled
