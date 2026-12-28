"""Generate downloadable WorkBuddy Skill ZIP and zero-manual one-click installers (macOS/Windows)."""
from __future__ import annotations

import base64
import io
import json
from pathlib import Path
import sys
import zipfile

# Import canonical skill files from executor/workbuddy_bridge.py
_REPO_ROOT = Path(__file__).resolve().parents[3]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
from executor.workbuddy_bridge import (  # noqa: E402
    WORKBUDDY_SKILL_VERSION,
    build_skill_files_dict,
    load_bundled_decrypt_skill_files,
    suggest_default_archive_dir,
)


def build_workbuddy_skill_zip(
    *,
    server_url: str,
    token_prefix: str = '',
    sync_token: str | None = None,
    archive_dir: str = '',
    export_defaults: dict | None = None,
) -> bytes:
    """Build a ready-to-install WorkBuddy Skill ZIP containing BOTH `wechat-4x-decrypt/` and `crm-wechat-sync/` (v2.0)."""
    defaults = export_defaults if isinstance(export_defaults, dict) else {}
    files = build_skill_files_dict(
        server_url=server_url,
        sync_token=sync_token or '',
        token_prefix=token_prefix,
        archive_dir=archive_dir,
        export_defaults=defaults,
    )
    decrypt_files = load_bundled_decrypt_skill_files()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        for rel_path, content in decrypt_files.items():
            zf.writestr(f'wechat-4x-decrypt/{rel_path}', content.encode('utf-8'))
        for rel_path, content in files.items():
            zf.writestr(f'crm-wechat-sync/{rel_path}', content.encode('utf-8'))
        if sync_token:
            cfg_json = json.dumps(
                {
                    'server_url': (server_url or 'http://127.0.0.1:8787').rstrip('/'),
                    'sync_token': sync_token,
                    'archive_dir': archive_dir or suggest_default_archive_dir(),
                    'tags': defaults.get('tags') if isinstance(defaults.get('tags'), list) else [],
                    'time_mode': str(defaults.get('time_mode') or 'recent_days'),
                    'lookback_days': int(defaults.get('lookback_days') or 1),
                    'export_since_date': str(defaults.get('export_since_date') or ''),
                    'auto_push_after_export': bool(defaults.get('auto_push_after_export', False)),
                },
                ensure_ascii=False,
                indent=2,
            ) + '\n'
            zf.writestr('crm-wechat-sync/config.json', cfg_json.encode('utf-8'))
    return buf.getvalue()


