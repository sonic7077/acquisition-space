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
    assert vcat_agent.AGENT_VERSION == CURRENT_AGENT_VERSION == "3.7.1"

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
        assert mod.AGENT_VERSION == "3.7.1"
        assert mod._skill_runtime is not None
        pm = mod._skill_runtime.PluginManager(tmp_path / "state")
        assert pm.list_installed() == {}
        caps = mod._skill_runtime.detect_host_capabilities(tmp_path / "state", pm)
        assert caps["supports_local_workshop"] is True
        assert caps["skill_runner_protocol"] == "v1"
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
