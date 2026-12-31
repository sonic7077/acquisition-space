#!/usr/bin/env bash
set -euo pipefail

# Build fixed macOS graphical installer (.app + .pkg) for AcquisitionAgent.
# - By default performs ad-hoc signing (`codesign --sign -`) so Apple Silicon will not report "damaged".
# - Future upgrade to notarized zero-warning builds only requires exporting:
#     APPLE_DEVELOPER_ID_APP, APPLE_DEVELOPER_ID_INSTALLER, APPLE_NOTARY_PROFILE

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/../.." && pwd)"
EXECUTOR_DIR="$ROOT_DIR/executor"
OUT_DIR="${OUT_DIR:-$ROOT_DIR/.data/agent-installers}"
BUILD_DIR="${BUILD_DIR:-$SCRIPT_DIR/.build-macos}"
VENV_DIR="$BUILD_DIR/venv"

ARCH_RAW="$(uname -m)"
if [ "$ARCH_RAW" = "arm64" ] || [ "$ARCH_RAW" = "aarch64" ]; then
  OS_KEY="macos_arm64"
  PKG_NAME="AcquisitionAgent-macOS-arm64.pkg"
else
  OS_KEY="macos_x64"
  PKG_NAME="AcquisitionAgent-macOS-x64.pkg"
fi

AGENT_VERSION="$(python3 -c "import re, pathlib; t=pathlib.Path('$EXECUTOR_DIR/vcat_agent.py').read_text(encoding='utf-8'); m=re.search(r'^AGENT_VERSION\s*=\s*\"([^\"]+)\"', t, re.M); print(m.group(1) if m else '3.1.0')")"
APP_NAME="获客空间执行端"
BUNDLE_ID="com.acquisition.vcat-agent"

echo "[1/5] 准备独立打包环境 ($OS_KEY, v$AGENT_VERSION)..."
mkdir -p "$BUILD_DIR" "$OUT_DIR"
if [ ! -x "$VENV_DIR/bin/python" ]; then
  if command -v uv >/dev/null 2>&1; then
    uv venv --python 3.12 "$VENV_DIR" >/dev/null 2>&1 || python3 -m venv "$VENV_DIR"
  else
    python3 -m venv "$VENV_DIR"
  fi
fi
PY_BIN="$VENV_DIR/bin/python"
if command -v uv >/dev/null 2>&1; then
  uv pip install --python "$PY_BIN" -q -r "$SCRIPT_DIR/requirements-desktop.txt"
else
  "$PY_BIN" -m pip install -q -r "$SCRIPT_DIR/requirements-desktop.txt"
fi

echo "[2/5] 使用 PyInstaller 构建独立 .app 应用（零外部 Python 依赖）..."
DIST_DIR="$BUILD_DIR/dist"
WORK_DIR="$BUILD_DIR/work"
rm -rf "$DIST_DIR" "$WORK_DIR"
"$PY_BIN" -m PyInstaller \
  --noconfirm \
  --clean \
  --windowed \
  --name "$APP_NAME" \
  --osx-bundle-identifier "$BUNDLE_ID" \
  --paths "$EXECUTOR_DIR" \
  --add-data "$EXECUTOR_DIR/vcat_agent.py:." \
  --add-data "$EXECUTOR_DIR/workbuddy_bridge.py:." \
  --add-data "$EXECUTOR_DIR/skill_runtime.py:." \
  --hidden-import "shell_supervisor" \
  --hidden-import "vcat_agent" \
  --hidden-import "workbuddy_bridge" \
  --hidden-import "skill_runtime" \
  --hidden-import "pystray._darwin" \
  --hidden-import "PIL._tkinter_finder" \
  --distpath "$DIST_DIR" \
  --workpath "$WORK_DIR" \
  --specpath "$BUILD_DIR" \
  "$EXECUTOR_DIR/desktop_app.py"

APP_BUNDLE="$DIST_DIR/$APP_NAME.app"
PLIST_PATH="$APP_BUNDLE/Contents/Info.plist"

echo "[3/5] 注入菜单栏常驻 (LSUIElement) 与 acq-vcat-agent:// URL 协议声明..."
"$PY_BIN" - "$PLIST_PATH" "$AGENT_VERSION" "$BUNDLE_ID" <<'PYEOF'
import plistlib, sys
from pathlib import Path

