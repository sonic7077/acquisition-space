"""Agent packaging, one-click installer script generation, OS env persistence helpers, and local start."""
from __future__ import annotations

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
CURRENT_AGENT_VERSION = "2.1.0"
CPOLAR_VERSION = "3.3.12"
CPOLAR_DOWNLOAD_URLS: dict[str, str] = {
    "macos_arm64": f"https://www.cpolar.com/static/downloads/releases/{CPOLAR_VERSION}/cpolar-stable-darwin-arm64.zip",
    "macos_x64": f"https://www.cpolar.com/static/downloads/releases/{CPOLAR_VERSION}/cpolar-stable-darwin-amd64.zip",
    "windows_x64": f"https://www.cpolar.com/static/downloads/releases/{CPOLAR_VERSION}/cpolar-stable-windows-amd64.zip",
    "linux_x64": f"https://www.cpolar.com/static/downloads/releases/{CPOLAR_VERSION}/cpolar-stable-linux-amd64.zip",
}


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


def read_current_agent_script() -> tuple[bytes, str]:
    raw = _read_executor_asset("vcat_agent.py")
    return raw, hashlib.sha256(raw).hexdigest()


def render_upgrade_script(
    *,
    os_key: str,
    download_url: str,
    server_url: str,
    install_cpolar: bool = True,
) -> tuple[str, str, str]:
    """Generate an in-place upgrade script for legacy Agents (preserves node_credentials.json & VCAT_MCP_TOKEN)."""
    if os_key not in SUPPORTED_AGENT_OS:
        raise ValueError(f"不支持的操作系统类型: {os_key}")
    clean_server = server_url.rstrip("/")
    cpolar_url = CPOLAR_DOWNLOAD_URLS.get(os_key, "")

    if os_key == "windows_x64":
        q_url = download_url.replace("'", "''")
        q_cp_url = cpolar_url.replace("'", "''")
        cp_block = (
            f"""
Write-Host "[2.5/3] 检查并补装 cpolar 内网穿透绿色客户端 ({CPOLAR_VERSION})..."
$BinDir = Join-Path $BaseDir "bin"
New-Item -ItemType Directory -Force -Path $BinDir | Out-Null
if (-not (Test-Path (Join-Path $BinDir "cpolar.exe")) -and -not (Get-Command cpolar -ErrorAction SilentlyContinue)) {{
  try {{
    $TmpCp = Join-Path $BaseDir "cpolar.zip"
    Invoke-WebRequest -Uri '{q_cp_url}' -OutFile $TmpCp
    Expand-Archive -Path $TmpCp -DestinationPath $BinDir -Force
    Remove-Item -Force $TmpCp -ErrorAction SilentlyContinue
    Write-Host "已安装 cpolar 至 $BinDir\\cpolar.exe"
  }} catch {{
    Write-Warning "cpolar 自动下载失败（不影响 Agent 升级，可稍后在网页公网地址弹窗重试）: $_"
  }}
}}
"""
            if install_cpolar and cpolar_url
            else ""
        )
        cp_one_line = (
            f"$bd=Join-Path $d 'bin'; New-Item -ItemType Directory -Force -Path $bd|Out-Null; "
            f"if(-not (Test-Path (Join-Path $bd 'cpolar.exe'))){{ try{{ Invoke-WebRequest -Uri '{q_cp_url}' -OutFile (Join-Path $d 'cp.zip'); Expand-Archive -Force (Join-Path $d 'cp.zip') $bd; Remove-Item -Force (Join-Path $d 'cp.zip') }}catch{{}} }}; "
            if install_cpolar and cpolar_url
            else ""
        )
        script = f"""$ErrorActionPreference = "Stop"
$BaseDir = if ($env:VCAT_STATE_DIR) {{ $env:VCAT_STATE_DIR }} else {{ Join-Path $env:USERPROFILE ".acquisition-vcat-agent" }}
$AppDir = if ($env:ACQ_VCAT_AGENT_HOME) {{ $env:ACQ_VCAT_AGENT_HOME }} else {{ Join-Path $BaseDir "app" }}
$EnvFile = Join-Path $BaseDir "vcat_agent.env"
$TmpPkg = Join-Path $BaseDir "agent-upgrade.zip"

Write-Host "[1/3] 正在下载新版 Agent ({CURRENT_AGENT_VERSION})..."
Invoke-WebRequest -Uri '{q_url}' -OutFile $TmpPkg
if (Test-Path (Join-Path $AppDir "vcat_agent.py")) {{
  Copy-Item -Force (Join-Path $AppDir "vcat_agent.py") (Join-Path $AppDir "vcat_agent.py.bak")
}}
Expand-Archive -Path $TmpPkg -DestinationPath $AppDir -Force
Remove-Item -Force $TmpPkg -ErrorAction SilentlyContinue

Write-Host "[2/3] 保留既有凭据与令牌，补齐直传配置..."
if (Test-Path $EnvFile) {{
  $content = Get-Content $EnvFile -Raw
  if ($content -notmatch "(?m)^VCAT_UPLOAD_ENABLED=") {{ Add-Content -Path $EnvFile -Value "VCAT_UPLOAD_ENABLED=1" }}
  if ($content -notmatch "(?m)^VCAT_UPLOAD_PORT=") {{ Add-Content -Path $EnvFile -Value "VCAT_UPLOAD_PORT=18900" }}
}}
{cp_block}
Write-Host "[3/3] 重启 Agent 守护任务..."
Get-CimInstance Win32_Process -Filter "CommandLine LIKE '%vcat_agent.py%'" | ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }}
Start-ScheduledTask -TaskName "AcquisitionVcatAgent" -ErrorAction SilentlyContinue
Write-Host "Agent 已完成原地升级 ({CURRENT_AGENT_VERSION})，保留原配对凭据与令牌。"
"""
        one_line = (
            "powershell -NoProfile -ExecutionPolicy Bypass -Command "
            "\"$d=Join-Path $env:USERPROFILE '.acquisition-vcat-agent'; $a=Join-Path $d 'app'; "
            f"Invoke-WebRequest -Uri '{q_url}' -OutFile (Join-Path $d 'upgrade.zip'); "
            "Expand-Archive -Force (Join-Path $d 'upgrade.zip') $a; Remove-Item -Force (Join-Path $d 'upgrade.zip'); "
            "$e=Join-Path $d 'vcat_agent.env'; if(Test-Path $e){ $c=Get-Content $e -Raw; if($c -notmatch 'VCAT_UPLOAD_ENABLED='){Add-Content $e 'VCAT_UPLOAD_ENABLED=1'}; if($c -notmatch 'VCAT_UPLOAD_PORT='){Add-Content $e 'VCAT_UPLOAD_PORT=18900'} }; "
            f"{cp_one_line}"
            "Get-CimInstance Win32_Process -Filter \\\"CommandLine LIKE '%vcat_agent.py%'\\\" | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }; "
            "Start-ScheduledTask -TaskName 'AcquisitionVcatAgent' -ErrorAction SilentlyContinue\""
        )
        return f"upgrade-vcat-agent-{os_key}.ps1", script, one_line

    q_url = shlex.quote(download_url)
    q_cp_url = shlex.quote(cpolar_url)
    is_macos = os_key in ("macos_arm64", "macos_x64")
    restart_cmd = (
        'launchctl kickstart -k "gui/$(id -u)/com.acquisition.vcat-agent" >/dev/null 2>&1 || pkill -f "vcat_agent.py" || true'
        if is_macos
        else 'systemctl --user restart acquisition-vcat-agent.service >/dev/null 2>&1 || pkill -f "vcat_agent.py" || true'
    )
    cp_posix_block = (
        f"""
echo "[2.5/3] 检查并补装 cpolar 内网穿透绿色客户端 ({CPOLAR_VERSION})..."
BIN_DIR="$BASE_DIR/bin"
mkdir -p "$BIN_DIR"
if [ ! -x "$BIN_DIR/cpolar" ] && ! command -v cpolar >/dev/null 2>&1; then
  TMP_CP="$BASE_DIR/cpolar.zip"
  if curl -fsSL {q_cp_url} -o "$TMP_CP"; then
    (unzip -qo "$TMP_CP" -d "$BIN_DIR" 2>/dev/null || python3 -m zipfile -e "$TMP_CP" "$BIN_DIR") && chmod +x "$BIN_DIR/cpolar" || true
    rm -f "$TMP_CP"
    echo "已安装 cpolar 至 $BIN_DIR/cpolar"
  else
    rm -f "$TMP_CP"
    echo "提示：cpolar 自动下载失败（不影响 Agent 升级，可稍后在网页「公网地址」弹窗一键补装）"
  fi
fi
"""
        if install_cpolar and cpolar_url
        else ""
    )
    cp_posix_one_line = (
        f"(mkdir -p \"$BASE/bin\" && ([ -x \"$BASE/bin/cpolar\" ] || command -v cpolar >/dev/null 2>&1 || "
        f"(curl -fsSL {q_cp_url} -o \"$BASE/cpolar.zip\" && (unzip -qo \"$BASE/cpolar.zip\" -d \"$BASE/bin\" 2>/dev/null || python3 -m zipfile -e \"$BASE/cpolar.zip\" \"$BASE/bin\") && chmod +x \"$BASE/bin/cpolar\" && rm -f \"$BASE/cpolar.zip\") || true)) && "
        if install_cpolar and cpolar_url
        else ""
    )
    script = f"""#!/usr/bin/env bash
set -euo pipefail
BASE_DIR="${{VCAT_STATE_DIR:-$HOME/.acquisition-vcat-agent}}"
APP_DIR="${{ACQ_VCAT_AGENT_HOME:-$BASE_DIR/app}}"
ENV_FILE="$BASE_DIR/vcat_agent.env"
TMP_PKG="$BASE_DIR/agent-upgrade.tar.gz"
mkdir -p "$BASE_DIR" "$APP_DIR"

echo "[1/3] 正在下载新版 Agent ({CURRENT_AGENT_VERSION})..."
curl -fsSL {q_url} -o "$TMP_PKG"
[ -f "$APP_DIR/vcat_agent.py" ] && cp -f "$APP_DIR/vcat_agent.py" "$APP_DIR/vcat_agent.py.bak"
tar -xzf "$TMP_PKG" -C "$APP_DIR"
rm -f "$TMP_PKG"
chmod +x "$APP_DIR/vcat_agent.py"

echo "[2/3] 保留既有凭据与令牌，补齐直传配置..."
if [ -f "$ENV_FILE" ]; then
  grep -qE '^VCAT_UPLOAD_ENABLED=' "$ENV_FILE" || echo "VCAT_UPLOAD_ENABLED=1" >> "$ENV_FILE"
  grep -qE '^VCAT_UPLOAD_PORT=' "$ENV_FILE" || echo "VCAT_UPLOAD_PORT=18900" >> "$ENV_FILE"
fi
{cp_posix_block}
echo "[3/3] 平滑重启 Agent 守护进程..."
{restart_cmd}
echo "Agent 已原地升级至 {CURRENT_AGENT_VERSION}（无需重新配对，请约 3-5 秒后查看节点状态）。"
"""
    one_line = (
        f"BASE=\"${{VCAT_STATE_DIR:-$HOME/.acquisition-vcat-agent}}\" && "
        f"curl -fsSL {q_url} -o \"$BASE/upgrade.tar.gz\" && "
        f"[ -f \"$BASE/app/vcat_agent.py\" ] && cp -f \"$BASE/app/vcat_agent.py\" \"$BASE/app/vcat_agent.py.bak\" || true; "
        f"tar -xzf \"$BASE/upgrade.tar.gz\" -C \"$BASE/app\" && rm -f \"$BASE/upgrade.tar.gz\" && "
        f"chmod +x \"$BASE/app/vcat_agent.py\" && "
        f"(grep -qE '^VCAT_UPLOAD_ENABLED=' \"$BASE/vcat_agent.env\" || echo 'VCAT_UPLOAD_ENABLED=1' >> \"$BASE/vcat_agent.env\") && "
        f"(grep -qE '^VCAT_UPLOAD_PORT=' \"$BASE/vcat_agent.env\" || echo 'VCAT_UPLOAD_PORT=18900' >> \"$BASE/vcat_agent.env\") && "
        f"{cp_posix_one_line}"
        f"({restart_cmd})"
    )
    return f"upgrade-vcat-agent-{os_key}.sh", script, one_line


