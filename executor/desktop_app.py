#!/usr/bin/env python3
"""Desktop GUI tray/menubar wrapper for the 1:1 local companion agent (Windows & macOS).

Features:
- Runs headless/tray without a console window on Windows and as a menubar LSUIElement app on macOS.
- Handles `acq-vcat-agent://` deep links via CLI args (`--handle-url` or positional URL) AND macOS
  AppleEvent `kAEGetURL` (`GURL/GURL`) when already running.
- Starts cleanly even in unpaired standby mode (no server URL / no MCP token yet) so browser
  auto-pairing over `127.0.0.1:18899/local/pair` or `acq-vcat-agent://pair` works immediately.
- Provides native dialogs for configuring `VCAT_MCP_TOKEN`, forcing heartbeat reconnect, unbinding,
  and full one-click uninstall (cleaning both GUI app and legacy CLI install artifacts).
"""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import platform
import re
import struct
import subprocess
import sys
import threading
import time
import webbrowser

# Ensure executor directory is importable in both source and PyInstaller frozen bundles
_THIS_DIR = Path(__file__).resolve().parent
if str(_THIS_DIR) not in sys.path:
    sys.path.insert(0, str(_THIS_DIR))

os.environ.setdefault("ACQ_VCAT_INSTALL_KIND", "gui_app")
os.environ["ACQ_VCAT_HOT_UPGRADE_ENABLED"] = "1"


def _parse_semver_tuple(raw: str) -> tuple[int, ...]:
    nums = [int(p) for p in re.findall(r"\d+", str(raw or ""))]
    return tuple(nums) if nums else (0,)


def _extract_agent_version_from_source(source: str) -> str:
    m = re.search(r'^AGENT_VERSION\s*=\s*["\']([^"\']+)["\']', source, re.M)
    return m.group(1).strip() if m else ""


def _load_vcat_agent_module(state_dir: Path | None = None):
    """Load bundled vcat_agent, or a newer verified hot-upgrade overlay from user-writable state_dir/runtime/."""
    import vcat_agent as bundled_mod  # noqa: E402

    base_state = (
        Path(state_dir).expanduser()
        if state_dir is not None
        else Path(os.environ.get("VCAT_STATE_DIR") or (Path.home() / ".acquisition-vcat-agent")).expanduser()
    )
    overlay_path = base_state / "runtime" / "vcat_agent.py"
    if not overlay_path.is_file():
        return bundled_mod
    try:
        src = overlay_path.read_text(encoding="utf-8")
        overlay_ver = _extract_agent_version_from_source(src)
        bundled_ver = str(getattr(bundled_mod, "AGENT_VERSION", "0.0.0"))
        if not overlay_ver or _parse_semver_tuple(overlay_ver) <= _parse_semver_tuple(bundled_ver):
            return bundled_mod
        overlay_dir = str(overlay_path.parent)
        if overlay_dir not in sys.path:
            sys.path.insert(0, overlay_dir)
        spec = importlib.util.spec_from_file_location("vcat_agent", str(overlay_path))
        if spec is None or spec.loader is None:
            return bundled_mod
        mod = importlib.util.module_from_spec(spec)
        sys.modules["vcat_agent"] = mod
        spec.loader.exec_module(mod)
        return mod
    except Exception as exc:
        try:
            import traceback
            log_file = base_state / "logs" / "vcat_agent.log"
            log_file.parent.mkdir(parents=True, exist_ok=True)
            with open(log_file, "a", encoding="utf-8") as fh:
                fh.write(
                    f"[desktop_app] 热升级覆盖层加载失败，已回退内置版本 v{getattr(bundled_mod, 'AGENT_VERSION', '?')}: "
                    f"{exc!r}\n{traceback.format_exc()}\n"
                )
        except Exception:
            pass
        sys.modules["vcat_agent"] = bundled_mod
        return bundled_mod


vcat_agent = _load_vcat_agent_module()


def _extract_protocol_arg(argv: list[str]) -> str:
    for idx, arg in enumerate(argv[1:], start=1):
        if arg == "--handle-url" and idx + 1 < len(argv):
            return argv[idx + 1].strip()
        if arg.startswith("--handle-url="):
            return arg.split("=", 1)[1].strip()
        if arg.lower().startswith("acq-vcat-agent://"):
            return arg.strip()
    return ""