plist_path = Path(sys.argv[1])
ver, bid = sys.argv[2], sys.argv[3]
with plist_path.open("rb") as fh:
    data = plistlib.load(fh)
data["CFBundleIdentifier"] = bid
data["CFBundleShortVersionString"] = ver
data["CFBundleVersion"] = ver
data["LSUIElement"] = True
data["NSHighResolutionCapable"] = True
data["CFBundleURLTypes"] = [
    {
        "CFBundleTypeRole": "Editor",
        "CFBundleURLName": "Acquisition Space Local Agent Protocol",
        "CFBundleURLSchemes": ["acq-vcat-agent"],
    }
]
with plist_path.open("wb") as fh:
    plistlib.dump(data, fh)
PYEOF

SIGN_IDENTITY="${APPLE_DEVELOPER_ID_APP:--}"
echo "[4/5] 对 .app 执行签名 (identity=$SIGN_IDENTITY)..."
if [ "$SIGN_IDENTITY" = "-" ]; then
  codesign --force --deep --sign - "$APP_BUNDLE"
else
  codesign --force --deep --options runtime --timestamp --sign "$SIGN_IDENTITY" "$APP_BUNDLE"
fi

echo "[5/5] 封装 macOS .pkg 安装包（含旧命令行平滑接管与 LaunchAgent 自启脚本）..."
PKG_ROOT="$BUILD_DIR/pkg_root"
PKG_SCRIPTS="$BUILD_DIR/pkg_scripts"
rm -rf "$PKG_ROOT" "$PKG_SCRIPTS"
mkdir -p "$PKG_ROOT/Applications" "$PKG_SCRIPTS"
cp -R "$APP_BUNDLE" "$PKG_ROOT/Applications/"

cat > "$PKG_SCRIPTS/postinstall" <<'POSTEOF'
#!/usr/bin/env bash
set +e
CONSOLE_USER="$(stat -f "%Su" /dev/console 2>/dev/null || echo "$USER")"
if [ -z "$CONSOLE_USER" ] || [ "$CONSOLE_USER" = "root" ]; then
  CONSOLE_USER="$USER"
fi
USER_HOME="$(dscl . -read "/Users/$CONSOLE_USER" NFSHomeDirectory 2>/dev/null | awk '{print $2}')"
[ -z "$USER_HOME" ] && USER_HOME="$HOME"
USER_UID="$(id -u "$CONSOLE_USER" 2>/dev/null || id -u)"

APP_PATH="/Applications/获客空间执行端.app"
APP_EXEC="$APP_PATH/Contents/MacOS/获客空间执行端"
STATE_DIR="$USER_HOME/.acquisition-vcat-agent"
LOG_DIR="$STATE_DIR/logs"
PLIST_DIR="$USER_HOME/Library/LaunchAgents"
PLIST_PATH="$PLIST_DIR/com.acquisition.vcat-agent.plist"

# 1. Stop legacy main daemon & GUI shell cleanly (preserves profiles/, runtimes/, shared/, node_credentials.json & VCAT_MCP_TOKEN;
#    never indiscriminately kills other custom/isolated developer processes)
launchctl bootout "gui/$USER_UID/com.acquisition.vcat-agent" >/dev/null 2>&1 || true
for k in VCAT_SERVER_URL ACQ_VCAT_AGENT_HOME ACQ_VCAT_AGENT_BIN ACQ_VCAT_AGENT_PYTHON; do
  launchctl asuser "$USER_UID" launchctl unsetenv "$k" >/dev/null 2>&1 || true
done
for rc in "$USER_HOME/.zshrc" "$USER_HOME/.bashrc"; do
  if [ -f "$rc" ] && grep -q ">>> acquisition-vcat-agent env >>>" "$rc" 2>/dev/null; then
    /usr/bin/python3 - "$rc" <<'RC_EOF' >/dev/null 2>&1 || true
import pathlib, re, sys
p = pathlib.Path(sys.argv[1])
txt = p.read_text(encoding="utf-8", errors="ignore")
cleaned = re.sub(r"\n?# >>> acquisition-vcat-agent env >>>.*?# <<< acquisition-vcat-agent env <<<\n?", "\n", txt, flags=re.S).rstrip() + "\n"
if cleaned != txt:
    p.write_text(cleaned, encoding="utf-8")