def default_agent_download_urls(base_url: str) -> dict[str, str]:
    clean_base = base_url.rstrip("/")
    return {
        os_key: f"{clean_base}/api/ops/agent/package?os={os_key}"
        for os_key in SUPPORTED_AGENT_OS
    }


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
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError(f"下载地址必须为有效 HTTP/HTTPS URL: {key}")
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
    advertise_urls: list[str] | None = None,
    install_cpolar: bool = True,
    cpolar_authtoken: str = "",
    cpolar_subdomain: str = "",
    cpolar_region: str = "",
) -> tuple[str, str, str]:
    """Return (script_filename, script_content, one_line_command) for one-click install + autostart."""
    if os_key not in SUPPORTED_AGENT_OS:
        raise ValueError(f"不支持的操作系统类型: {os_key}")

    safe_name = node_name.strip() or f"{agent_mode}-node"
    clean_server = server_url.rstrip("/")
    clean_adv = ",".join(u.strip() for u in (advertise_urls or []) if u and u.strip())
    clean_cp_tok = (cpolar_authtoken or "").strip()
    clean_cp_sub = (cpolar_subdomain or "").strip()
    clean_cp_reg = (cpolar_region or "").strip().lower()
    cpolar_url = CPOLAR_DOWNLOAD_URLS.get(os_key, "")

    if os_key == "windows_x64":
        q_url = download_url.replace("'", "''")
        q_srv = clean_server.replace("'", "''")
        q_pair = pair_code.replace("'", "''")
        q_name = safe_name.replace("'", "''")
        q_adv = clean_adv.replace("'", "''")
        q_cp_url = cpolar_url.replace("'", "''")
        q_cp_tok = clean_cp_tok.replace("'", "''")
        q_cp_sub = clean_cp_sub.replace("'", "''")
        q_cp_reg = clean_cp_reg.replace("'", "''")
        cp_win_install = (
            f"""
Write-Host "[2.5/5] 安装 cpolar 内网穿透绿色客户端 ({CPOLAR_VERSION})..."
$BinDir = Join-Path $BaseDir "bin"
New-Item -ItemType Directory -Force -Path $BinDir | Out-Null
if (-not (Test-Path (Join-Path $BinDir "cpolar.exe")) -and -not (Get-Command cpolar -ErrorAction SilentlyContinue)) {{
  try {{
    $TmpCp = Join-Path $BaseDir "cpolar.zip"
    Invoke-WebRequest -Uri '{q_cp_url}' -OutFile $TmpCp
    Expand-Archive -Path $TmpCp -DestinationPath $BinDir -Force
    Remove-Item -Force $TmpCp -ErrorAction SilentlyContinue
  }} catch {{
    Write-Warning "cpolar 自动下载失败（不影响 Agent 启动，后续可在节点面板补装）: $_"
  }}
}}
"""
            if install_cpolar and cpolar_url
            else ""
        )
        cp_win_one_line = (
            f"$bd=Join-Path $d 'bin'; New-Item -ItemType Directory -Force -Path $bd|Out-Null; "
            f"if(-not (Test-Path (Join-Path $bd 'cpolar.exe'))){{ try{{ Invoke-WebRequest -Uri '{q_cp_url}' -OutFile (Join-Path $d 'cp.zip'); Expand-Archive -Force (Join-Path $d 'cp.zip') $bd; Remove-Item -Force (Join-Path $d 'cp.zip') }}catch{{}} }}; "
            if install_cpolar and cpolar_url
            else ""
        )
        extra_one_line_env = ""
        if clean_adv:
            extra_one_line_env += f",'VCAT_UPLOAD_ADVERTISE_URLS={q_adv}'"
        if clean_cp_tok:
            extra_one_line_env += f",'VCAT_CPOLAR_ENABLED=1','VCAT_CPOLAR_AUTHTOKEN={q_cp_tok}'"
        if clean_cp_sub:
            extra_one_line_env += f",'VCAT_CPOLAR_SUBDOMAIN={q_cp_sub}'"
        if clean_cp_reg:
            extra_one_line_env += f",'VCAT_CPOLAR_REGION={q_cp_reg}'"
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
$DefaultAdvertiseUrls = '{q_adv}'
$DefaultCpolarToken = '{q_cp_tok}'
$DefaultCpolarSubdomain = '{q_cp_sub}'
$DefaultCpolarRegion = '{q_cp_reg}'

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
{cp_win_install}
Write-Host "[3/5] 写入环境变量配置 (vcat_agent.env)..."
$StartBin = Join-Path $BaseDir "start-agent.cmd"
if (Test-Path (Join-Path $AppDir "start-agent.cmd")) {{
  Copy-Item -Force (Join-Path $AppDir "start-agent.cmd") $StartBin
}}
$ExistingToken = ""
$ExistingAdv = ""
$ExistingLanZone = ""
$ExistingCpolarApi = ""
$ExistingCpolarEnabled = ""
$ExistingCpolarToken = ""
$ExistingCpolarSub = ""
$ExistingCpolarReg = ""
$ExistingAssetDir = ""
if (Test-Path $EnvFile) {{
  foreach ($line in Get-Content $EnvFile) {{
    if ($line -match "^VCAT_MCP_TOKEN=(.+)$") {{ $ExistingToken = $Matches[1].Trim() }}
    if ($line -match "^VCAT_UPLOAD_ADVERTISE_URLS=(.*)$") {{ $ExistingAdv = $Matches[1].Trim() }}
    if ($line -match "^VCAT_LAN_ZONE=(.*)$") {{ $ExistingLanZone = $Matches[1].Trim() }}
    if ($line -match "^VCAT_CPOLAR_API_URL=(.*)$") {{ $ExistingCpolarApi = $Matches[1].Trim() }}
    if ($line -match "^VCAT_CPOLAR_ENABLED=(.*)$") {{ $ExistingCpolarEnabled = $Matches[1].Trim() }}
    if ($line -match "^VCAT_CPOLAR_AUTHTOKEN=(.*)$") {{ $ExistingCpolarToken = $Matches[1].Trim() }}
    if ($line -match "^VCAT_CPOLAR_SUBDOMAIN=(.*)$") {{ $ExistingCpolarSub = $Matches[1].Trim() }}
    if ($line -match "^VCAT_CPOLAR_REGION=(.*)$") {{ $ExistingCpolarReg = $Matches[1].Trim() }}
    if ($line -match "^VCAT_ASSET_STORAGE_DIR=(.*)$") {{ $ExistingAssetDir = $Matches[1].Trim() }}
  }}
}}
$FinalAdv = if ($DefaultAdvertiseUrls) {{ $DefaultAdvertiseUrls }} else {{ $ExistingAdv }}
$FinalCpolarToken = if ($DefaultCpolarToken) {{ $DefaultCpolarToken }} else {{ $ExistingCpolarToken }}
$FinalCpolarSub = if ($DefaultCpolarSubdomain) {{ $DefaultCpolarSubdomain }} else {{ $ExistingCpolarSub }}
$FinalCpolarReg = if ($DefaultCpolarRegion) {{ $DefaultCpolarRegion }} else {{ $ExistingCpolarReg }}
$FinalCpolarEnabled = if ($DefaultCpolarToken) {{ "1" }} else {{ $ExistingCpolarEnabled }}
if (-not $ExistingToken) {{
  $ExistingToken = Read-Host "请输入本机渠道推广器服务令牌 (VCAT_MCP_TOKEN，可在本地客户端开启服务后复制)"
}}
$EnvLines = @(
  "VCAT_SERVER_URL=$ServerUrl",
  "VCAT_AGENT_MODE=$AgentMode",
  "VCAT_MCP_URL=http://127.0.0.1:3199/mcp",
  "VCAT_MCP_TOKEN=$ExistingToken",
  "VCAT_NODE_NAME=$NodeName",
  "VCAT_POLL_WAIT=$PollWait",
  "VCAT_UPLOAD_ENABLED=1",
  "VCAT_UPLOAD_PORT=18900",
  "VCAT_STATE_DIR=$BaseDir",
  "ACQ_VCAT_AGENT_HOME=$AppDir",
  "ACQ_VCAT_AGENT_BIN=$StartBin",
  "ACQ_VCAT_AGENT_PYTHON=$PyBin"
)
if ($FinalAdv) {{ $EnvLines += "VCAT_UPLOAD_ADVERTISE_URLS=$FinalAdv" }}
if ($ExistingLanZone) {{ $EnvLines += "VCAT_LAN_ZONE=$ExistingLanZone" }}
if ($ExistingCpolarApi) {{ $EnvLines += "VCAT_CPOLAR_API_URL=$ExistingCpolarApi" }}
if ($FinalCpolarEnabled) {{ $EnvLines += "VCAT_CPOLAR_ENABLED=$FinalCpolarEnabled" }}
if ($FinalCpolarToken) {{ $EnvLines += "VCAT_CPOLAR_AUTHTOKEN=$FinalCpolarToken" }}
if ($FinalCpolarSub) {{ $EnvLines += "VCAT_CPOLAR_SUBDOMAIN=$FinalCpolarSub" }}
if ($FinalCpolarReg) {{ $EnvLines += "VCAT_CPOLAR_REGION=$FinalCpolarReg" }}
if ($ExistingAssetDir) {{ $EnvLines += "VCAT_ASSET_STORAGE_DIR=$ExistingAssetDir" }}
$EnvLines | Set-Content -Path $EnvFile -Encoding UTF8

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
            f"{cp_win_one_line}"
            "python -m venv (Join-Path $d 'venv'); "
            "& (Join-Path $d 'venv\\Scripts\\python.exe') -m pip install -q -r (Join-Path $a 'requirements.txt'); "
            "Copy-Item -Force (Join-Path $a 'start-agent.cmd') (Join-Path $d 'start-agent.cmd'); "
            "$tk=Read-Host 'VCAT_MCP_TOKEN'; "
            f"@('VCAT_SERVER_URL={q_srv}','VCAT_AGENT_MODE={agent_mode}','VCAT_MCP_URL=http://127.0.0.1:3199/mcp',('VCAT_MCP_TOKEN='+$tk),'VCAT_NODE_NAME={q_name}','VCAT_POLL_WAIT={int(poll_wait)}'{extra_one_line_env}) | Set-Content (Join-Path $d 'vcat_agent.env') -Encoding UTF8; "
            f"& (Join-Path $d 'venv\\Scripts\\python.exe') (Join-Path $a 'vcat_agent.py') --env-file (Join-Path $d 'vcat_agent.env') --pair-token '{q_pair}' --node-name '{q_name}' --register-only; "
            "& powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $a 'install-daemon.ps1')\""
        )
        return f"install-vcat-agent-{os_key}.ps1", script, one_line

    q_url = shlex.quote(download_url)
    q_srv = shlex.quote(clean_server)
    q_pair = shlex.quote(pair_code)
    q_name = shlex.quote(safe_name)
    q_adv = shlex.quote(clean_adv)
    q_cp_url = shlex.quote(cpolar_url)
    q_cp_tok = shlex.quote(clean_cp_tok)
    q_cp_sub = shlex.quote(clean_cp_sub)
    q_cp_reg = shlex.quote(clean_cp_reg)
    cp_posix_install = (
        f"""
echo "[2.5/5] 安装 cpolar 内网穿透绿色客户端 ({CPOLAR_VERSION})..."
BIN_DIR="$BASE_DIR/bin"
mkdir -p "$BIN_DIR"
if [ ! -x "$BIN_DIR/cpolar" ] && ! command -v cpolar >/dev/null 2>&1; then
  TMP_CP="$BASE_DIR/cpolar.zip"
  if curl -fsSL {q_cp_url} -o "$TMP_CP"; then
    (unzip -qo "$TMP_CP" -d "$BIN_DIR" 2>/dev/null || python3 -m zipfile -e "$TMP_CP" "$BIN_DIR") && chmod +x "$BIN_DIR/cpolar" || true
    rm -f "$TMP_CP"
  else
    rm -f "$TMP_CP"
    echo "提示：cpolar 自动下载失败（不影响 Agent 启动，可稍后在节点面板「公网地址」补装）"
  fi
fi
"""
        if install_cpolar and cpolar_url
        else ""
    )
    cp_posix_one_line = (
        f"(mkdir -p ~/.acquisition-vcat-agent/bin && ([ -x ~/.acquisition-vcat-agent/bin/cpolar ] || command -v cpolar >/dev/null 2>&1 || "
        f"(curl -fsSL {q_cp_url} -o ~/.acquisition-vcat-agent/cpolar.zip && (unzip -qo ~/.acquisition-vcat-agent/cpolar.zip -d ~/.acquisition-vcat-agent/bin 2>/dev/null || python3 -m zipfile -e ~/.acquisition-vcat-agent/cpolar.zip ~/.acquisition-vcat-agent/bin) && chmod +x ~/.acquisition-vcat-agent/bin/cpolar && rm -f ~/.acquisition-vcat-agent/cpolar.zip) || true)) && "
        if install_cpolar and cpolar_url
        else ""
    )
    extra_posix_env = ""
    if clean_adv:
        extra_posix_env += f"VCAT_UPLOAD_ADVERTISE_URLS={q_adv} "
    if clean_cp_tok:
        extra_posix_env += f"VCAT_CPOLAR_ENABLED=1 VCAT_CPOLAR_AUTHTOKEN={q_cp_tok} "
    if clean_cp_sub:
        extra_posix_env += f"VCAT_CPOLAR_SUBDOMAIN={q_cp_sub} "
    if clean_cp_reg:
        extra_posix_env += f"VCAT_CPOLAR_REGION={q_cp_reg} "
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
DEFAULT_ADVERTISE_URLS={q_adv}
DEFAULT_CPOLAR_TOKEN={q_cp_tok}
DEFAULT_CPOLAR_SUBDOMAIN={q_cp_sub}
DEFAULT_CPOLAR_REGION={q_cp_reg}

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
{cp_posix_install}
cp -f "$APP_DIR/start-agent.sh" "$START_BIN"
chmod +x "$START_BIN" "$APP_DIR/vcat_agent.py" "$APP_DIR/install-daemon.sh"

