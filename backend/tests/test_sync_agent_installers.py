"""Unit tests for scripts/sync_agent_installers.py change detection, workflow trigger, SHA-256 verification & sync."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
from unittest.mock import patch

from scripts import sync_agent_installers as mod


def _init_git_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
    (repo / "executor" / "packaging").mkdir(parents=True)
    (repo / "backend").mkdir()
    (repo / "executor" / "vcat_agent.py").write_text('AGENT_VERSION = "3.1.0"\n', encoding="utf-8")
    (repo / "executor" / "desktop_app.py").write_text("# desktop\n", encoding="utf-8")
    (repo / "executor" / "packaging" / "build_macos.sh").write_text("#!/bin/bash\n", encoding="utf-8")
    (repo / "backend" / "app.py").write_text("# backend v1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)
    return repo


def test_source_hash_ignores_backend_changes_and_detects_executor_changes(tmp_path):
    repo = _init_git_repo(tmp_path)
    h1 = mod.compute_source_hash(repo, "HEAD")
    assert len(h1) == 16

    # Changing backend/ does NOT change installer source_hash
    (repo / "backend" / "app.py").write_text("# backend v2\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "backend only"], cwd=repo, check=True)
    h2 = mod.compute_source_hash(repo, "HEAD")
    assert h2 == h1

    # Changing executor/vcat_agent.py DOES change source_hash
    (repo / "executor" / "vcat_agent.py").write_text('AGENT_VERSION = "3.1.1"\n', encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "agent bump"], cwd=repo, check=True)
    h3 = mod.compute_source_hash(repo, "HEAD")
    assert h3 != h1


def test_needs_installer_sync_matrix():
    full_files = {
        "AcquisitionAgent-macOS-arm64.pkg": 100,
        "AcquisitionAgent-macOS-x64.pkg": 100,
        "AcquisitionAgent-Windows-x64-Setup.exe": 100,
    }
    full_manifest = {
        "source_hash": "abcd1234abcd1234",
        "installers": {
            "macos_arm64": {"filename": "AcquisitionAgent-macOS-arm64.pkg"},
            "macos_x64": {"filename": "AcquisitionAgent-macOS-x64.pkg"},
            "windows_x64": {"filename": "AcquisitionAgent-Windows-x64-Setup.exe"},
        },
    }
    # Up to date
    need, reason, missing = mod.needs_installer_sync(
        "abcd1234abcd1234",
        {"ok": True, "manifest": full_manifest, "files": full_files},
    )
    assert need is False and reason == "up_to_date" and missing == []

    # Source hash changed
    need2, reason2, _ = mod.needs_installer_sync(
        "9999999999999999",
        {"ok": True, "manifest": full_manifest, "files": full_files},
    )
    assert need2 is True and reason2 == "source_hash_changed"

    # Missing windows binary on disk
    partial_files = {k: v for k, v in full_files.items() if "Windows" not in k}
    need3, reason3, missing3 = mod.needs_installer_sync(
        "abcd1234abcd1234",
        {"ok": True, "manifest": full_manifest, "files": partial_files},
    )
    assert need3 is True and reason3 == "missing_platform_files" and missing3 == ["windows_x64"]


def test_prepare_sync_skips_when_up_to_date_and_triggers_when_changed(tmp_path):
    repo = _init_git_repo(tmp_path)
    commit = mod.resolve_commit_sha(repo, "HEAD")
    expected_hash = mod.compute_source_hash(repo, commit)

    up_to_date_remote = {
        "ok": True,
        "exists": True,
        "manifest": {
            "source_hash": expected_hash,
            "installers": {k: {"filename": v} for k, v in mod.EXPECTED_PLATFORMS.items()},
        },
        "files": {v: 1024 for v in mod.EXPECTED_PLATFORMS.values()},
    }
    with patch.object(mod, "read_remote_installer_state", return_value=up_to_date_remote), \
         patch.object(mod, "trigger_workflow_build") as mock_trigger:
        res = mod.prepare_sync(repo_root=repo, commit=commit)
        assert res["needsSync"] is False
        assert res["status"] == "up_to_date"
        mock_trigger.assert_not_called()

    # Remote missing -> triggers workflow when no release/run exists
    empty_remote = {"ok": True, "exists": False, "manifest": None, "files": {}}
    with patch.object(mod, "read_remote_installer_state", return_value=empty_remote), \
         patch.object(mod, "fetch_release_manifest", return_value=None), \
         patch.object(mod, "find_matching_workflow_run", return_value=None), \
         patch.object(mod, "trigger_workflow_build", return_value={"ok": True, "triggered": True}) as mock_trigger2:
        res2 = mod.prepare_sync(repo_root=repo, commit=commit)
        assert res2["needsSync"] is True
        assert res2["status"] == "triggered"
        mock_trigger2.assert_called_once()


def test_download_and_verify_installers_checks_sha256(tmp_path):
    pkg_bytes = b"fake-pkg-bytes"
    pkg_sha = hashlib.sha256(pkg_bytes).hexdigest()
    manifest = {
        "version": "3.1.0",
        "source_hash": "1111222233334444",
        "installers": {
            "macos_arm64": {
                "filename": "AcquisitionAgent-macOS-arm64.pkg",
                "size_bytes": len(pkg_bytes),
                "sha256": pkg_sha,
            }
        },
    }

    def fake_run(cmd, **kwargs):
        dest = Path(cmd[cmd.index("-D") + 1])
        (dest / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        (dest / "AcquisitionAgent-macOS-arm64.pkg").write_bytes(pkg_bytes)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    with patch.object(mod.subprocess, "run", side_effect=fake_run):
        ok_res = mod.download_and_verify_installers(tmp_path / "dl1", expected_hash="1111222233334444")
        assert ok_res["ok"] is True
        assert ok_res["platforms"] == ["macos_arm64"]

        bad_hash = mod.download_and_verify_installers(tmp_path / "dl2", expected_hash="deadbeefdeadbeef")
        assert bad_hash["ok"] is False
        assert "指纹不匹配" in bad_hash["error"]