def build_oneclick_installer_script(
    os_type: str,
    *,
    server_url: str,
    sync_token: str,
    archive_dir: str = '',
    export_defaults: dict | None = None,
) -> tuple[str, bytes]:
    """Generate a self-extracting one-click installer (.command for macOS or .bat for Windows).

    Customers simply double-click once: no manual unzipping, no renaming config.json, no copy-pasting keys.
    """
    norm_os = 'windows' if str(os_type or '').lower().startswith('win') else 'macos'
    clean_url = (server_url or 'http://127.0.0.1:8787').rstrip('/')
    default_dir = archive_dir.strip() or ('D:\\wx_archive' if norm_os == 'windows' else '~/wx_archive')
    zip_bytes = build_workbuddy_skill_zip(
        server_url=clean_url,
        sync_token=sync_token,
        archive_dir=default_dir,
        export_defaults=export_defaults,
    )
    zip_b64 = base64.b64encode(zip_bytes).decode('ascii')

    if norm_os == 'macos':
        script = f"""#!/usr/bin/env bash
set -euo pipefail
echo "=========================================================="
echo "  获客空间 · WorkBuddy 微信同步技能一键安装器 (v{WORKBUDDY_SKILL_VERSION})"
echo "=========================================================="
echo ""
SKILL_ROOT="$HOME/.workbuddy/skills"
mkdir -p "$SKILL_ROOT"

python3 - <<'PYEOF'
import base64, io, json, os, stat, zipfile
from pathlib import Path

raw = base64.b64decode("{zip_b64}")
skill_root = Path.home() / ".workbuddy" / "skills"
skill_root.mkdir(parents=True, exist_ok=True)
with zipfile.ZipFile(io.BytesIO(raw)) as zf:
    zf.extractall(skill_root)

skill_dir = skill_root / "crm-wechat-sync"
for rel_script in ("scripts/run_crm_export.py", "scripts/sync_to_crm.py", "scripts/crm_mcp_server.py"):
    sp = skill_dir / rel_script
    if sp.is_file():
        os.chmod(sp, os.stat(sp).st_mode | stat.S_IXUSR | stat.S_IXGRP)
decrypt_dir = skill_root / "wechat-4x-decrypt" / "scripts"
if decrypt_dir.is_dir():
    for sp in decrypt_dir.glob("*.py"):
        os.chmod(sp, os.stat(sp).st_mode | stat.S_IXUSR | stat.S_IXGRP)

cfg_path = skill_dir / "config.json"
cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
arch_dir = Path(cfg.get("archive_dir") or "~/wx_archive").expanduser()
arch_dir.mkdir(parents=True, exist_ok=True)
cfg["archive_dir"] = str(arch_dir)
cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\\n", encoding="utf-8")
os.chmod(cfg_path, 0o600)

# Auto-register official WorkBuddy stdio MCP server in ~/.workbuddy/mcp.json
import sys
wb_root = Path.home() / ".workbuddy"
mcp_cfg = wb_root / "mcp.json"
doc = json.loads(mcp_cfg.read_text(encoding="utf-8")) if mcp_cfg.is_file() else {{}}
if not isinstance(doc, dict):
    doc = {{}}
servers = doc.setdefault("mcpServers", {{}})
if isinstance(servers, dict):
    servers["crm-wechat-sync"] = {{
        "type": "stdio",
        "command": sys.executable,
        "args": [str(skill_dir / "scripts" / "crm_mcp_server.py")],
        "disabled": False,
    }}
    mcp_cfg.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\\n", encoding="utf-8")

print("[1/2] 已自动安装技能、写入密钥并注册 WorkBuddy 官方 MCP:", skill_dir)
print("      MCP 配置文件:", mcp_cfg)
print("      默认聊天保存目录:", arch_dir)
PYEOF

echo ""
echo "[2/2] 正在检测与系统服务端的连接与鉴权..."
python3 "$HOME/.workbuddy/skills/crm-wechat-sync/scripts/sync_to_crm.py" --check
echo ""
echo "✅ 全部安装并配置完成！现在可以直接回到 CRM 页面指挥 WorkBuddy 导出与归档。"
echo "按回车键关闭窗口..."
read -r _
"""
        return 'install-workbuddy-crm-sync-macOS.command', script.encode('utf-8')

    # Windows self-extracting .bat (uses built-in PowerShell + System.IO.Compression, works even without Python in PATH!)
    ps_inline = (
        "$ErrorActionPreference='Stop'; "
        "$skillRoot = Join-Path $env:USERPROFILE '.workbuddy\\skills'; "
        "New-Item -ItemType Directory -Force -Path $skillRoot | Out-Null; "
        "$tmpZip = Join-Path $env:TEMP 'crm_wechat_sync_pkg.zip'; "
        f"[IO.File]::WriteAllBytes($tmpZip, [Convert]::FromBase64String('{zip_b64}')); "
        "Expand-Archive -Path $tmpZip -DestinationPath $skillRoot -Force; "
        "Remove-Item $tmpZip -Force; "
        "$cfgPath = Join-Path $skillRoot 'crm-wechat-sync\\config.json'; "
        "$cfg = Get-Content $cfgPath -Raw -Encoding UTF8 | ConvertFrom-Json; "
        "if ($cfg.archive_dir) { New-Item -ItemType Directory -Force -Path $cfg.archive_dir | Out-Null }; "
        "Write-Host '[1/3] 已自动安装 crm-wechat-sync 技能并写入个人同步密钥 ->' (Join-Path $skillRoot 'crm-wechat-sync'); "
        "Write-Host '      默认聊天保存目录 ->' $cfg.archive_dir; "
        "$py = (Get-Command python -ErrorAction SilentlyContinue).Source; "
        "if (-not $py) { $wbPy = Get-ChildItem (Join-Path $env:USERPROFILE '.workbuddy\\binaries\\python') -Filter python.exe -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1; if ($wbPy) { $py = $wbPy.FullName } }; "
        "$mcpScript = Join-Path $skillRoot 'crm-wechat-sync\\scripts\\crm_mcp_server.py'; "
        "$mcpCfgPath = Join-Path $env:USERPROFILE '.workbuddy\\mcp.json'; "
        "if ($py -and (Test-Path $mcpScript)) { "
        "  & $py -c 'import json,pathlib,sys; p=pathlib.Path(sys.argv[1]); d=json.loads(p.read_text(encoding=\"utf-8\")) if p.is_file() else {}; d=d if isinstance(d,dict) else {}; s=d.setdefault(\"mcpServers\",{}); s[\"crm-wechat-sync\"]={\"type\":\"stdio\",\"command\":sys.argv[2],\"args\":[sys.argv[3]],\"disabled\":False}; p.write_text(json.dumps(d,ensure_ascii=False,indent=2)+\"\\n\",encoding=\"utf-8\")' $mcpCfgPath $py $mcpScript; "
        "  Write-Host '      已自动注册 WorkBuddy 官方 MCP ->' $mcpCfgPath "
        "}; "
        "$wxSetup = Join-Path $skillRoot 'wx4-chat-reader\\scripts\\setup_env.py'; "
        "if ($py -and (Test-Path $wxSetup)) { Write-Host '[2/3] 检测到 wx4-chat-reader，正在初始化隔离运行环境...'; & $py $wxSetup } else { Write-Host '[2/3] 跳过 wx4-chat-reader 预检（如尚未安装，请在 WorkBuddy 技能库搜索 wx4-chat-reader 一键启用）' }; "
        "if ($py) { Write-Host '[3/3] 正在检测与系统服务端的连接与密钥...'; & $py (Join-Path $skillRoot 'crm-wechat-sync\\scripts\\sync_to_crm.py') --check } "
    )
    bat = (
        "@echo off\r\n"
        "chcp 65001 >nul\r\n"
        "echo ==========================================================\r\n"
        f"echo   获客空间 - WorkBuddy 微信同步技能一键安装器 (v{WORKBUDDY_SKILL_VERSION})\r\n"
        "echo ==========================================================\r\n"
        "echo.\r\n"
        f'powershell -NoProfile -ExecutionPolicy Bypass -Command "{ps_inline}"\r\n'
        "echo.\r\n"
        "echo 完成！现在可回到 CRM 页面直接选择标签/客户、起始时间与保存目录进行指挥导出。\r\n"
        "pause\r\n"
    )
    return 'install-workbuddy-crm-sync-Windows.bat', bat.encode('utf-8')


