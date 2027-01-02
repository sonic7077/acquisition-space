"""Agent packaging, one-click installer script generation, OS env persistence helpers, and local start."""
from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
import io
import os
from pathlib import Path
import platform
import shlex
import socket
import subprocess
import sys
import tarfile
from typing import Any
from urllib.parse import urlparse
import zipfile

ROOT_DIR = Path(__file__).resolve().parents[3]
EXECUTOR_DIR = ROOT_DIR / "executor"

SUPPORTED_AGENT_OS: dict[str, dict[str, str]] = {
    "macos_arm64": {
        "label": "macOS (Apple Silicon / M系列)",
        "archive_ext": ".tar.gz",
        "script_ext": ".sh",
        "shell": "bash",
        "keepalive": "launchd KeepAlive=true (5秒崩溃自启) + caffeinate 防休眠 + 120s看门狗 + 单实例锁",
    },
    "macos_x64": {
        "label": "macOS (Intel x64)",
        "archive_ext": ".tar.gz",
        "script_ext": ".sh",
        "shell": "bash",
        "keepalive": "launchd KeepAlive=true (5秒崩溃自启) + caffeinate 防休眠 + 120s看门狗 + 单实例锁",
    },
    "windows_x64": {
        "label": "Windows 10/11 (x64)",
        "archive_ext": ".zip",
        "script_ext": ".ps1",
        "shell": "powershell",
        "keepalive": "登录计划任务 (失败1分钟重启) + 3秒外层循环自拉起 + 120s看门狗 + 单实例锁",
    },
    "linux_x64": {
        "label": "Linux (x64)",
        "archive_ext": ".tar.gz",
        "script_ext": ".sh",
        "shell": "bash",
        "keepalive": "systemd user Restart=always (5秒自启) + nohup循环兜底 + 120s看门狗 + 单实例锁",
    },
}

DEFAULT_PROTOCOL_SCHEME = "acq-vcat-agent"
DEFAULT_VCAT_DOWNLOAD_URL = "https://baoteyun.com/vcat"
CURRENT_AGENT_VERSION = "3.11.2"

GUI_INSTALLER_SPECS: dict[str, dict[str, str]] = {
    "macos_arm64": {
        "filename": "AcquisitionAgent-macOS-arm64.pkg",
        "media_type": "application/octet-stream",
        "env_var": "ACQ_AGENT_INSTALLER_URL_MACOS_ARM64",
    },
    "macos_x64": {
        "filename": "AcquisitionAgent-macOS-x64.pkg",
        "media_type": "application/octet-stream",
        "env_var": "ACQ_AGENT_INSTALLER_URL_MACOS_X64",
    },
    "windows_x64": {
        "filename": "AcquisitionAgent-Windows-x64-Setup.exe",
        "media_type": "application/vnd.microsoft.portable-executable",
        "env_var": "ACQ_AGENT_INSTALLER_URL_WINDOWS_X64",
    },
}


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def find_local_gui_installer(data_dir: Path | None, os_key: str) -> Path | None:
    spec = GUI_INSTALLER_SPECS.get(os_key)
    if not spec or not data_dir:
        return None
    inst_dir = Path(data_dir) / "agent-installers"
    candidate = inst_dir / spec["filename"]
    if candidate.is_file():
        return candidate
    return None