def _prompt_native_input(title: str, prompt: str, default_val: str = "") -> str | None:
    sys_name = platform.system().lower()
    if sys_name == "darwin":
        safe_prompt = prompt.replace("\\", "\\\\").replace('"', '\\"')
        safe_title = title.replace("\\", "\\\\").replace('"', '\\"')
        safe_def = default_val.replace("\\", "\\\\").replace('"', '\\"')
        script = (
            f'display dialog "{safe_prompt}" with title "{safe_title}" '
            f'default answer "{safe_def}" buttons {{"取消", "保存"}} default button "保存"\n'
            "return text returned of result"
        )
        proc = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=180, check=False)
        if proc.returncode != 0:
            return None
        return (proc.stdout or "").strip()

    if sys_name.startswith("win"):
        ps = (
            "Add-Type -AssemblyName Microsoft.VisualBasic; "
            f"$r = [Microsoft.VisualBasic.Interaction]::InputBox('{prompt.replace(chr(39), chr(39)*2)}', "
            f"'{title.replace(chr(39), chr(39)*2)}', '{default_val.replace(chr(39), chr(39)*2)}'); "
            "Write-Output $r"
        )
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
        if proc.returncode != 0:
            return None
        val = (proc.stdout or "").strip()
        return val if val else None

    return None


def _confirm_native_dialog(title: str, message: str) -> bool:
    sys_name = platform.system().lower()
    if sys_name == "darwin":
        safe_msg = message.replace("\\", "\\\\").replace('"', '\\"')
        safe_title = title.replace("\\", "\\\\").replace('"', '\\"')
        script = (
            f'display dialog "{safe_msg}" with title "{safe_title}" '
            'buttons {"取消", "确认卸载"} default button "取消" with icon caution'
        )
        proc = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=120, check=False)
        return proc.returncode == 0 and "确认卸载" in (proc.stdout or "")

    if sys_name.startswith("win"):
        ps = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            f"$r = [System.Windows.Forms.MessageBox]::Show('{message.replace(chr(39), chr(39)*2)}', "
            f"'{title.replace(chr(39), chr(39)*2)}', "
            "[System.Windows.Forms.MessageBoxButtons]::YesNo, "
            "[System.Windows.Forms.MessageBoxIcon]::Warning); "
            "if ($r -eq [System.Windows.Forms.DialogResult]::Yes) { Write-Output 'YES' }"
        )
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        return "YES" in (proc.stdout or "")

    return False


