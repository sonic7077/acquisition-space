"""Stage 3 packaging, single-file hot-upgrade embedding, CLI archive, and clean plugin lifecycle tests."""
from __future__ import annotations

import importlib.util
import io
from pathlib import Path
import sys
import tarfile
import zipfile

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.operations.agent_installer import (
    CURRENT_AGENT_VERSION,
    build_agent_package,
    read_current_agent_script,
)
from executor import vcat_agent


def test_version_alignment_and_single_file_hot_upgrade_embeds_skill_runtime(tmp_path: Path):
    assert vcat_agent.AGENT_VERSION == CURRENT_AGENT_VERSION == "3.11.3"

    raw_bytes, sha256_hex = read_current_agent_script()
    assert len(raw_bytes) > 50_000
    assert len(sha256_hex) == 64

    # Drop ONLY the single hot-upgrade file into an isolated folder with NO sibling skill_runtime.py
    isolated_dir = tmp_path / "isolated_hot_upgrade"
    isolated_dir.mkdir(parents=True, exist_ok=True)
    standalone_file = isolated_dir / "vcat_agent_standalone.py"
    standalone_file.write_bytes(raw_bytes)

    # Temporarily clear skill_runtime from sys.modules and load standalone file to verify embedded fallback
    orig_sr = sys.modules.pop("skill_runtime", None)
    orig_path = list(sys.path)
    try:
        sys.path = [p for p in sys.path if not p.endswith("/executor") and not p.endswith("\\executor")]
        spec = importlib.util.spec_from_file_location("vcat_agent_standalone", str(standalone_file))
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        assert mod.AGENT_VERSION == "3.11.3"
        assert mod._skill_runtime is not None
        pm = mod._skill_runtime.PluginManager(tmp_path / "state")
        assert pm.list_installed() == {}
        caps = mod._skill_runtime.detect_host_capabilities(tmp_path / "state", pm)
        assert caps["supports_local_workshop"] is True
        assert caps["skill_runner_protocol"] == "v2"
    finally:
        sys.path = orig_path
        if orig_sr is not None:
            sys.modules["skill_runtime"] = orig_sr


def test_cli_agent_packages_include_skill_runtime_and_stay_lightweight():
    fname_mac, _, raw_mac = build_agent_package("macos_arm64")
    assert fname_mac.endswith(".tar.gz")
    assert len(raw_mac) < 5 * 1024 * 1024  # lightweight source archive (< 5 MB, zero heavy binaries)
    with tarfile.open(fileobj=io.BytesIO(raw_mac), mode="r:gz") as tar:
        names = set(tar.getnames())
        assert "vcat_agent.py" in names
        assert "skill_runtime.py" in names
        assert "workbuddy_bridge.py" in names

    fname_win, _, raw_win = build_agent_package("windows_x64")
    assert fname_win.endswith(".zip")
    assert len(raw_win) < 5 * 1024 * 1024
    with zipfile.ZipFile(io.BytesIO(raw_win), "r") as zf:
        names = set(zf.namelist())
        assert "vcat_agent.py" in names
        assert "skill_runtime.py" in names
        assert "workbuddy_bridge.py" in names


def test_plugin_uninstall_and_cache_prune_clean_state(tmp_path: Path):
    from executor.skill_runtime import PluginManager

    state_dir = tmp_path / "clean_state"
    pm = PluginManager(state_dir)

    # Create a tiny valid tar.gz plugin pack and install -> verify -> uninstall -> prune
    pack_tar = tmp_path / "dummy.tar.gz"
    import hashlib, json
    manifest = {"pack_id": "pack-dummy", "version": "1.0.0", "platform": "noarch", "entries": {"hello": "bin/hello.txt"}}
    with tarfile.open(pack_tar, "w:gz") as tar:
        m_bytes = json.dumps(manifest).encode("utf-8")
        mi = tarfile.TarInfo("manifest.json")
        mi.size = len(m_bytes)
        tar.addfile(mi, io.BytesIO(m_bytes))
        h_bytes = b"hello isolated pack"
        hi = tarfile.TarInfo("bin/hello.txt")
        hi.size = len(h_bytes)
        tar.addfile(hi, io.BytesIO(h_bytes))

    sha = hashlib.sha256(pack_tar.read_bytes()).hexdigest()

    class _FakeResp:
        status_code = 200
        headers = {"Content-Length": str(pack_tar.stat().st_size)}

        def iter_bytes(self, chunk_size=65536):
            yield pack_tar.read_bytes()

    res = pm.install_pack(
        pack_id="pack-dummy",
        version="1.0.0",
        download_path="/internal/agents/plugin-packs/pack-dummy/1.0.0/noarch",
        expected_sha256=sha,
        download_fn=lambda path, headers: _FakeResp(),
    )
    assert res["already_installed"] is False
    assert "pack-dummy" in pm.list_installed()
    assert pm.resolve_entry("pack-dummy", "hello") is not None

    # Create scratch junk & verify prune removes it
    scratch_job = state_dir / "workspace" / "scratch" / "old_job"
    scratch_job.mkdir(parents=True, exist_ok=True)
    (scratch_job / "tmp.bin").write_bytes(b"x" * 2048)
    pruned = pm.prune_cache(max_scratch_age_days=0)
    assert pruned["removed_scratch_items"] >= 1
    assert pruned["freed_bytes"] >= 2048

    # Uninstall cleans directory & ledger
    un = pm.uninstall_pack("pack-dummy")
    assert un["removed"] == ["1.0.0"]
    assert pm.list_installed() == {}