echo "[3/5] 写入环境变量与 Agent 路径 ($ENV_FILE)..."
MCP_TOK="${{VCAT_MCP_TOKEN:-}}"
EXISTING_ADV=""
EXISTING_LAN_ZONE=""
EXISTING_CPOLAR_API=""
EXISTING_CPOLAR_ENABLED=""
EXISTING_CPOLAR_TOKEN=""
EXISTING_CPOLAR_SUB=""
EXISTING_CPOLAR_REG=""
EXISTING_ASSET_DIR=""
if [ -f "$ENV_FILE" ]; then
  [ -z "$MCP_TOK" ] && MCP_TOK="$(grep -E '^VCAT_MCP_TOKEN=' "$ENV_FILE" | head -n1 | cut -d= -f2- || true)"
  EXISTING_ADV="$(grep -E '^VCAT_UPLOAD_ADVERTISE_URLS=' "$ENV_FILE" | head -n1 | cut -d= -f2- || true)"
  EXISTING_LAN_ZONE="$(grep -E '^VCAT_LAN_ZONE=' "$ENV_FILE" | head -n1 | cut -d= -f2- || true)"
  EXISTING_CPOLAR_API="$(grep -E '^VCAT_CPOLAR_API_URL=' "$ENV_FILE" | head -n1 | cut -d= -f2- || true)"
  EXISTING_CPOLAR_ENABLED="$(grep -E '^VCAT_CPOLAR_ENABLED=' "$ENV_FILE" | head -n1 | cut -d= -f2- || true)"
  EXISTING_CPOLAR_TOKEN="$(grep -E '^VCAT_CPOLAR_AUTHTOKEN=' "$ENV_FILE" | head -n1 | cut -d= -f2- || true)"
  EXISTING_CPOLAR_SUB="$(grep -E '^VCAT_CPOLAR_SUBDOMAIN=' "$ENV_FILE" | head -n1 | cut -d= -f2- || true)"
  EXISTING_CPOLAR_REG="$(grep -E '^VCAT_CPOLAR_REGION=' "$ENV_FILE" | head -n1 | cut -d= -f2- || true)"
  EXISTING_ASSET_DIR="$(grep -E '^VCAT_ASSET_STORAGE_DIR=' "$ENV_FILE" | head -n1 | cut -d= -f2- || true)"