def resolve_gui_installers(
    base_url: str,
    data_dir: Path | None = None,
    custom_installer_urls: dict[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """Return metadata for fixed GUI installers per supported OS (external URL or local hosted file)."""
    clean_base = base_url.rstrip("/")
    custom = custom_installer_urls if isinstance(custom_installer_urls, dict) else {}
    manifest_items: dict[str, dict[str, Any]] = {}
    cos_manifest_items: dict[str, dict[str, Any]] = {}
    if data_dir:
        import json

        for fname, target in (
            ("manifest.json", manifest_items),
            ("workshop_cos_manifest.json", cos_manifest_items),
        ):
            manifest_path = Path(data_dir) / "agent-installers" / fname
            if manifest_path.is_file():
                try:
                    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
                    if isinstance(raw, dict):
                        items = raw.get("installers") if isinstance(raw.get("installers"), dict) else raw
                        if isinstance(items, dict):
                            for k, v in items.items():
                                if isinstance(v, dict):
                                    target[str(k)] = v
                except Exception:
                    pass

    out: dict[str, dict[str, Any]] = {}
    for os_key in SUPPORTED_AGENT_OS:
        spec = GUI_INSTALLER_SPECS.get(os_key)
        if not spec:
            out[os_key] = {
                "supported": False,
                "available": False,
                "os_key": os_key,
                "filename": None,
                "version": CURRENT_AGENT_VERSION,
                "size_bytes": None,
                "sha256": None,
                "download_url": None,
                "source": None,
            }
            continue

        ext_url = ""
        raw_custom = custom.get(os_key)
        if isinstance(raw_custom, str) and raw_custom.strip():
            ext_url = raw_custom.strip()
        if not ext_url:
            ext_url = (os.environ.get(spec["env_var"]) or "").strip()

        local_file = find_local_gui_installer(data_dir, os_key)
        m_item = manifest_items.get(os_key) or {}
        cos_item = cos_manifest_items.get(os_key) or {}
        cos_key = ""
        if str(cos_item.get("storage_mode") or "").strip() == "oss" and str(cos_item.get("cos_object_key") or "").strip():
            cos_key = str(cos_item.get("cos_object_key") or "").strip()
        elif str(m_item.get("storage_mode") or "").strip() == "oss" and str(m_item.get("cos_object_key") or "").strip():
            cos_key = str(m_item.get("cos_object_key") or "").strip()

        if ext_url:
            out[os_key] = {
                "supported": True,
                "available": True,
                "os_key": os_key,
                "filename": str(m_item.get("filename") or spec["filename"]),
                "version": str(m_item.get("version") or CURRENT_AGENT_VERSION),
                "size_bytes": m_item.get("size_bytes"),
                "sha256": m_item.get("sha256"),
                "download_url": f"{clean_base}/api/ops/agent/installer?os={os_key}",
                "external_url": ext_url,
                "source": "external_url",
            }
        elif local_file is not None:
            st = local_file.stat()
            out[os_key] = {
                "supported": True,
                "available": True,
                "os_key": os_key,
                "filename": spec["filename"],
                "version": str(m_item.get("version") or CURRENT_AGENT_VERSION),
                "size_bytes": int(st.st_size),
                "sha256": str(m_item.get("sha256") or _file_sha256(local_file)),
                "download_url": f"{clean_base}/api/ops/agent/installer?os={os_key}",
                "external_url": None,
                "source": "local_file",
            }
        elif cos_key:
            out[os_key] = {
                "supported": True,
                "available": True,
                "os_key": os_key,
                "filename": str(cos_item.get("filename") or m_item.get("filename") or spec["filename"]),
                "version": str(cos_item.get("version") or m_item.get("version") or CURRENT_AGENT_VERSION),
                "size_bytes": cos_item.get("size_bytes") or m_item.get("size_bytes"),
                "sha256": str(cos_item.get("sha256") or m_item.get("sha256") or "") or None,
                "download_url": f"{clean_base}/api/ops/agent/installer?os={os_key}",
                "external_url": None,
                "cos_object_key": cos_key,
                "storage_mode": "oss",
                "source": "cos",
            }
        else:
            out[os_key] = {
                "supported": True,
                "available": False,
                "os_key": os_key,
                "filename": spec["filename"],
                "version": CURRENT_AGENT_VERSION,
                "size_bytes": None,
                "sha256": None,
                "download_url": f"{clean_base}/api/ops/agent/installer?os={os_key}",
                "external_url": None,
                "source": None,
            }
    return out


def render_uninstall_script(*, os_key: str) -> tuple[str, str, str]:
    """Generate a full uninstall script & one-line command covering BOTH GUI installer and legacy CLI installs.

    Never touches user media files or ~/.vcat promoter data.
    """
    if os_key not in SUPPORTED_AGENT_OS:
        raise ValueError(f"不支持的操作系统类型: {os_key}")

    if os_key == "windows_x64":
        script = """$ErrorActionPreference = "SilentlyContinue"
$StateDir = if ($env:VCAT_STATE_DIR) { $env:VCAT_STATE_DIR } else { Join-Path $env:USERPROFILE ".acquisition-vcat-agent" }
$AppDir = Join-Path $env:LOCALAPPDATA "AcquisitionAgent"

Write-Host "[1/4] 停止并移除系统自启与计划任务（兼容老命令行与图形化安装）..."
Unregister-ScheduledTask -TaskName "AcquisitionVcatAgent" -Confirm:$false -ErrorAction SilentlyContinue
Remove-ItemProperty -Path "HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Run" -Name "AcquisitionAgent" -ErrorAction SilentlyContinue
Remove-Item -Path "HKCU:\\Software\\Classes\\acq-vcat-agent" -Recurse -Force -ErrorAction SilentlyContinue

Write-Host "[2/4] 停止运行中的本机执行端进程..."
Get-Process -Name "AcquisitionAgent" -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Get-CimInstance Win32_Process -Filter "CommandLine LIKE '%vcat_agent.py%' OR CommandLine LIKE '%start-agent.cmd%'" -ErrorAction SilentlyContinue | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Seconds 1

Write-Host "[3/4] 删除图形化程序本体与历史状态目录（不会影响本地视频素材或渠道推广器数据）..."
$Unins = Join-Path $AppDir "unins000.exe"
if (Test-Path $Unins) {
  Start-Process -FilePath $Unins -ArgumentList "/VERYSILENT /NORESTART /SUPPRESSMSGBOXES" -Wait -ErrorAction SilentlyContinue
}
if (Test-Path $AppDir) { Remove-Item -Path $AppDir -Recurse -Force -ErrorAction SilentlyContinue }
if ($StateDir -and ($StateDir -ne $env:USERPROFILE) -and (Test-Path $StateDir)) {
  Remove-Item -Path $StateDir -Recurse -Force -ErrorAction SilentlyContinue
}

Write-Host "[4/4] 清理用户环境变量..."
foreach ($k in @("ACQ_VCAT_AGENT_HOME", "ACQ_VCAT_AGENT_BIN", "ACQ_VCAT_AGENT_PYTHON", "VCAT_SERVER_URL")) {
  [Environment]::SetEnvironmentVariable($k, $null, "User")
}
Write-Host "本机执行端（含历史命令行残留）已彻底卸载完成。"
"""
        one_line = (
            "powershell -NoProfile -ExecutionPolicy Bypass -Command "
            "\"Unregister-ScheduledTask -TaskName 'AcquisitionVcatAgent' -Confirm:$false -ErrorAction SilentlyContinue; "
            "Remove-ItemProperty -Path 'HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Run' -Name 'AcquisitionAgent' -ErrorAction SilentlyContinue; "
            "Remove-Item -Path 'HKCU:\\Software\\Classes\\acq-vcat-agent' -Recurse -Force -ErrorAction SilentlyContinue; "
            "Get-Process -Name 'AcquisitionAgent' -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue; "
            "Get-CimInstance Win32_Process -Filter \\\"CommandLine LIKE '%vcat_agent.py%' OR CommandLine LIKE '%start-agent.cmd%'\\\" -ErrorAction SilentlyContinue | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }; "
            "$a=Join-Path $env:LOCALAPPDATA 'AcquisitionAgent'; if(Test-Path (Join-Path $a 'unins000.exe')){Start-Process (Join-Path $a 'unins000.exe') -ArgumentList '/VERYSILENT /NORESTART' -Wait -ErrorAction SilentlyContinue}; "
            "Remove-Item -Path $a,(Join-Path $env:USERPROFILE '.acquisition-vcat-agent') -Recurse -Force -ErrorAction SilentlyContinue; "
            "@('ACQ_VCAT_AGENT_HOME','ACQ_VCAT_AGENT_BIN','ACQ_VCAT_AGENT_PYTHON','VCAT_SERVER_URL') | ForEach-Object { [Environment]::SetEnvironmentVariable($_,$null,'User') }; "
            "Write-Host '本机执行端已卸载完成'\""
        )
        return f"uninstall-vcat-agent-{os_key}.ps1", script, one_line

    is_macos = os_key in ("macos_arm64", "macos_x64")
    if is_macos:
        stop_block = """UID_VAL="$(id -u)"
PLIST_PATH="$HOME/Library/LaunchAgents/com.acquisition.vcat-agent.plist"
launchctl bootout "gui/$UID_VAL/com.acquisition.vcat-agent" >/dev/null 2>&1 || true
rm -f "$PLIST_PATH"
pkill -f "AcquisitionAgent" >/dev/null 2>&1 || true
pkill -f "vcat_agent.py" >/dev/null 2>&1 || true
pkill -f "caffeinate.*vcat_agent" >/dev/null 2>&1 || true
sleep 1
rm -rf "/Applications/获客空间执行端.app" "$HOME/Applications/获客空间执行端.app" 2>/dev/null || true
for k in ACQ_VCAT_AGENT_HOME ACQ_VCAT_AGENT_BIN ACQ_VCAT_AGENT_PYTHON VCAT_SERVER_URL; do
  launchctl unsetenv "$k" >/dev/null 2>&1 || true
done
LSREG="/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"
[ -x "$LSREG" ] && "$LSREG" -u "/Applications/获客空间执行端.app" >/dev/null 2>&1 || true"""
        one_line = (
            'launchctl bootout "gui/$(id -u)/com.acquisition.vcat-agent" >/dev/null 2>&1 || true; '
            'rm -f "$HOME/Library/LaunchAgents/com.acquisition.vcat-agent.plist"; '
            'pkill -f "AcquisitionAgent" >/dev/null 2>&1 || true; pkill -f "vcat_agent.py" >/dev/null 2>&1 || true; '
            'rm -rf "/Applications/获客空间执行端.app" "$HOME/Applications/获客空间执行端.app" "$HOME/.acquisition-vcat-agent"; '
            'for k in ACQ_VCAT_AGENT_HOME ACQ_VCAT_AGENT_BIN ACQ_VCAT_AGENT_PYTHON VCAT_SERVER_URL; do launchctl unsetenv "$k" >/dev/null 2>&1 || true; done; '
            'for rc in "$HOME/.zshrc" "$HOME/.bashrc"; do [ -f "$rc" ] && python3 -c "import pathlib,re,sys; p=pathlib.Path(sys.argv[1]); t=p.read_text(errors=\'replace\'); c=re.sub(r\'\\n?# >>> acquisition-vcat-agent env >>>.*?# <<< acquisition-vcat-agent env <<<\\n?\', \'\\n\', t, flags=re.S); p.write_text(c.strip()+(\'\\n\' if c.strip() else \'\'))" "$rc"; done; '
            'echo "本机执行端（含历史命令行残留）已卸载完成"'
        )
    else:
        stop_block = """systemctl --user disable --now acquisition-vcat-agent.service >/dev/null 2>&1 || true
rm -f "$HOME/.config/systemd/user/acquisition-vcat-agent.service"
systemctl --user daemon-reload >/dev/null 2>&1 || true
pkill -f "vcat_agent.py" >/dev/null 2>&1 || true
pkill -f "start-agent.sh" >/dev/null 2>&1 || true
sleep 1"""
        one_line = (
            'systemctl --user disable --now acquisition-vcat-agent.service >/dev/null 2>&1 || true; '
            'rm -f "$HOME/.config/systemd/user/acquisition-vcat-agent.service"; '
            'systemctl --user daemon-reload >/dev/null 2>&1 || true; '
            'pkill -f "vcat_agent.py" >/dev/null 2>&1 || true; '
            'rm -rf "$HOME/.acquisition-vcat-agent"; '
            'for rc in "$HOME/.bashrc" "$HOME/.zshrc"; do [ -f "$rc" ] && python3 -c "import pathlib,re,sys; p=pathlib.Path(sys.argv[1]); t=p.read_text(errors=\'replace\'); c=re.sub(r\'\\n?# >>> acquisition-vcat-agent env >>>.*?# <<< acquisition-vcat-agent env <<<\\n?\', \'\\n\', t, flags=re.S); p.write_text(c.strip()+(\'\\n\' if c.strip() else \'\'))" "$rc"; done; '
            'echo "本机执行端（含历史命令行残留）已卸载完成"'
        )

    script = f"""#!/usr/bin/env bash
set +e
BASE_DIR="${{VCAT_STATE_DIR:-$HOME/.acquisition-vcat-agent}}"
echo "[1/3] 停止并移除系统守护与进程（兼容新版图形化与历史命令行安装）..."
{stop_block}

echo "[2/3] 清理执行端状态目录（不会触碰本地素材或 ~/.vcat 渠道推广器数据）..."
if [ -n "$BASE_DIR" ] && [ "$BASE_DIR" != "/" ] && [ "$BASE_DIR" != "$HOME" ]; then
  rm -rf "$BASE_DIR"
fi

echo "[3/3] 清理 Shell 环境变量配置块..."
for rc in "$HOME/.zshrc" "$HOME/.bashrc"; do
  if [ -f "$rc" ]; then
    python3 - "$rc" <<'PYEOF' >/dev/null 2>&1 || true
import pathlib, re, sys
p = pathlib.Path(sys.argv[1])
text = p.read_text(encoding="utf-8", errors="replace")
cleaned = re.sub(r"\\n?# >>> acquisition-vcat-agent env >>>.*?# <<< acquisition-vcat-agent env <<<\\n?", "\\n", text, flags=re.S)
p.write_text(cleaned.strip() + ("\\n" if cleaned.strip() else ""), encoding="utf-8")
PYEOF
  fi
done
echo "本机执行端（含历史命令行残留）已彻底卸载完成。"
"""
    return f"uninstall-vcat-agent-{os_key}.sh", script, one_line


def parse_agent_version(ver: str | None) -> tuple[int, ...]:
    raw = (ver or "").strip().lstrip("vV")
    if not raw:
        return (0, 0, 0)
    parts: list[int] = []
    for seg in raw.split(".")[:3]:
        digits = "".join(ch for ch in seg if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)


def is_agent_version_outdated(ver: str | None) -> bool:
    return parse_agent_version(ver) < parse_agent_version(CURRENT_AGENT_VERSION)


def is_agent_version_ahead(ver: str | None) -> bool:
    if not ver or not str(ver).strip():
        return False
    return parse_agent_version(ver) > parse_agent_version(CURRENT_AGENT_VERSION)


_WORKBUDDY_EMBED_MARKER = '_EMBEDDED_WORKBUDDY_BRIDGE_B64: str = ""  # __EMBED_WORKBUDDY_BRIDGE__'
_SKILL_RUNTIME_EMBED_MARKER = '_EMBEDDED_SKILL_RUNTIME_B64: str = ""  # __EMBED_SKILL_RUNTIME__'
_PACKAGE_META_CACHE: dict[str, Any] = {"sig": None, "version": CURRENT_AGENT_VERSION, "sha256": ""}


def _executor_script_signature() -> tuple[tuple[str, int, int], ...]:
    sig: list[tuple[str, int, int]] = []
    for name in ("vcat_agent.py", "workbuddy_bridge.py", "skill_runtime.py"):
        p = EXECUTOR_DIR / name
        try:
            st = p.stat()
            sig.append((name, int(st.st_mtime_ns), int(st.st_size)))
        except OSError:
            sig.append((name, 0, 0))
    return tuple(sig)


def get_current_agent_package_meta() -> dict[str, str]:
    """Return cached {version, sha256} for the current self-contained agent upgrade script."""
    sig = _executor_script_signature()
    if _PACKAGE_META_CACHE.get("sig") == sig and _PACKAGE_META_CACHE.get("sha256"):
        return {
            "version": CURRENT_AGENT_VERSION,
            "sha256": str(_PACKAGE_META_CACHE["sha256"]),
        }
    try:
        _, digest = read_current_agent_script()
    except Exception:
        digest = ""
    _PACKAGE_META_CACHE["sig"] = sig
    _PACKAGE_META_CACHE["version"] = CURRENT_AGENT_VERSION
    _PACKAGE_META_CACHE["sha256"] = digest
    return {"version": CURRENT_AGENT_VERSION, "sha256": digest}


def read_current_agent_script() -> tuple[bytes, str]:
    """Return a self-contained single-file vcat_agent.py for remote hot-upgrade and its SHA-256.

    Embeds `executor/workbuddy_bridge.py` and `executor/skill_runtime.py` as ASCII base64 so older
    frozen GUI desktop apps that hot-load only `runtime/vcat_agent.py` never fail with ModuleNotFoundError.
    """
    agent_text = _read_executor_asset("vcat_agent.py").decode("utf-8")
    bridge_path = EXECUTOR_DIR / "workbuddy_bridge.py"
    if bridge_path.is_file() and _WORKBUDDY_EMBED_MARKER in agent_text:
        b64_payload = base64.b64encode(bridge_path.read_bytes()).decode("ascii")
        agent_text = agent_text.replace(
            _WORKBUDDY_EMBED_MARKER,
            f'_EMBEDDED_WORKBUDDY_BRIDGE_B64: str = "{b64_payload}"  # __EMBED_WORKBUDDY_BRIDGE__',
            1,
        )
    sr_path = EXECUTOR_DIR / "skill_runtime.py"
    if sr_path.is_file() and _SKILL_RUNTIME_EMBED_MARKER in agent_text:
        sr_b64 = base64.b64encode(sr_path.read_bytes()).decode("ascii")
        agent_text = agent_text.replace(
            _SKILL_RUNTIME_EMBED_MARKER,
            f'_EMBEDDED_SKILL_RUNTIME_B64: str = "{sr_b64}"  # __EMBED_SKILL_RUNTIME__',
            1,
        )
    compile(agent_text, "vcat_agent.py", "exec")
    raw = agent_text.encode("utf-8")
    return raw, hashlib.sha256(raw).hexdigest()


def render_upgrade_script(
    *,
    os_key: str,
    download_url: str,
    server_url: str,
) -> tuple[str, str, str]:
    """Generate a clean in-place upgrade script (preserves node_credentials.json & VCAT_MCP_TOKEN)."""
    if os_key not in SUPPORTED_AGENT_OS:
        raise ValueError(f"不支持的操作系统类型: {os_key}")

    if os_key == "windows_x64":
        q_url = download_url.replace("'", "''")
        script = f"""$ErrorActionPreference = "Stop"
$BaseDir = if ($env:VCAT_STATE_DIR) {{ $env:VCAT_STATE_DIR }} else {{ Join-Path $env:USERPROFILE ".acquisition-vcat-agent" }}
$AppDir = if ($env:ACQ_VCAT_AGENT_HOME) {{ $env:ACQ_VCAT_AGENT_HOME }} else {{ Join-Path $BaseDir "app" }}
$TmpPkg = Join-Path $BaseDir "agent-upgrade.zip"
New-Item -ItemType Directory -Force -Path $BaseDir, $AppDir | Out-Null

Write-Host "[1/2] 正在下载新版 Agent (v{CURRENT_AGENT_VERSION})..."
Invoke-WebRequest -Uri '{q_url}' -OutFile $TmpPkg
if (Test-Path (Join-Path $AppDir "vcat_agent.py")) {{
  Copy-Item -Force (Join-Path $AppDir "vcat_agent.py") (Join-Path $AppDir "vcat_agent.py.bak")
}}
Expand-Archive -Path $TmpPkg -DestinationPath $AppDir -Force
Remove-Item -Force $TmpPkg -ErrorAction SilentlyContinue
$PyBin = Join-Path $BaseDir "venv\\Scripts\\python.exe"
if ((Test-Path $PyBin) -and (Test-Path (Join-Path $AppDir "requirements.txt"))) {{
  & $PyBin -m pip install --quiet --disable-pip-version-check -r (Join-Path $AppDir "requirements.txt") 2>$null
}}

Write-Host "[2/2] 保留既有配对凭据与令牌，重启 Agent 守护任务..."
Get-CimInstance Win32_Process -Filter "CommandLine LIKE '%vcat_agent.py%'" | ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }}
Start-ScheduledTask -TaskName "AcquisitionVcatAgent" -ErrorAction SilentlyContinue
Write-Host "Agent 已原地升级至 v{CURRENT_AGENT_VERSION}（无需重新配对，约 3-5 秒后恢复在线）。"
"""
        one_line = (
            "powershell -NoProfile -ExecutionPolicy Bypass -Command "
            "\"$d=Join-Path $env:USERPROFILE '.acquisition-vcat-agent'; $a=Join-Path $d 'app'; "
            "New-Item -ItemType Directory -Force -Path $d,$a|Out-Null; "
            f"Invoke-WebRequest -Uri '{q_url}' -OutFile (Join-Path $d 'upgrade.zip'); "
            "if(Test-Path (Join-Path $a 'vcat_agent.py')){Copy-Item -Force (Join-Path $a 'vcat_agent.py') (Join-Path $a 'vcat_agent.py.bak')}; "
            "Expand-Archive -Force (Join-Path $d 'upgrade.zip') $a; Remove-Item -Force (Join-Path $d 'upgrade.zip'); "
            "Get-CimInstance Win32_Process -Filter \\\"CommandLine LIKE '%vcat_agent.py%'\\\" | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }; "
            "Start-ScheduledTask -TaskName 'AcquisitionVcatAgent' -ErrorAction SilentlyContinue\""
        )
        return f"upgrade-vcat-agent-{os_key}.ps1", script, one_line

    q_url = shlex.quote(download_url)
    is_macos = os_key in ("macos_arm64", "macos_x64")
    restart_cmd = (
        'launchctl kickstart -k "gui/$(id -u)/com.acquisition.vcat-agent" >/dev/null 2>&1 || pkill -f "vcat_agent.py" || true'
        if is_macos
        else 'systemctl --user restart acquisition-vcat-agent.service >/dev/null 2>&1 || pkill -f "vcat_agent.py" || true'
    )
    script = f"""#!/usr/bin/env bash
set -euo pipefail
BASE_DIR="${{VCAT_STATE_DIR:-$HOME/.acquisition-vcat-agent}}"
APP_DIR="${{ACQ_VCAT_AGENT_HOME:-$BASE_DIR/app}}"
TMP_PKG="$BASE_DIR/agent-upgrade.tar.gz"
mkdir -p "$BASE_DIR" "$APP_DIR"

echo "[1/2] 正在下载新版 Agent (v{CURRENT_AGENT_VERSION})..."
curl -fsSL {q_url} -o "$TMP_PKG"
[ -f "$APP_DIR/vcat_agent.py" ] && cp -f "$APP_DIR/vcat_agent.py" "$APP_DIR/vcat_agent.py.bak"
tar -xzf "$TMP_PKG" -C "$APP_DIR"
rm -f "$TMP_PKG"
chmod +x "$APP_DIR/vcat_agent.py"
if [ -x "$BASE_DIR/venv/bin/python" ] && [ -f "$APP_DIR/requirements.txt" ]; then
  "$BASE_DIR/venv/bin/python" -m pip install --quiet --disable-pip-version-check -r "$APP_DIR/requirements.txt" >/dev/null 2>&1 || true
fi

echo "[2/2] 保留既有配对凭据与令牌，平滑重启 Agent 守护进程..."
{restart_cmd}
echo "Agent 已原地升级至 v{CURRENT_AGENT_VERSION}（无需重新配对，请约 3-5 秒后查看节点状态）。"
"""
    one_line = (
        f"BASE=\"${{VCAT_STATE_DIR:-$HOME/.acquisition-vcat-agent}}\" && mkdir -p \"$BASE/app\" && "
        f"curl -fsSL {q_url} -o \"$BASE/upgrade.tar.gz\" && "
        f"([ -f \"$BASE/app/vcat_agent.py\" ] && cp -f \"$BASE/app/vcat_agent.py\" \"$BASE/app/vcat_agent.py.bak\" || true) && "
        f"tar -xzf \"$BASE/upgrade.tar.gz\" -C \"$BASE/app\" && rm -f \"$BASE/upgrade.tar.gz\" && "
        f"chmod +x \"$BASE/app/vcat_agent.py\" && "
        f"({restart_cmd})"
    )
    return f"upgrade-vcat-agent-{os_key}.sh", script, one_line


def default_agent_download_urls(base_url: str) -> dict[str, str]:
    clean_base = base_url.rstrip("/")
    return {
        os_key: f"{clean_base}/api/ops/agent/package?os={os_key}"
        for os_key in SUPPORTED_AGENT_OS
    }


def _sanitize_shell_value(raw: str, *, label: str) -> str:
    val = (raw or "").strip()
    if any(ch in val for ch in ("\r", "\n", "\x00", "\"", "'", "`", "$", ";", "|", "&")):
        raise ValueError(f"{label}包含不允许的特殊字符")
    return val


def validate_download_urls(raw: Any) -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("各操作系统 Agent 下载地址配置必须是字典")
    cleaned: dict[str, str] = {}
    for key, val in raw.items():
        if key not in SUPPORTED_AGENT_OS:
            raise ValueError(f"不支持的操作系统类型: {key}")
        if val is None:
            cleaned[key] = ""
            continue
        if not isinstance(val, str):
            raise ValueError(f"下载地址必须是文本: {key}")
        url = val.strip()
        if not url:
            cleaned[key] = ""
            continue
        if len(url) > 1000:
            raise ValueError(f"下载地址长度超过限制: {key}")
        parsed = urlparse(url)
        if (parsed.scheme not in ("http", "https") or not parsed.netloc
                or parsed.username or parsed.password
                or any(ch in url for ch in ("\r", "\n", "\x00", " ", "\t", "\"", "'", "`", "$", ";", "|", "&"))):
            raise ValueError(f"下载地址必须为有效且安全的 HTTP/HTTPS URL: {key}")
        cleaned[key] = url
    return cleaned


def resolve_agent_download_urls(base_url: str, custom_urls: dict[str, Any] | None) -> dict[str, str]:
    defaults = default_agent_download_urls(base_url)
    custom = custom_urls or {}
    resolved: dict[str, str] = {}
    for os_key, default_url in defaults.items():
        val = custom.get(os_key)
        resolved[os_key] = val.strip() if isinstance(val, str) and val.strip() else default_url
    return resolved


def _render_posix_start_sh(is_macos: bool) -> str:
    caffeinate_block = (
        'if command -v caffeinate >/dev/null 2>&1; then\n'
        '  exec caffeinate -is "$PY_BIN" "$APP_DIR/vcat_agent.py" --env-file "$ENV_FILE"\n'
        'fi\n'
        if is_macos
        else ""
    )
    return (
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        'BASE_DIR="${VCAT_STATE_DIR:-$HOME/.acquisition-vcat-agent}"\n'
        'APP_DIR="${ACQ_VCAT_AGENT_HOME:-$BASE_DIR/app}"\n'
        'ENV_FILE="$BASE_DIR/vcat_agent.env"\n'
        'if [ -f "$ENV_FILE" ]; then\n'
        "  set -a\n"
        '  # shellcheck disable=SC1090\n'
        '  source "$ENV_FILE"\n'
        "  set +a\n"
        "fi\n"
        'export VCAT_STATE_DIR="$BASE_DIR"\n'
        'export ACQ_VCAT_AGENT_HOME="$APP_DIR"\n'
        'export ACQ_VCAT_AGENT_BIN="$BASE_DIR/start-agent.sh"\n'
        'PY_BIN="${ACQ_VCAT_AGENT_PYTHON:-$BASE_DIR/venv/bin/python}"\n'
        'if [ ! -x "$PY_BIN" ]; then\n'
        '  PY_BIN="$(command -v python3)"\n'
        "fi\n"
        'export ACQ_VCAT_AGENT_PYTHON="$PY_BIN"\n'
        + caffeinate_block
        + 'exec "$PY_BIN" "$APP_DIR/vcat_agent.py" --env-file "$ENV_FILE"\n'
    )


def _render_macos_install_daemon_sh() -> str:
    return """#!/usr/bin/env bash
set -euo pipefail
BASE_DIR="${VCAT_STATE_DIR:-$HOME/.acquisition-vcat-agent}"
APP_DIR="${ACQ_VCAT_AGENT_HOME:-$BASE_DIR/app}"
START_BIN="$BASE_DIR/start-agent.sh"
PY_BIN="${ACQ_VCAT_AGENT_PYTHON:-$BASE_DIR/venv/bin/python}"
ENV_FILE="$BASE_DIR/vcat_agent.env"
LOG_DIR="$BASE_DIR/logs"
PLIST_DIR="$HOME/Library/LaunchAgents"
PLIST_PATH="$PLIST_DIR/com.acquisition.vcat-agent.plist"
mkdir -p "$LOG_DIR" "$PLIST_DIR"
chmod +x "$START_BIN"

SERVER_VAL="${VCAT_SERVER_URL:-}"
if [ -z "$SERVER_VAL" ] && [ -f "$ENV_FILE" ]; then
  SERVER_VAL="$(grep -E '^VCAT_SERVER_URL=' "$ENV_FILE" | head -n1 | cut -d= -f2- || true)"
fi

if [ "${ACQ_SKIP_USER_ENV:-0}" != "1" ]; then
  ZSHRC="$HOME/.zshrc"
  touch "$ZSHRC"
  python3 - "$ZSHRC" "$APP_DIR" "$START_BIN" "$PY_BIN" "$SERVER_VAL" <<'PYEOF'
import pathlib, re, sys
rc = pathlib.Path(sys.argv[1])
app_dir, start_bin, py_bin, srv = sys.argv[2:6]
text = rc.read_text(encoding="utf-8") if rc.exists() else ""
block = "\\n".join([
    "# >>> acquisition-vcat-agent env >>>",
    f'export ACQ_VCAT_AGENT_HOME="{app_dir}"',
    f'export ACQ_VCAT_AGENT_BIN="{start_bin}"',
    f'export ACQ_VCAT_AGENT_PYTHON="{py_bin}"',
    f'export VCAT_SERVER_URL="{srv}"',
    "# <<< acquisition-vcat-agent env <<<",
])
pattern = re.compile(r"# >>> acquisition-vcat-agent env >>>.*?# <<< acquisition-vcat-agent env <<<\\n?", re.S)
text = pattern.sub("", text).rstrip()
text = (text + "\\n\\n" + block + "\\n") if text else (block + "\\n")
rc.write_text(text, encoding="utf-8")
PYEOF
  launchctl setenv ACQ_VCAT_AGENT_HOME "$APP_DIR" >/dev/null 2>&1 || true
  launchctl setenv ACQ_VCAT_AGENT_BIN "$START_BIN" >/dev/null 2>&1 || true
  launchctl setenv ACQ_VCAT_AGENT_PYTHON "$PY_BIN" >/dev/null 2>&1 || true
  [ -n "$SERVER_VAL" ] && launchctl setenv VCAT_SERVER_URL "$SERVER_VAL" >/dev/null 2>&1 || true
fi

cat > "$PLIST_PATH" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.acquisition.vcat-agent</string>
  <key>ProgramArguments</key>
  <array>
    <string>/bin/bash</string>
    <string>$START_BIN</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>ACQ_VCAT_AGENT_HOME</key>
    <string>$APP_DIR</string>
    <key>ACQ_VCAT_AGENT_BIN</key>
    <string>$START_BIN</string>
    <key>ACQ_VCAT_AGENT_PYTHON</key>
    <string>$PY_BIN</string>
    <key>VCAT_STATE_DIR</key>
    <string>$BASE_DIR</string>
    <key>VCAT_SERVER_URL</key>
    <string>$SERVER_VAL</string>
  </dict>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>ThrottleInterval</key>
  <integer>5</integer>
  <key>StandardOutPath</key>
  <string>$LOG_DIR/launchd.stdout.log</string>
  <key>StandardErrorPath</key>
  <string>$LOG_DIR/launchd.stderr.log</string>
</dict>
</plist>
EOF

UID_VAL="$(id -u)"
launchctl bootout "gui/$UID_VAL/com.acquisition.vcat-agent" >/dev/null 2>&1 || true
launchctl bootstrap "gui/$UID_VAL" "$PLIST_PATH"
launchctl kickstart -k "gui/$UID_VAL/com.acquisition.vcat-agent" >/dev/null 2>&1 || true
echo "macOS LaunchAgent 已安装并启动 (KeepAlive=true): $PLIST_PATH"
"""


def _render_linux_install_daemon_sh() -> str:
    return """#!/usr/bin/env bash
set -euo pipefail
BASE_DIR="${VCAT_STATE_DIR:-$HOME/.acquisition-vcat-agent}"
APP_DIR="${ACQ_VCAT_AGENT_HOME:-$BASE_DIR/app}"
START_BIN="$BASE_DIR/start-agent.sh"
PY_BIN="${ACQ_VCAT_AGENT_PYTHON:-$BASE_DIR/venv/bin/python}"
ENV_FILE="$BASE_DIR/vcat_agent.env"
LOG_DIR="$BASE_DIR/logs"
mkdir -p "$LOG_DIR"
chmod +x "$START_BIN"

SERVER_VAL="${VCAT_SERVER_URL:-}"
if [ -z "$SERVER_VAL" ] && [ -f "$ENV_FILE" ]; then
  SERVER_VAL="$(grep -E '^VCAT_SERVER_URL=' "$ENV_FILE" | head -n1 | cut -d= -f2- || true)"
fi

if [ "${ACQ_SKIP_USER_ENV:-0}" != "1" ]; then
  BASHRC="$HOME/.bashrc"
  touch "$BASHRC"
  python3 - "$BASHRC" "$APP_DIR" "$START_BIN" "$PY_BIN" "$SERVER_VAL" <<'PYEOF'
import pathlib, re, sys
rc = pathlib.Path(sys.argv[1])
app_dir, start_bin, py_bin, srv = sys.argv[2:6]
text = rc.read_text(encoding="utf-8") if rc.exists() else ""
block = "\\n".join([
    "# >>> acquisition-vcat-agent env >>>",
    f'export ACQ_VCAT_AGENT_HOME="{app_dir}"',
    f'export ACQ_VCAT_AGENT_BIN="{start_bin}"',
    f'export ACQ_VCAT_AGENT_PYTHON="{py_bin}"',
    f'export VCAT_SERVER_URL="{srv}"',
    "# <<< acquisition-vcat-agent env <<<",
])
pattern = re.compile(r"# >>> acquisition-vcat-agent env >>>.*?# <<< acquisition-vcat-agent env <<<\\n?", re.S)
text = pattern.sub("", text).rstrip()
text = (text + "\\n\\n" + block + "\\n") if text else (block + "\\n")
rc.write_text(text, encoding="utf-8")
PYEOF
fi

if command -v systemctl >/dev/null 2>&1 && systemctl --user status >/dev/null 2>&1; then
  UNIT_DIR="$HOME/.config/systemd/user"
  mkdir -p "$UNIT_DIR"
  cat > "$UNIT_DIR/acquisition-vcat-agent.service" <<EOF
[Unit]
Description=Acquisition Space Xiaovmao Execution Agent
After=network-online.target

[Service]
Type=simple
EnvironmentFile=$ENV_FILE
Environment=ACQ_VCAT_AGENT_HOME=$APP_DIR
Environment=ACQ_VCAT_AGENT_BIN=$START_BIN
Environment=ACQ_VCAT_AGENT_PYTHON=$PY_BIN
ExecStart=/bin/bash $START_BIN
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
EOF
  systemctl --user daemon-reload
  systemctl --user enable --now acquisition-vcat-agent.service
  echo "Linux systemd --user 守护服务已安装并启动"
else
  nohup bash -c 'while true; do "'"$START_BIN"'" >> "'"$LOG_DIR"'/daemon.log" 2>&1; sleep 3; done' >/dev/null 2>&1 &
  echo "已以后台 Watchdog 循环拉起 Agent（日志文件: $LOG_DIR/daemon.log）"
fi
"""


def _render_windows_start_cmd() -> str:
    return """@echo off
setlocal enabledelayedexpansion
if "%VCAT_STATE_DIR%"=="" set "VCAT_STATE_DIR=%USERPROFILE%\\.acquisition-vcat-agent"
if "%ACQ_VCAT_AGENT_HOME%"=="" set "ACQ_VCAT_AGENT_HOME=%VCAT_STATE_DIR%\\app"
set "ACQ_VCAT_AGENT_BIN=%VCAT_STATE_DIR%\\start-agent.cmd"
set "ENV_FILE=%VCAT_STATE_DIR%\\vcat_agent.env"
set "PY_BIN=%ACQ_VCAT_AGENT_PYTHON%"
if "%PY_BIN%"=="" set "PY_BIN=%VCAT_STATE_DIR%\\venv\\Scripts\\python.exe"
if not exist "%PY_BIN%" set "PY_BIN=python"
if not exist "%VCAT_STATE_DIR%\\logs" mkdir "%VCAT_STATE_DIR%\\logs"

:loop
"%PY_BIN%" "%ACQ_VCAT_AGENT_HOME%\\vcat_agent.py" --env-file "%ENV_FILE%" >> "%VCAT_STATE_DIR%\\logs\\console.log" 2>&1
timeout /t 3 /nobreak >nul
goto loop
"""


def _render_windows_install_daemon_ps1() -> str:
    return """$ErrorActionPreference = "Stop"
$BaseDir = if ($env:VCAT_STATE_DIR) { $env:VCAT_STATE_DIR } else { Join-Path $env:USERPROFILE ".acquisition-vcat-agent" }
$AppDir = if ($env:ACQ_VCAT_AGENT_HOME) { $env:ACQ_VCAT_AGENT_HOME } else { Join-Path $BaseDir "app" }
$StartBin = Join-Path $BaseDir "start-agent.cmd"
$PyBin = if ($env:ACQ_VCAT_AGENT_PYTHON) { $env:ACQ_VCAT_AGENT_PYTHON } else { Join-Path $BaseDir "venv\\Scripts\\python.exe" }
$EnvFile = Join-Path $BaseDir "vcat_agent.env"

$ServerUrl = $env:VCAT_SERVER_URL
if (-not $ServerUrl -and (Test-Path $EnvFile)) {
  foreach ($line in Get-Content $EnvFile) {
    if ($line -match "^VCAT_SERVER_URL=(.+)$") { $ServerUrl = $Matches[1].Trim() }
  }
}

if ($env:ACQ_SKIP_USER_ENV -ne "1") {
  [Environment]::SetEnvironmentVariable("ACQ_VCAT_AGENT_HOME", $AppDir, "User")
  [Environment]::SetEnvironmentVariable("ACQ_VCAT_AGENT_BIN", $StartBin, "User")
  [Environment]::SetEnvironmentVariable("ACQ_VCAT_AGENT_PYTHON", $PyBin, "User")
  if ($ServerUrl) {
    [Environment]::SetEnvironmentVariable("VCAT_SERVER_URL", $ServerUrl, "User")
  }
  $ProtoKey = "HKCU:\\Software\\Classes\\acq-vcat-agent"
  New-Item -Path "$ProtoKey\\shell\\open\\command" -Force | Out-Null
  Set-ItemProperty -Path $ProtoKey -Name "(Default)" -Value "URL:Acquisition Vcat Agent"
  Set-ItemProperty -Path $ProtoKey -Name "URL Protocol" -Value ""
  Set-ItemProperty -Path "$ProtoKey\\shell\\open\\command" -Name "(Default)" -Value "`"$StartBin`""
}

$TaskName = "AcquisitionVcatAgent"
$Action = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$StartBin`""
$Trigger = New-ScheduledTaskTrigger -AtLogOn
$Settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Days 0) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -StartWhenAvailable
Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Settings $Settings -Force | Out-Null
Start-ScheduledTask -TaskName $TaskName
Write-Host "Windows 计划任务守护已注册并启动 ($TaskName)，已写入环境变量 ACQ_VCAT_AGENT_BIN=$StartBin"
"""


def _read_executor_asset(filename: str) -> bytes:
    path = EXECUTOR_DIR / filename
    if not path.is_file():
        raise FileNotFoundError(f"缺少执行器资产文件: {filename}")
    return path.read_bytes()


def build_agent_package(os_key: str) -> tuple[str, str, bytes]:
    """Build an archive (.tar.gz or .zip) containing ONLY safe public executor sources + daemon scripts."""
    if os_key not in SUPPORTED_AGENT_OS:
        raise ValueError(f"不支持的操作系统类型: {os_key}")

    files: dict[str, tuple[bytes, int]] = {
        "vcat_agent.py": (_read_executor_asset("vcat_agent.py"), 0o755),
        "workbuddy_bridge.py": (_read_executor_asset("workbuddy_bridge.py"), 0o644),
        "skill_runtime.py": (_read_executor_asset("skill_runtime.py"), 0o644),
        "requirements.txt": (_read_executor_asset("requirements.txt"), 0o644),
        "vcat_agent.env.example": (_read_executor_asset("vcat_agent.env.example"), 0o644),
    }
    if os_key in ("macos_arm64", "macos_x64"):
        files["start-agent.sh"] = (_render_posix_start_sh(is_macos=True).encode("utf-8"), 0o755)
        files["install-daemon.sh"] = (_render_macos_install_daemon_sh().encode("utf-8"), 0o755)
    elif os_key == "linux_x64":
        files["start-agent.sh"] = (_render_posix_start_sh(is_macos=False).encode("utf-8"), 0o755)
        files["install-daemon.sh"] = (_render_linux_install_daemon_sh().encode("utf-8"), 0o755)
    else:
        files["start-agent.cmd"] = (_render_windows_start_cmd().encode("utf-8"), 0o755)
        files["install-daemon.ps1"] = (_render_windows_install_daemon_ps1().encode("utf-8"), 0o644)

    buf = io.BytesIO()
    if os_key == "windows_x64":
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for name, (content, _) in files.items():
                zf.writestr(name, content)
        return f"acquisition-vcat-agent-{os_key}.zip", "application/zip", buf.getvalue()

    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, (content, mode) in files.items():
            info = tarfile.TarInfo(name=name)
            info.size = len(content)
            info.mode = mode
            tf.addfile(info, io.BytesIO(content))
    return f"acquisition-vcat-agent-{os_key}.tar.gz", "application/gzip", buf.getvalue()


def render_install_script(
    *,
    os_key: str,
    download_url: str,
    server_url: str,
    agent_mode: str,
    pair_code: str,
    node_name: str,
    poll_wait: float = 25.0,
) -> tuple[str, str, str]:
    """Return (script_filename, script_content, one_line_command) for one-click install + autostart."""
    if os_key not in SUPPORTED_AGENT_OS:
        raise ValueError(f"不支持的操作系统类型: {os_key}")

    safe_name = _sanitize_shell_value((node_name or "").replace("\r", " ").replace("\n", " ").strip() or f"{agent_mode}-node", label="执行端名称")
    clean_server = _sanitize_shell_value(server_url.rstrip("/"), label="服务端地址")
    download_url = _sanitize_shell_value(download_url, label="下载地址")

    if os_key == "windows_x64":
        q_url = download_url.replace("'", "''")
        q_srv = clean_server.replace("'", "''")
        q_pair = pair_code.replace("'", "''")
        q_name = safe_name.replace("'", "''")
        script = f"""$ErrorActionPreference = "Stop"
$BaseDir = Join-Path $env:USERPROFILE ".acquisition-vcat-agent"
$AppDir = Join-Path $BaseDir "app"
$VenvDir = Join-Path $BaseDir "venv"
$EnvFile = Join-Path $BaseDir "vcat_agent.env"
New-Item -ItemType Directory -Force -Path $BaseDir, $AppDir | Out-Null

$DownloadUrl = '{q_url}'
$ServerUrl = '{q_srv}'
$PairCode = '{q_pair}'
$NodeName = '{q_name}'
$AgentMode = '{agent_mode}'
$PollWait = '{int(poll_wait)}'

$TmpPkg = Join-Path $BaseDir "agent-package.download"
Write-Host "[1/5] 正在下载 Agent 安装包: $DownloadUrl"
Invoke-WebRequest -Uri $DownloadUrl -OutFile $TmpPkg
if ($DownloadUrl -match "\\.tar\\.gz|\\.tgz" -or (Get-Command tar -ErrorAction SilentlyContinue -and $DownloadUrl -notmatch "\\.zip")) {{
  try {{
    Expand-Archive -Path $TmpPkg -DestinationPath $AppDir -Force
  }} catch {{
    tar -xzf $TmpPkg -C $AppDir
  }}
}} else {{
  Expand-Archive -Path $TmpPkg -DestinationPath $AppDir -Force
}}
Remove-Item -Force $TmpPkg -ErrorAction SilentlyContinue

Write-Host "[2/5] 创建 Python 虚拟环境并安装依赖..."
if (-not (Test-Path (Join-Path $VenvDir "Scripts\\python.exe"))) {{
  python -m venv $VenvDir
}}
$PyBin = Join-Path $VenvDir "Scripts\\python.exe"
& $PyBin -m pip install --quiet --upgrade pip
& $PyBin -m pip install --quiet -r (Join-Path $AppDir "requirements.txt")

Write-Host "[3/5] 写入环境变量配置 (vcat_agent.env)..."
$StartBin = Join-Path $BaseDir "start-agent.cmd"
if (Test-Path (Join-Path $AppDir "start-agent.cmd")) {{
  Copy-Item -Force (Join-Path $AppDir "start-agent.cmd") $StartBin
}}
$ExistingToken = ""
if (Test-Path $EnvFile) {{
  foreach ($line in Get-Content $EnvFile) {{
    if ($line -match "^VCAT_MCP_TOKEN=(.+)$") {{ $ExistingToken = $Matches[1].Trim() }}
  }}
}}
if (-not $ExistingToken) {{
  $ExistingToken = Read-Host "请输入本机渠道推广器服务令牌 (VCAT_MCP_TOKEN，可在本地客户端开启服务后复制)"
}}
@"
VCAT_SERVER_URL=$ServerUrl
VCAT_AGENT_MODE=$AgentMode
VCAT_MCP_URL=http://127.0.0.1:3199/mcp
VCAT_MCP_TOKEN=$ExistingToken
VCAT_LOCAL_PORT=18899
VCAT_NODE_NAME=$NodeName
VCAT_POLL_WAIT=$PollWait
VCAT_STATE_DIR=$BaseDir
ACQ_VCAT_AGENT_HOME=$AppDir
ACQ_VCAT_AGENT_BIN=$StartBin
ACQ_VCAT_AGENT_PYTHON=$PyBin
"@ | Set-Content -Path $EnvFile -Encoding UTF8

$env:ACQ_VCAT_AGENT_HOME = $AppDir
$env:ACQ_VCAT_AGENT_BIN = $StartBin
$env:ACQ_VCAT_AGENT_PYTHON = $PyBin
$env:VCAT_SERVER_URL = $ServerUrl

Write-Host "[4/5] 完成一次性配对注册..."
& $PyBin (Join-Path $AppDir "vcat_agent.py") --env-file $EnvFile --mode $AgentMode --server $ServerUrl --pair-token $PairCode --node-name $NodeName --register-only

Write-Host "[5/5] 注册 Windows 常驻守护服务并自动启动..."
& powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $AppDir "install-daemon.ps1")
"""
        one_line = (
            "powershell -NoProfile -ExecutionPolicy Bypass -Command "
            "\"$d=Join-Path $env:USERPROFILE '.acquisition-vcat-agent'; $a=Join-Path $d 'app'; "
            "New-Item -ItemType Directory -Force -Path $d,$a|Out-Null; "
            f"Invoke-WebRequest -Uri '{q_url}' -OutFile (Join-Path $d 'pkg.zip'); "
            "Expand-Archive -Force (Join-Path $d 'pkg.zip') $a; "
            "python -m venv (Join-Path $d 'venv'); "
            "& (Join-Path $d 'venv\\Scripts\\python.exe') -m pip install -q -r (Join-Path $a 'requirements.txt'); "
            "Copy-Item -Force (Join-Path $a 'start-agent.cmd') (Join-Path $d 'start-agent.cmd'); "
            "$tk=Read-Host 'VCAT_MCP_TOKEN'; "
            f"@('VCAT_SERVER_URL={q_srv}','VCAT_AGENT_MODE={agent_mode}','VCAT_MCP_URL=http://127.0.0.1:3199/mcp',('VCAT_MCP_TOKEN='+$tk),'VCAT_NODE_NAME={q_name}','VCAT_POLL_WAIT={int(poll_wait)}') | Set-Content (Join-Path $d 'vcat_agent.env') -Encoding UTF8; "
            f"& (Join-Path $d 'venv\\Scripts\\python.exe') (Join-Path $a 'vcat_agent.py') --env-file (Join-Path $d 'vcat_agent.env') --pair-token '{q_pair}' --node-name '{q_name}' --register-only; "
            "& powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $a 'install-daemon.ps1')\""
        )
        return f"install-vcat-agent-{os_key}.ps1", script, one_line

    q_url = shlex.quote(download_url)
    q_srv = shlex.quote(clean_server)
    q_pair = shlex.quote(pair_code)
    q_name = shlex.quote(safe_name)
    script = f"""#!/usr/bin/env bash
set -euo pipefail
BASE_DIR="${{VCAT_STATE_DIR:-$HOME/.acquisition-vcat-agent}}"
APP_DIR="$BASE_DIR/app"
VENV_DIR="$BASE_DIR/venv"
ENV_FILE="$BASE_DIR/vcat_agent.env"
START_BIN="$BASE_DIR/start-agent.sh"
mkdir -p "$BASE_DIR" "$APP_DIR"

DOWNLOAD_URL={q_url}
SERVER_URL={q_srv}
PAIR_CODE={q_pair}
NODE_NAME={q_name}
AGENT_MODE={shlex.quote(agent_mode)}
POLL_WAIT={int(poll_wait)}

echo "[1/5] 正在下载 Agent 安装包: $DOWNLOAD_URL"
TMP_PKG="$BASE_DIR/agent-package.download"
curl -fsSL "$DOWNLOAD_URL" -o "$TMP_PKG"
if tar -xzf "$TMP_PKG" -C "$APP_DIR" >/dev/null 2>&1; then
  :
elif command -v unzip >/dev/null 2>&1; then
  unzip -qo "$TMP_PKG" -d "$APP_DIR"
else
  python3 -m zipfile -e "$TMP_PKG" "$APP_DIR"
fi
rm -f "$TMP_PKG"

echo "[2/5] 创建 Python 虚拟环境并安装依赖..."
if [ ! -x "$VENV_DIR/bin/python" ]; then
  python3 -m venv "$VENV_DIR"
fi
PY_BIN="$VENV_DIR/bin/python"
"$PY_BIN" -m pip install --quiet -r "$APP_DIR/requirements.txt"

cp -f "$APP_DIR/start-agent.sh" "$START_BIN"
chmod +x "$START_BIN" "$APP_DIR/vcat_agent.py" "$APP_DIR/install-daemon.sh"

echo "[3/5] 写入环境变量与 Agent 路径 ($ENV_FILE)..."
MCP_TOK="${{VCAT_MCP_TOKEN:-}}"
if [ -z "$MCP_TOK" ] && [ -f "$ENV_FILE" ]; then
  MCP_TOK="$(grep -E '^VCAT_MCP_TOKEN=' "$ENV_FILE" | head -n1 | cut -d= -f2- || true)"
fi
if [ -z "$MCP_TOK" ]; then
  read -r -p "请输入本机渠道推广器服务令牌 (VCAT_MCP_TOKEN): " MCP_TOK
fi

cat > "$ENV_FILE" <<EOF
VCAT_SERVER_URL='$clean_server'
VCAT_AGENT_MODE='$agent_mode'
VCAT_MCP_URL='http://127.0.0.1:3199/mcp'
VCAT_MCP_TOKEN=$MCP_TOK
VCAT_LOCAL_PORT=18899
VCAT_NODE_NAME='$safe_name'
VCAT_POLL_WAIT=$POLL_WAIT
VCAT_STATE_DIR=$BASE_DIR
ACQ_VCAT_AGENT_HOME=$APP_DIR
ACQ_VCAT_AGENT_BIN=$START_BIN
ACQ_VCAT_AGENT_PYTHON=$PY_BIN
EOF
chmod 600 "$ENV_FILE"

export VCAT_SERVER_URL="$SERVER_URL"
export ACQ_VCAT_AGENT_HOME="$APP_DIR"
export ACQ_VCAT_AGENT_BIN="$START_BIN"
export ACQ_VCAT_AGENT_PYTHON="$PY_BIN"

echo "[4/5] 执行一次性配对注册并持久化本机环境变量..."
"$PY_BIN" "$APP_DIR/vcat_agent.py" --env-file "$ENV_FILE" --mode "$AGENT_MODE" --server "$SERVER_URL" --pair-token "$PAIR_CODE" --node-name "$NODE_NAME" --register-only

echo "[5/5] 安装 OS 常驻守护并自动启动 Agent..."
bash "$APP_DIR/install-daemon.sh"
"""
    one_line = (
        f"mkdir -p ~/.acquisition-vcat-agent/app && "
        f"curl -fsSL {q_url} -o ~/.acquisition-vcat-agent/pkg.tar.gz && "
        f"tar -xzf ~/.acquisition-vcat-agent/pkg.tar.gz -C ~/.acquisition-vcat-agent/app && "
        f"python3 -m venv ~/.acquisition-vcat-agent/venv && "
        f"~/.acquisition-vcat-agent/venv/bin/python -m pip install -q -r ~/.acquisition-vcat-agent/app/requirements.txt && "
        f"cp ~/.acquisition-vcat-agent/app/start-agent.sh ~/.acquisition-vcat-agent/start-agent.sh && "
        f"chmod +x ~/.acquisition-vcat-agent/start-agent.sh ~/.acquisition-vcat-agent/app/install-daemon.sh && "
        f"ENVF=~/.acquisition-vcat-agent/vcat_agent.env; "
        f"TOK=\"${{VCAT_MCP_TOKEN:-}}\"; [ -z \"$TOK\" ] && [ -f \"$ENVF\" ] && TOK=\"$(grep -E '^VCAT_MCP_TOKEN=' \"$ENVF\" | head -n1 | cut -d= -f2- || true)\"; "
        f"[ -z \"$TOK\" ] && [ -t 0 ] && read -r -p '请输入本机渠道推广器服务令牌 (VCAT_MCP_TOKEN，可直接回车稍后在网页一键补充): ' TOK || true; "
        f"printf 'VCAT_SERVER_URL=%s\\nVCAT_AGENT_MODE=%s\\nVCAT_MCP_URL=http://127.0.0.1:3199/mcp\\nVCAT_MCP_TOKEN=%s\\nVCAT_LOCAL_PORT=18899\\nVCAT_NODE_NAME=%s\\nVCAT_POLL_WAIT=%s\\n' "
        f"{q_srv} {shlex.quote(agent_mode)} \"$TOK\" {q_name} {int(poll_wait)} > \"$ENVF\" && chmod 600 \"$ENVF\" && "
        f"~/.acquisition-vcat-agent/venv/bin/python ~/.acquisition-vcat-agent/app/vcat_agent.py "
        f"--env-file \"$ENVF\" --mode {shlex.quote(agent_mode)} --server {q_srv} --pair-token {q_pair} --node-name {q_name} --register-only && "
        f"bash ~/.acquisition-vcat-agent/app/install-daemon.sh"
    )
    return f"install-vcat-agent-{os_key}.sh", script, one_line


def _probe_port_open(port: int = 18899, timeout: float = 0.4) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


def try_start_local_agent(state_dir: Path | None = None) -> dict[str, Any]:
    """Attempt to start an already-installed local agent via environment variables or standard path."""
    base_dir = Path(
        state_dir
        or os.environ.get("VCAT_STATE_DIR")
        or (Path.home() / ".acquisition-vcat-agent")
    ).expanduser()
    bin_env = (os.environ.get("ACQ_VCAT_AGENT_BIN") or "").strip()
    is_win = platform.system().lower().startswith("win")
    default_bin = base_dir / ("start-agent.cmd" if is_win else "start-agent.sh")
    launch_bin = Path(bin_env).expanduser() if bin_env else default_bin
    creds_path = base_dir / "node_credentials.json"

    if _probe_port_open(18899):
        return {
            "ok": True,
            "status": "already_running",
            "message": "本机 Agent 健康端口 (127.0.0.1:18899) 已在运行中",
            "agent_bin": str(launch_bin),
            "protocol_url": f"{DEFAULT_PROTOCOL_SCHEME}://start",
        }

    if not launch_bin.is_file() or not creds_path.is_file():
        return {
            "ok": False,
            "status": "not_installed",
            "message": "当前机器尚未检测到已安装并配对的 Agent（请先运行「一键下载部署并自动启动」脚本）",
            "agent_bin": str(launch_bin),
            "protocol_url": f"{DEFAULT_PROTOCOL_SCHEME}://start",
        }

    logs_dir = base_dir / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_handle = open(logs_dir / "local-start.log", "ab")
    try:
        if is_win:
            subprocess.Popen(
                ["cmd.exe", "/c", str(launch_bin)],
                stdout=log_handle,
                stderr=log_handle,
                creationflags=getattr(subprocess, "DETACHED_PROCESS", 0)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
            )
        else:
            subprocess.Popen(
                ["/bin/bash", str(launch_bin)],
                stdout=log_handle,
                stderr=log_handle,
                start_new_session=True,
            )
    finally:
        log_handle.close()

    return {
        "ok": True,
        "status": "started",
        "message": f"已通过环境变量入口拉起本机 Agent: {launch_bin}",
        "agent_bin": str(launch_bin),
        "protocol_url": f"{DEFAULT_PROTOCOL_SCHEME}://start",
    }