def test_hot_upgrade_loads_cleanly_on_legacy_shell_without_wave_stdlib(tmp_path: Path, monkeypatch):
    """Simulate an old v3.2.2 PyInstaller binary that never bundled stdlib `wave`."""
    raw_bytes, _ = read_current_agent_script()
    isolated_dir = tmp_path / "legacy_no_wave"
    isolated_dir.mkdir(parents=True, exist_ok=True)
    standalone_file = isolated_dir / "vcat_agent.py"
    standalone_file.write_bytes(raw_bytes)

    orig_sr = sys.modules.pop("skill_runtime", None)
    orig_path = list(sys.path)
    monkeypatch.setitem(sys.modules, "wave", None)
    try:
        sys.path = [p for p in sys.path if not p.endswith("/executor") and not p.endswith("\\executor")]
        spec = importlib.util.spec_from_file_location("vcat_agent_no_wave", str(standalone_file))
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        assert mod._skill_runtime is not None
        pm = mod._skill_runtime.PluginManager(tmp_path / "state")
        assert pm.list_installed() == {}

        # Pure-struct WAV writer & reader must work even when `wave` is blocked
        wav_path = tmp_path / "synth_test.wav"
        mod._skill_runtime._write_pcm16_mono_wav(wav_path, [0.0, 12000.0, -12000.0] * 8000, 24000)
        assert wav_path.is_file() and wav_path.stat().st_size == 44 + 24000 * 2
        assert mod._skill_runtime._read_wav_duration_sec(wav_path) == 1.0
    finally:
        sys.path = orig_path
        sys.modules.pop("skill_runtime", None)
        if orig_sr is not None:
            sys.modules["skill_runtime"] = orig_sr


def test_broken_embedded_skill_runtime_does_not_poison_sys_modules_or_crash_runner(tmp_path: Path):
    """If embedded skill_runtime raises mid-exec, sys.modules must be cleaned and Runner must not AttributeError."""
    import base64

    agent_src = (ROOT / "executor" / "vcat_agent.py").read_text(encoding="utf-8")
    broken_sr_b64 = base64.b64encode(b"import _definitely_missing_stdlib_xyz_\nclass PluginManager: pass\n").decode("ascii")
    patched = agent_src.replace(
        '_EMBEDDED_SKILL_RUNTIME_B64: str = ""  # __EMBED_SKILL_RUNTIME__',
        f'_EMBEDDED_SKILL_RUNTIME_B64: str = "{broken_sr_b64}"  # __EMBED_SKILL_RUNTIME__',
        1,
    )
    isolated_dir = tmp_path / "broken_sr_only"
    isolated_dir.mkdir(parents=True, exist_ok=True)
    standalone_file = isolated_dir / "vcat_agent.py"
    standalone_file.write_text(patched, encoding="utf-8")

    orig_sr = sys.modules.pop("skill_runtime", None)
    orig_path = list(sys.path)
    try:
        sys.path = [p for p in sys.path if not p.endswith("/executor") and not p.endswith("\\executor")]
        spec = importlib.util.spec_from_file_location("vcat_agent_broken_sr", str(standalone_file))
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        assert mod._skill_runtime is None
        assert "skill_runtime" not in sys.modules
        assert "_definitely_missing_stdlib_xyz_" in mod._SKILL_RUNTIME_LOAD_ERROR

        runner = mod.VcatAgentRunner(
            server_url="http://127.0.0.1:18787",
            mcp_url="http://127.0.0.1:3199/mcp",
            mcp_token="",
            state_dir=tmp_path / "runner_state",
        )
        assert runner.plugin_manager is None
        assert runner.local_assets is None
        assert runner.skill_runner is None
    finally:
        sys.path = orig_path
        sys.modules.pop("skill_runtime", None)
        if orig_sr is not None:
            sys.modules["skill_runtime"] = orig_sr