RC_EOF
  fi
done
pkill -f "/Applications/获客空间执行端.app/Contents/MacOS/获客空间执行端" >/dev/null 2>&1 || true
pkill -f "$STATE_DIR/app/vcat_agent.py" >/dev/null 2>&1 || true
pkill -f "caffeinate.*$STATE_DIR/app/vcat_agent" >/dev/null 2>&1 || true
sleep 1

# Clear legacy single-file hot-upgrade overlay on fresh/overwrite install (preserves profiles, runtimes, credentials & plugins)
rm -rf "$STATE_DIR/runtime" 2>/dev/null || true

mkdir -p "$LOG_DIR" "$PLIST_DIR"
chown -R "$CONSOLE_USER" "$STATE_DIR" "$PLIST_DIR" 2>/dev/null || true

cat > "$PLIST_PATH" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.acquisition.vcat-agent</string>
  <key>ProgramArguments</key>
  <array>
    <string>$APP_EXEC</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>VCAT_STATE_DIR</key>
    <string>$STATE_DIR</string>
    <key>ACQ_VCAT_INSTALL_KIND</key>
    <string>gui_app</string>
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
chown "$CONSOLE_USER" "$PLIST_PATH" 2>/dev/null || true

# 2. Register URL scheme immediately & launch app under desktop session
LSREG="/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"
[ -x "$LSREG" ] && sudo -u "$CONSOLE_USER" "$LSREG" -f "$APP_PATH" >/dev/null 2>&1 || true
launchctl asuser "$USER_UID" launchctl bootstrap "gui/$USER_UID" "$PLIST_PATH" >/dev/null 2>&1 || true
launchctl asuser "$USER_UID" launchctl kickstart -k "gui/$USER_UID/com.acquisition.vcat-agent" >/dev/null 2>&1 || \
  sudo -u "$CONSOLE_USER" open -a "$APP_PATH" >/dev/null 2>&1 || true
exit 0
POSTEOF
chmod +x "$PKG_SCRIPTS/postinstall"

COMPONENT_PKG="$BUILD_DIR/component.pkg"
FINAL_PKG="$OUT_DIR/$PKG_NAME"
rm -f "$COMPONENT_PKG" "$FINAL_PKG"

pkgbuild \
  --root "$PKG_ROOT" \
  --scripts "$PKG_SCRIPTS" \
  --identifier "$BUNDLE_ID" \
  --version "$AGENT_VERSION" \
  --install-location "/" \
  "$COMPONENT_PKG"

if [ -n "${APPLE_DEVELOPER_ID_INSTALLER:-}" ]; then
  productbuild \
    --package "$COMPONENT_PKG" \
    --sign "$APPLE_DEVELOPER_ID_INSTALLER" \
    "$FINAL_PKG"
  if [ -n "${APPLE_NOTARY_PROFILE:-}" ]; then
    xcrun notarytool submit "$FINAL_PKG" --keychain-profile "$APPLE_NOTARY_PROFILE" --wait
    xcrun stapler staple "$FINAL_PKG"
  fi
else
  productbuild --package "$COMPONENT_PKG" "$FINAL_PKG"
fi

"$PY_BIN" - "$OUT_DIR/manifest.json" "$OS_KEY" "$PKG_NAME" "$FINAL_PKG" "$AGENT_VERSION" <<'PYEOF'
import hashlib, json, sys
from pathlib import Path

manifest_path = Path(sys.argv[1])
os_key, filename, pkg_path_str, version = sys.argv[2:6]
pkg_path = Path(pkg_path_str)
sha = hashlib.sha256(pkg_path.read_bytes()).hexdigest()
size = pkg_path.stat().st_size

data = {"version": version, "installers": {}}
if manifest_path.is_file():
    try:
        loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            data.update(loaded)
    except Exception:
        pass
data.setdefault("installers", {})[os_key] = {
    "filename": filename,
    "version": version,
    "size_bytes": size,
    "sha256": sha,
}
manifest_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print(f"构建完成: {pkg_path} ({size} bytes, sha256={sha})")
PYEOF
