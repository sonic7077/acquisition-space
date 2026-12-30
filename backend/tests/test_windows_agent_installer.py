"""Unit tests for Windows Inno Setup installer lock-handling and custom-dir self-uninstall script."""
from __future__ import annotations

from pathlib import Path
import re

import pytest

from executor.vcat_agent import build_detached_uninstall_script


REPO_ROOT = Path(__file__).resolve().parents[2]
INSTALLER_ISS = REPO_ROOT / "executor" / "packaging" / "installer.iss"
UNINSTALL_CLEANUP_PS1 = REPO_ROOT / "executor" / "packaging" / "uninstall_cleanup.ps1"


def test_windows_installer_iss_proactively_stops_agent_and_checks_file_lock():
    raw = INSTALLER_ISS.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf"), "installer.iss must keep UTF-8 BOM for Inno Setup 6 on en-US runners"

    text = raw.decode("utf-8-sig")
    assert "CloseApplications=yes" in text
    assert "RestartApplications=no" in text
    assert "[Code]" in text

    code_section = text.split("[Code]", 1)[1]
    assert "function IsFileLockedForWrite(" in code_section
    assert "TFileStream.Create(FilePath, fmOpenReadWrite)" in code_section
    assert "function StopRunningAgentAndWait(" in code_section
    assert "'{sys}\\taskkill.exe'" in code_section
    assert "'/F /IM AcquisitionAgent.exe /T'" in code_section
    assert "function PrepareToInstall(var NeedsRestart: Boolean): String;" in code_section
    assert "function InitializeUninstall(): Boolean;" in code_section
    assert code_section.count("StopRunningAgentAndWait(TargetExe)") >= 2

    # Sanity-check Pascal block balance inside [Code]
    stripped = re.sub(r"\{[^}]*\}", "", code_section)
    stripped = re.sub(r"'[^']*'", "''", stripped)
    block_openers = len(re.findall(r"\b(?:begin|try)\b", stripped, flags=re.I))
    block_closers = len(re.findall(r"\bend\b", stripped, flags=re.I))
    assert block_openers == block_closers and block_openers >= 6


def test_uninstall_cleanup_ps1_kills_agent_process_tree():
    text = UNINSTALL_CLEANUP_PS1.read_text(encoding="utf-8")
    assert "taskkill.exe" in text
    assert "/F /IM AcquisitionAgent.exe /T" in text
    assert 'Get-Process -Name "AcquisitionAgent"' in text


def test_detached_windows_uninstall_script_supports_custom_install_dir(tmp_path):
    state_dir = tmp_path / ".acquisition-vcat-agent"
    ext, script = build_detached_uninstall_script(
        state_dir,
        os_platform="windows",
        delay_sec=1.5,
        app_dir=r"D:\小V猫\AcquisitionAgent",
    )
    assert ext == ".ps1"
    assert r'$DetectedAppDir = ' + r"'D:\小V猫\AcquisitionAgent'" in script
    assert r'& "$env:SystemRoot\System32\taskkill.exe" /F /IM AcquisitionAgent.exe /T' in script
    assert r"HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\{8E9F4A5C-2A1D-4E53-9B93-3B61C632E8F1}_is1" in script
    assert r"HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\{8E9F4A5C-2A1D-4E53-9B93-3B61C632E8F1}_is1" in script
    assert "$props.InstallLocation" in script
    assert "$props.UninstallString" in script
    # Guard ensures recursive deletion never wipes an unrelated parent directory (e.g. D:\小V猫)
    assert '(Split-Path -Leaf $dir) -ieq "AcquisitionAgent"' in script
    # PowerShell braces must be single braces, not escaped double braces from Python f-strings
    assert "{{" not in script and "}}" not in script


def test_detached_windows_uninstall_script_escapes_quotes_and_protects_vcat(tmp_path):
    state_dir = tmp_path / ".acquisition-vcat-agent"
    ext, script = build_detached_uninstall_script(
        state_dir,
        os_platform="win32",
        app_dir=r"D:\Bob's Apps\AcquisitionAgent",
    )
    assert ext == ".ps1"
    assert r"$DetectedAppDir = 'D:\Bob''s Apps\AcquisitionAgent'" in script

    with pytest.raises(ValueError, match=r"\.vcat"):
        build_detached_uninstall_script(tmp_path / ".vcat" / "agent", os_platform="windows")