def test_upgrade_preflight_validation_rejects_incompatible_payload():
    import base64
    import pytest

    raw_bytes, _ = read_current_agent_script()
    # Valid single-file bundle must pass preflight
    vcat_agent._validate_upgrade_script_compatibility(raw_bytes)

    # Top-level missing stdlib import must be rejected before disk overwrite
    bad_top = b'import _nonexistent_module_for_preflight_test_\nAGENT_VERSION = "9.9.9"\n'
    with pytest.raises(ValueError, match="缺少依赖模块"):
        vcat_agent._validate_upgrade_script_compatibility(bad_top)

    # Broken embedded skill_runtime must be rejected before disk overwrite
    broken_sr_b64 = base64.b64encode(b"import _nonexistent_sr_dep_\n").decode("ascii")
    bad_embedded = (
        f'AGENT_VERSION = "9.9.9"\n_EMBEDDED_SKILL_RUNTIME_B64: str = "{broken_sr_b64}"\n'
    ).encode("utf-8")
    with pytest.raises(ValueError, match="skill_runtime 不兼容"):
        vcat_agent._validate_upgrade_script_compatibility(bad_embedded)


def test_desktop_app_auto_cleans_broken_and_stale_runtime_overlay(tmp_path: Path):
    from executor import desktop_app

    state_dir = tmp_path / "gui_state"
    rt_dir = state_dir / "runtime"
    rt_dir.mkdir(parents=True, exist_ok=True)
    overlay = rt_dir / "vcat_agent.py"

    # 1. Broken newer overlay -> auto-deleted and falls back to bundled vcat_agent
    overlay.write_text('AGENT_VERSION = "9.9.9"\nimport _nonexistent_overlay_dep_\n', encoding="utf-8")
    mod = desktop_app._load_vcat_agent_module(state_dir)
    assert mod.AGENT_VERSION == vcat_agent.AGENT_VERSION
    assert not overlay.exists()

    # 2. Stale older overlay (<= bundled version) -> auto-cleaned on startup
    overlay.write_text('AGENT_VERSION = "1.0.0"\n', encoding="utf-8")
    mod2 = desktop_app._load_vcat_agent_module(state_dir)
    assert mod2.AGENT_VERSION == vcat_agent.AGENT_VERSION
    assert not overlay.exists()

    # 3. Installers clear legacy runtime overlay dir while preserving credentials/plugins
    win_cleanup = (ROOT / "executor" / "packaging" / "cleanup_legacy.ps1").read_text(encoding="utf-8")
    mac_build = (ROOT / "executor" / "packaging" / "build_macos.sh").read_text(encoding="utf-8")
    assert ".acquisition-vcat-agent\\runtime" in win_cleanup
    assert 'rm -rf "$STATE_DIR/runtime"' in mac_build


def test_shell_supervisor_mount_auto_cleans_broken_cached_runtime_and_falls_back(tmp_path: Path, monkeypatch):
    import hashlib

    monkeypatch.setenv("ACQ_SKIP_USER_ENV", "1")
    monkeypatch.setenv("ACQ_SKIP_AUTO_PIP", "1")

    from executor.shell_supervisor import ProfileRecord, ShellSupervisor

    root = tmp_path / "shell_heal"
    sup = ShellSupervisor(
        root_dir=root,
        gateway_port=0,
        bundled_script_path=ROOT / "executor" / "vcat_agent.py",
        use_subprocess_workers=False,
    )
    try:
        # Seed a broken cached runtime directory whose SHA matches metadata, so mount_profile runs it and hits crash
        bad_bytes = b'AGENT_VERSION = "9.9.9"\n# --worker-mode\nraise RuntimeError("simulated incompatible runtime crash")\n'
        bad_sha = hashlib.sha256(bad_bytes).hexdigest()
        bad_key = sup.runtime_mgr.make_runtime_key("9.9.9", bad_sha)
        bad_dir = sup.runtime_mgr.runtimes_dir / bad_key
        bad_dir.mkdir(parents=True, exist_ok=True)
        bad_script = bad_dir / "vcat_agent.py"
        bad_script.write_bytes(bad_bytes)
        sup.runtime_mgr._touch_meta(bad_dir, version="9.9.9", sha256=bad_sha, runtime_key=bad_key)

        rec = ProfileRecord(
            profile_id="prof_heal_test",
            server_origin="http://127.0.0.1:18787",
            server_url="http://127.0.0.1:18787",
            owner_user_id="user_heal",
            node_id="node_heal",
            node_name="heal-node",
            pinned_version="9.9.9",
            pinned_sha256=bad_sha,
            runtime_key=bad_key,
        )
        pdir = sup.profile_dir(rec.profile_id)
        pdir.mkdir(parents=True, exist_ok=True)
        (pdir / "node_credentials.json").write_text(
            '{"node_id":"node_heal","node_secret":"sec_heal","node_name":"heal-node","owner_user_id":"user_heal"}',
            encoding="utf-8",
        )

        # Real subprocess launch of bad_script exits non-zero immediately -> ShellSupervisor auto-deletes bad_dir
        # and falls back cleanly to bundled vcat_agent (which runs inproc when use_subprocess_workers=False).
        mounted = sup.mount_profile(rec)
        assert mounted["ok"] is True
        assert mounted["version"] == sup.runtime_mgr.bundled_version
        assert not bad_dir.exists()
    finally:
        sup.stop()