def _open_folder(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    sys_name = platform.system().lower()
    try:
        if sys_name == "darwin":
            subprocess.Popen(["open", str(path)])
        elif sys_name.startswith("win"):
            subprocess.Popen(["explorer", str(path)])
        else:
            subprocess.Popen(["xdg-open", str(path)])
    except Exception:
        pass


def _make_status_icon(color_hex: str):
    from PIL import Image, ImageDraw

    size = 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    # Rounded badge background + status dot
    draw.ellipse((4, 4, size - 4, size - 4), fill=color_hex, outline=(255, 255, 255, 230), width=4)
    draw.ellipse((20, 20, size - 20, size - 20), fill=(255, 255, 255, 235))
    return img


def _status_summary_and_color(runner: vcat_agent.VcatAgentRunner) -> tuple[str, str]:
    snap = runner.health_snapshot()
    if not snap["paired"]:
        return "等待获客空间网页配对", "#f59e0b"
    if snap["last_heartbeat_ok"] is False:
        return "心跳异常（点击立即重连）", "#dc2626"
    if snap["mcp_ready"]:
        return f"已在线 · {snap['node_name'] or '本机执行端'}", "#10b981"
    return "执行端在线 · 发布端未就绪", "#f59e0b"


def _register_macos_url_handler(runner: vcat_agent.VcatAgentRunner) -> None:
    """Register macOS AppleEvent kAEGetURL (GURL/GURL) handler when PyObjC is present."""
    if platform.system().lower() != "darwin":
        return
    try:
        import objc  # type: ignore
        from Foundation import NSAppleEventManager, NSObject  # type: ignore

        kInternetEventClass = struct.unpack(">I", b"GURL")[0]
        kAEGetURL = struct.unpack(">I", b"GURL")[0]
        keyDirectObject = struct.unpack(">I", b"----")[0]

        class _UrlEventHandler(NSObject):
            def handleGetURLEvent_withReplyEvent_(self, event, _reply):
                try:
                    desc = event.paramDescriptorForKeyword_(keyDirectObject)
                    raw_url = str(desc.stringValue() or "").strip() if desc is not None else ""
                    if raw_url.lower().startswith("acq-vcat-agent://"):
                        threading.Thread(
                            target=vcat_agent.handle_protocol_url_on_runner,
                            args=(runner, raw_url),
                            daemon=True,
                        ).start()
                except Exception:
                    pass

        handler = _UrlEventHandler.alloc().init()
        mgr = NSAppleEventManager.sharedAppleEventManager()
        mgr.setEventHandler_andSelector_forEventClass_andEventID_(
            handler,
            objc.selector(handler.handleGetURLEvent_withReplyEvent_, signature=b"v@:@@"),
            kInternetEventClass,
            kAEGetURL,
        )
        # Keep strong reference alive for process lifetime
        _MACOS_URL_HANDLERS.append(handler)
    except Exception:
        pass


_MACOS_URL_HANDLERS: list[object] = []


def main() -> int:
    state_dir = Path(os.environ.get("VCAT_STATE_DIR", str(Path.home() / ".acquisition-vcat-agent"))).expanduser()
    vcat_agent._load_env_file(
        state_dir / "vcat_agent.env",
        override_keys={"VCAT_SERVER_URL", "VCAT_MCP_URL", "VCAT_MCP_TOKEN", "VCAT_LOCAL_PORT", "VCAT_NODE_NAME"},
    )

    handle_url = _extract_protocol_arg(sys.argv)
    local_port = int(os.environ.get("VCAT_LOCAL_PORT", "18899"))

    # If THIS same state_dir instance is already running, forward deep-link URL and exit cleanly.
    # Never blindly forward to a foreign process or another environment's agent occupying local_port.
    if handle_url and vcat_agent.is_same_agent_running_on_port(state_dir, local_port):
        if vcat_agent.forward_protocol_url_to_running_instance(handle_url, local_port=local_port, state_dir=state_dir):
            return 0

    runner = vcat_agent.VcatAgentRunner(
        server_url=os.environ.get("VCAT_SERVER_URL", ""),
        mcp_url=os.environ.get("VCAT_MCP_URL", "http://127.0.0.1:3199/mcp"),
        mcp_token=os.environ.get("VCAT_MCP_TOKEN", ""),
        state_dir=state_dir,
        mode="client_local",
        node_name=(os.environ.get("VCAT_NODE_NAME") or "").strip(),
        local_port=local_port,
        poll_wait=float(os.environ.get("VCAT_POLL_WAIT", "25")),
        min_interval_sec=float(os.environ.get("VCAT_MIN_INTERVAL", "0")),
    )

    stop_event = threading.Event()

    try:
        import pystray  # type: ignore
    except Exception:
        # Fallback cleanly if tray library is unavailable in headless environments
        return vcat_agent.run_agent_forever(
            runner,
            state_dir=state_dir,
            poll_wait=runner.poll_wait,
            stop_event=stop_event,
            handle_url=handle_url,
        )

    worker_exit: list[int] = [0]

    def _run_worker() -> None:
        grace = 3.5 if (platform.system().lower() == "darwin" and not handle_url) else 0.0
        worker_exit[0] = vcat_agent.run_agent_forever(
            runner,
            state_dir=state_dir,
            poll_wait=runner.poll_wait,
            stop_event=stop_event,
            handle_url=handle_url,
            port_conflict_grace_sec=grace,
        )

    worker_thread = threading.Thread(target=_run_worker, daemon=True, name="agent-core-worker")
    worker_thread.start()

    def _on_open_status(icon, _item):
        webbrowser.open(f"http://127.0.0.1:{runner.local_port}/")

    def _on_set_token(icon, _item):
        def _ask():
            val = _prompt_native_input(
                "配置本机发布端服务令牌",
                "请粘贴本机渠道推广器服务令牌 (VCAT_MCP_TOKEN)：",
                "",
            )
            if val:
                try:
                    runner.repair_local("update_mcp_token", mcp_token=val)
                except Exception:
                    pass

        threading.Thread(target=_ask, daemon=True).start()

    def _on_set_port(icon, _item):
        def _ask():
            val = _prompt_native_input(
                "修改本机执行端服务端口",
                f"当前服务端口：{runner.local_port}\n请输入新的本地端口（1024-65535，如 18900）：",
                str(runner.local_port),
            )
            if val:
                try:
                    port_num = int(val.strip())
                    runner.rebind_local_port(port_num)
                except Exception:
                    pass

        threading.Thread(target=_ask, daemon=True).start()

    def _on_reconnect(icon, _item):
        threading.Thread(target=lambda: runner.repair_local("reconnect_heartbeat"), daemon=True).start()

    def _on_open_logs(icon, _item):
        _open_folder(state_dir / "logs")

    def _on_open_workshop_outputs(icon, _item):
        out_dir = state_dir / "workspace" / "outputs"
        out_dir.mkdir(parents=True, exist_ok=True)
        _open_folder(out_dir)

    def _on_prune_workshop_cache(icon, _item):
        def _do_prune():
            try:
                if getattr(runner, "plugin_manager", None) is not None:
                    runner.plugin_manager.prune_cache(max_scratch_age_days=0)
            except Exception:
                pass
        threading.Thread(target=_do_prune, daemon=True).start()

    def _on_unbind(icon, _item):
        try:
            runner.node_id = ""
            runner.node_secret = ""
            runner.credentials_invalid = True
            if runner.creds_path.is_file():
                runner.creds_path.unlink(missing_ok=True)
        except Exception:
            pass

    def _on_uninstall(icon, _item):
        def _ask_and_uninstall():
            ok = _confirm_native_dialog(
                "卸载获客空间本机执行端",
                "确认卸载获客空间本机执行端？\n\n将清理本机图形化应用、开机自启守护以及历史命令行安装残留（不会删除您的本地视频素材或渠道推广器数据）。",
            )
            if ok:
                vcat_agent.schedule_detached_uninstall(state_dir, delay_sec=1.2)
                stop_event.set()
                try:
                    icon.stop()
                except Exception:
                    pass
                os._exit(0)

        threading.Thread(target=_ask_and_uninstall, daemon=True).start()

    def _on_quit(icon, _item):
        stop_event.set()
        try:
            icon.stop()
        except Exception:
            pass

    def _status_text(_item) -> str:
        text, _ = _status_summary_and_color(runner)
        return f"状态：{text} (v{vcat_agent.AGENT_VERSION})"

    def _open_status_label(_item) -> str:
        return f"打开本机状态页 ({runner.local_port})"

    def _packs_label(_item) -> str:
        pm = getattr(runner, "plugin_manager", None)
        if pm is None:
            return "本机工坊插件包：未加载"
        try:
            installed = pm.list_installed()
            total_mb = sum(int(v.get("size_bytes") or 0) for v in installed.values()) / (1024 * 1024)
            return f"本机工坊插件包：已装 {len(installed)} 个 ({total_mb:.1f} MB) · 打开成品目录"
        except Exception:
            return "打开本机工坊成品目录"

    menu = pystray.Menu(
        pystray.MenuItem(_status_text, None, enabled=False),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem(_open_status_label, _on_open_status),
        pystray.MenuItem(_packs_label, _on_open_workshop_outputs),
        pystray.MenuItem("清理本机工坊临时缓存", _on_prune_workshop_cache),
        pystray.MenuItem("修改本机服务端口…", _on_set_port),
        pystray.MenuItem("配置发布端服务令牌 (VCAT_MCP_TOKEN)…", _on_set_token),
        pystray.MenuItem("立即重连并上报心跳", _on_reconnect),
        pystray.MenuItem("打开日志目录", _on_open_logs),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("解除本机绑定（等待重新配对）", _on_unbind),
        pystray.MenuItem("卸载执行端（含老版残留）…", _on_uninstall),
        pystray.MenuItem("退出执行端", _on_quit),
    )

    init_text, init_color = _status_summary_and_color(runner)
    icon = pystray.Icon(
        "AcquisitionAgent",
        icon=_make_status_icon(init_color),
        title=f"获客空间执行端 · {init_text}",
        menu=menu,
    )

    def _setup(tray_icon) -> None:
        tray_icon.visible = True
        _register_macos_url_handler(runner)

        def _refresh_loop() -> None:
            last_color = init_color
            while not stop_event.is_set():
                time.sleep(4.0)
                if not worker_thread.is_alive():
                    try:
                        tray_icon.stop()
                    except Exception:
                        pass
                    break
                text, color = _status_summary_and_color(runner)
                tray_icon.title = f"获客空间执行端 · {text}"
                if color != last_color:
                    try:
                        tray_icon.icon = _make_status_icon(color)
                        last_color = color
                    except Exception:
                        pass
                try:
                    tray_icon.update_menu()
                except Exception:
                    pass

        threading.Thread(target=_refresh_loop, daemon=True, name="tray-status-refresh").start()

    icon.run(setup=_setup)
    stop_event.set()
    worker_thread.join(timeout=3.0)
    return worker_exit[0]


if __name__ == "__main__":
    raise SystemExit(main())