def build_workbuddy_bootstrap_python_script(
    *,
    server_url: str,
    sync_token: str,
    archive_dir: str = '',
    export_defaults: dict | None = None,
) -> str:
    """Build a self-contained Python 3 bootstrap script that WorkBuddy can fetch & run in 1 command
    whenever a customer has NOT installed `crm-wechat-sync` v2.0 / `wechat-4x-decrypt` or configured MCP yet.
    """
    clean_url = (server_url or 'http://127.0.0.1:8787').rstrip('/')
    zip_bytes = build_workbuddy_skill_zip(
        server_url=clean_url,
        sync_token=sync_token,
        archive_dir=archive_dir,
        export_defaults=export_defaults,
    )
    zip_b64 = base64.b64encode(zip_bytes).decode('ascii')
    remote_mcp_url = f'{clean_url}/api/crm/mcp'

    return f'''#!/usr/bin/env python3
"""Zero-manual CRM <-> WorkBuddy Bootstrap: installs `wechat-4x-decrypt` + `crm-wechat-sync` + official MCP."""
from __future__ import annotations

import base64
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import zipfile

ZIP_B64 = "{zip_b64}"
SERVER_URL = {json.dumps(clean_url)}
REMOTE_MCP_URL = {json.dumps(remote_mcp_url)}
SYNC_TOKEN = {json.dumps(sync_token)}


def main() -> int:
    wb_root = Path.home() / ".workbuddy"
    skill_root = wb_root / "skills"
    skill_root.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(io.BytesIO(base64.b64decode(ZIP_B64))) as zf:
        zf.extractall(skill_root)

    decrypt_dir = skill_root / "wechat-4x-decrypt"
    crm_dir = skill_root / "crm-wechat-sync"
    for py_file in list(decrypt_dir.rglob("*.py")) + list(crm_dir.rglob("*.py")):
        try:
            os.chmod(py_file, os.stat(py_file).st_mode | stat.S_IXUSR | stat.S_IXGRP)
        except OSError:
            pass

    cfg_path = crm_dir / "config.json"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.is_file() else {{}}
    arch_raw = str(cfg.get("archive_dir") or "").strip()
    if not arch_raw or arch_raw.startswith("<"):
        arch_path = Path("D:/wx_archive") if os.name == "nt" and Path("D:/").exists() else (Path.home() / "wx_archive")
    else:
        arch_path = Path(arch_raw).expanduser()
    try:
        arch_path.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    cfg["server_url"] = SERVER_URL
    cfg["sync_token"] = SYNC_TOKEN
    cfg["archive_dir"] = str(arch_path)
    cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\\n", encoding="utf-8")
    try:
        os.chmod(cfg_path, 0o600)
    except OSError:
        pass

    # Merge official stdio MCP (`crm-wechat-sync`) into ~/.workbuddy/mcp.json without touching existing servers
    mcp_cfg_path = wb_root / "mcp.json"
    doc = {{}}
    if mcp_cfg_path.is_file():
        try:
            parsed = json.loads(mcp_cfg_path.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                doc = parsed
        except Exception:
            doc = {{}}
    servers = doc.get("mcpServers")
    if not isinstance(servers, dict):
        servers = {{}}
        doc["mcpServers"] = servers
    servers["crm-wechat-sync"] = {{
        "type": "stdio",
        "command": sys.executable,
        "args": [str(crm_dir / "scripts" / "crm_mcp_server.py")],
        "disabled": False,
    }}
    mcp_cfg_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\\n", encoding="utf-8")

    # Best-effort install Python deps required by wechat-4x-decrypt export scripts
    missing_pkgs = []
    for mod_name, pkg_name in (("zstandard", "zstandard"), ("Crypto", "pycryptodome"), ("pysilk", "pysilk")):
        try:
            __import__(mod_name)
        except ImportError:
            missing_pkgs.append(pkg_name)
    deps_installed = []
    if missing_pkgs:
        try:
            proc = subprocess.run(
                [sys.executable, "-m", "pip", "install", "--quiet", "--no-cache-dir", *missing_pkgs],
                capture_output=True,
                text=True,
                timeout=120,
            )
            if proc.returncode == 0:
                deps_installed = missing_pkgs
        except Exception:
            pass

    print(json.dumps({{
        "ok": True,
        "wechat_4x_decrypt_dir": str(decrypt_dir),
        "crm_skill_dir": str(crm_dir),
        "crm_skill_version": "{WORKBUDDY_SKILL_VERSION}",
        "archive_dir": str(arch_path),
        "mcp_config_path": str(mcp_cfg_path),
        "deps_installed": deps_installed,
        "message": "已成功安装 crm-wechat-sync v{WORKBUDDY_SKILL_VERSION} 与 wechat-4x-decrypt 技能并注册 WorkBuddy 官方 MCP！现在只需对 WorkBuddy 说一句『使用 crm-wechat-sync 技能执行今天的 CRM 客户微信导出任务』即可。",
    }}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''