fi
FINAL_ADV="${{DEFAULT_ADVERTISE_URLS:-$EXISTING_ADV}}"
FINAL_CPOLAR_TOKEN="${{DEFAULT_CPOLAR_TOKEN:-$EXISTING_CPOLAR_TOKEN}}"
FINAL_CPOLAR_SUB="${{DEFAULT_CPOLAR_SUBDOMAIN:-$EXISTING_CPOLAR_SUB}}"
FINAL_CPOLAR_REG="${{DEFAULT_CPOLAR_REGION:-$EXISTING_CPOLAR_REG}}"
if [ -n "$DEFAULT_CPOLAR_TOKEN" ]; then
  FINAL_CPOLAR_ENABLED="1"
else
  FINAL_CPOLAR_ENABLED="$EXISTING_CPOLAR_ENABLED"
fi
if [ -z "$MCP_TOK" ]; then
  read -r -p "请输入本机渠道推广器服务令牌 (VCAT_MCP_TOKEN): " MCP_TOK
fi

cat > "$ENV_FILE" <<EOF
VCAT_SERVER_URL=$SERVER_URL
VCAT_AGENT_MODE=$AGENT_MODE
VCAT_MCP_URL=http://127.0.0.1:3199/mcp
VCAT_MCP_TOKEN=$MCP_TOK
VCAT_NODE_NAME=$NODE_NAME
VCAT_POLL_WAIT=$POLL_WAIT
VCAT_UPLOAD_ENABLED=1
VCAT_UPLOAD_PORT=18900
VCAT_STATE_DIR=$BASE_DIR
ACQ_VCAT_AGENT_HOME=$APP_DIR
ACQ_VCAT_AGENT_BIN=$START_BIN
ACQ_VCAT_AGENT_PYTHON=$PY_BIN
EOF
[ -n "$FINAL_ADV" ] && echo "VCAT_UPLOAD_ADVERTISE_URLS=$FINAL_ADV" >> "$ENV_FILE"
[ -n "$EXISTING_LAN_ZONE" ] && echo "VCAT_LAN_ZONE=$EXISTING_LAN_ZONE" >> "$ENV_FILE"
[ -n "$EXISTING_CPOLAR_API" ] && echo "VCAT_CPOLAR_API_URL=$EXISTING_CPOLAR_API" >> "$ENV_FILE"
[ -n "$FINAL_CPOLAR_ENABLED" ] && echo "VCAT_CPOLAR_ENABLED=$FINAL_CPOLAR_ENABLED" >> "$ENV_FILE"
[ -n "$FINAL_CPOLAR_TOKEN" ] && echo "VCAT_CPOLAR_AUTHTOKEN=$FINAL_CPOLAR_TOKEN" >> "$ENV_FILE"
[ -n "$FINAL_CPOLAR_SUB" ] && echo "VCAT_CPOLAR_SUBDOMAIN=$FINAL_CPOLAR_SUB" >> "$ENV_FILE"
[ -n "$FINAL_CPOLAR_REG" ] && echo "VCAT_CPOLAR_REGION=$FINAL_CPOLAR_REG" >> "$ENV_FILE"
[ -n "$EXISTING_ASSET_DIR" ] && echo "VCAT_ASSET_STORAGE_DIR=$EXISTING_ASSET_DIR" >> "$ENV_FILE"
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
        f"{cp_posix_one_line}"
        f"python3 -m venv ~/.acquisition-vcat-agent/venv && "
        f"~/.acquisition-vcat-agent/venv/bin/python -m pip install -q -r ~/.acquisition-vcat-agent/app/requirements.txt && "
        f"cp ~/.acquisition-vcat-agent/app/start-agent.sh ~/.acquisition-vcat-agent/start-agent.sh && "
        f"chmod +x ~/.acquisition-vcat-agent/start-agent.sh ~/.acquisition-vcat-agent/app/install-daemon.sh && "
        f"VCAT_SERVER_URL={q_srv} VCAT_AGENT_MODE={shlex.quote(agent_mode)} VCAT_NODE_NAME={q_name} VCAT_POLL_WAIT={int(poll_wait)} "
        f"{extra_posix_env}"
        f"~/.acquisition-vcat-agent/venv/bin/python ~/.acquisition-vcat-agent/app/vcat_agent.py "
        f"--mode {shlex.quote(agent_mode)} --server {q_srv} --pair-token {q_pair} --node-name {q_name} --register-only && "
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
