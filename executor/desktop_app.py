#!/usr/bin/env python3
"""Desktop GUI tray/menubar wrapper for the multi-profile, version-isolated AcquisitionAgent Shell.

Features:
- Supports frozen subprocess worker execution via `--exec-worker-script <script_path> [args...]`
  so a single PyInstaller bundle can host multiple isolated Runtime versions (e.g. prod v3.8.0
  alongside test v3.9.0) without external Python.
- Runs headless/tray without a console window on Windows and as a menubar LSUIElement app on macOS.
- Runs `ShellSupervisor` owning the single `127.0.0.1:18899` unified gateway and `acq-vcat-agent://`
  deep-link handler, routing every `(server_origin, user_id)` Profile cleanly without cross-env
  or cross-account interference.
- Provides native dialogs for shared `VCAT_MCP_TOKEN`, per-profile unbind/reconnect, unused Runtime
  cache cleanup, and full one-click uninstall.
"""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import platform
import re
import runpy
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


def _maybe_exec_worker_script(argv: list[str]) -> int | None:
    """When invoked as `<frozen_exe> --exec-worker-script <path> [args...]`, execute that script directly."""
    if len(argv) >= 3 and argv[1] == "--exec-worker-script":
        script_path = Path(argv[2]).expanduser().resolve()
        if not script_path.is_file():
            print(f"Worker script not found: {script_path}", file=sys.stderr)
            return 2
        script_dir = str(script_path.parent)
        if script_dir not in sys.path:
            sys.path.insert(0, script_dir)
        sys.argv = [str(script_path), *argv[3:]]
        try:
            runpy.run_path(str(script_path), run_name="__main__")
            return 0
        except SystemExit as exc:
            code = exc.code
            return int(code) if isinstance(code, int) else (0 if code is None else 1)
    return None


def _parse_semver_tuple(raw: str) -> tuple[int, ...]:
    nums = [int(p) for p in re.findall(r"\d+", str(raw or ""))]
    return tuple(nums) if nums else (0,)


def _extract_agent_version_from_source(source: str) -> str:
    m = re.search(r'^AGENT_VERSION\s*=\s*["\']([^"\']+)["\']', source, re.M)
    return m.group(1).strip() if m else ""


def _remove_stale_overlay(overlay_path: Path) -> None:
    """Safely remove a stale or broken legacy hot-upgrade overlay file without touching credentials/plugins."""
    for target in (overlay_path, overlay_path.with_suffix(".py.bak")):
        try:
            if target.is_file():
                target.unlink()
        except OSError:
            pass


def _load_vcat_agent_module(state_dir: Path | None = None):
    """Load bundled vcat_agent, or a newer verified hot-upgrade overlay from user-writable state_dir/runtime/.

    Self-heals automatically on conflict:
    - Removes stale overlays whose version <= bundled version (e.g. after installer overwrite upgrade).
    - Validates loaded overlay exports `VcatAgentRunner` and a healthy `_skill_runtime` (if present).
    - On any import/validation failure, automatically deletes the broken overlay, cleans poisoned
      `sys.modules`, and falls back to the bundled version so the GUI shell never crashes on startup.
    """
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
            _remove_stale_overlay(overlay_path)
            return bundled_mod
        overlay_dir = str(overlay_path.parent)
        if overlay_dir not in sys.path:
            sys.path.insert(0, overlay_dir)
        spec = importlib.util.spec_from_file_location("vcat_agent", str(overlay_path))
        if spec is None or spec.loader is None:
            _remove_stale_overlay(overlay_path)
            return bundled_mod
        mod = importlib.util.module_from_spec(spec)
        sys.modules["vcat_agent"] = mod
        spec.loader.exec_module(mod)
        if not hasattr(mod, "VcatAgentRunner"):
            raise RuntimeError("overlay vcat_agent 缺少 VcatAgentRunner")
        sr = getattr(mod, "_skill_runtime", None)
        if sr is not None and not all(hasattr(sr, a) for a in ("PluginManager", "LocalAssetRegistry", "SkillRunner")):
            raise RuntimeError("overlay skill_runtime 缺少核心类 (PluginManager/LocalAssetRegistry/SkillRunner)")
        return mod
    except Exception as exc:
        _remove_stale_overlay(overlay_path)
        sr_mod = sys.modules.get("skill_runtime")
        if sr_mod is not None and not all(hasattr(sr_mod, a) for a in ("PluginManager", "LocalAssetRegistry", "SkillRunner")):
            sys.modules.pop("skill_runtime", None)
        try:
            import traceback
            log_file = base_state / "logs" / "vcat_agent.log"
            log_file.parent.mkdir(parents=True, exist_ok=True)
            with open(log_file, "a", encoding="utf-8") as fh:
                fh.write(
                    f"[desktop_app] 热升级覆盖层加载/校验失败，已自动清理冲突文件并回退内置版本 v{getattr(bundled_mod, 'AGENT_VERSION', '?')}: "
                    f"{exc!r}\n{traceback.format_exc()}\n"
                )
        except Exception:
            pass
        sys.modules["vcat_agent"] = bundled_mod
        return bundled_mod


vcat_agent = _load_vcat_agent_module()
import shell_supervisor  # noqa: E402


def _extract_protocol_arg(argv: list[str]) -> str:
    for idx, arg in enumerate(argv[1:], start=1):
        if arg == "--handle-url" and idx + 1 < len(argv):
            return argv[idx + 1].strip()
        if arg.startswith("--handle-url="):
            return arg.split("=", 1)[1].strip()
        if arg.lower().startswith("acq-vcat-agent://"):
            return arg.strip()
    return ""


def _resolve_bundled_agent_script() -> Path:
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "vcat_agent.py")
    candidates.append(_THIS_DIR / "vcat_agent.py")
    if getattr(vcat_agent, "__file__", None):
        candidates.append(Path(vcat_agent.__file__).resolve())
    for p in candidates:
        if p.is_file():
            return p
    return Path(vcat_agent.__file__).resolve()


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


def _confirm_native_dialog(title: str, message: str, confirm_label: str = "确认") -> bool:
    sys_name = platform.system().lower()
    if sys_name == "darwin":
        safe_msg = message.replace("\\", "\\\\").replace('"', '\\"')
        safe_title = title.replace("\\", "\\\\").replace('"', '\\"')
        safe_btn = confirm_label.replace("\\", "\\\\").replace('"', '\\"')
        script = (
            f'display dialog "{safe_msg}" with title "{safe_title}" '
            f'buttons {{"取消", "{safe_btn}"}} default button "取消" with icon caution'
        )
        proc = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=120, check=False)
        return proc.returncode == 0 and confirm_label in (proc.stdout or "")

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
    draw.ellipse((4, 4, size - 4, size - 4), fill=color_hex, outline=(255, 255, 255, 230), width=4)
    draw.ellipse((20, 20, size - 20, size - 20), fill=(255, 255, 255, 235))
    return img


def _shell_status_summary_and_color(sup: shell_supervisor.ShellSupervisor) -> tuple[str, str]:
    profiles = sup.list_profiles()
    if not profiles:
        return "等待获客空间网页配对", "#f59e0b"
    alive_cnt = sum(1 for p in profiles if p.get("worker_alive"))
    if alive_cnt == 0:
        return f"共 {len(profiles)} 个环境（离线）", "#dc2626"
    if not (sup.mcp_token or "").strip():
        return f"在线 {alive_cnt}/{len(profiles)} 个环境 · 待配小V猫令牌", "#f59e0b"
    return f"已在线 · {alive_cnt} 个环境", "#10b981"


def _register_macos_url_handler(sup: shell_supervisor.ShellSupervisor) -> None:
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
                            target=sup.handle_protocol_url,
                            args=(raw_url,),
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
        _MACOS_URL_HANDLERS.append(handler)
    except Exception:
        pass


_MACOS_URL_HANDLERS: list[object] = []


def _format_profile_label(p: dict) -> str:
    dot = "🟢" if p.get("worker_alive") else "🔴"
    origin = str(p.get("server_origin") or "").replace("https://", "").replace("http://", "")
    node_name = str(p.get("node_name") or "本机").strip()
    ver = str(p.get("worker_version") or p.get("pinned_version") or "?").strip()
    return f"{dot} {origin} · {node_name} (v{ver})"


def _make_open_profile_logs_handler(log_dir: Path):
    """Return a strict 2-arg pystray callback (icon, item) required by Windows pystray._assert_action."""
    target_dir = Path(log_dir)

    def _handler(_icon, _item):
        _open_folder(target_dir)

    return _handler


def _build_tray_menu(
    pystray_mod,
    sup: shell_supervisor.ShellSupervisor,
    *,
    on_open_status,
    on_set_token,
    on_prune_runtimes,
    on_open_logs,
    on_uninstall,
    on_quit,
    make_unbind_handler,
):
    text, _ = _shell_status_summary_and_color(sup)
    profiles = sup.list_profiles()
    workers = sup.list_workers()
    items: list = [
        pystray_mod.MenuItem(f"状态：{text} (外壳 v{shell_supervisor.SHELL_VERSION})", None, enabled=False),
        pystray_mod.MenuItem(f"运行中版本 Worker：{len(workers)} 个", None, enabled=False),
        pystray_mod.Menu.SEPARATOR,
    ]
    if profiles:
        for p in profiles:
            lbl = _format_profile_label(p)
            pid = str(p.get("profile_id") or "")
            items.append(
                pystray_mod.MenuItem(
                    lbl,
                    pystray_mod.Menu(
                        pystray_mod.MenuItem(
                            f"账号：{p.get('owner_user_id') or '-'} · PID {p.get('worker_pid') or '-'}",
                            None,
                            enabled=False,
                        ),
                        pystray_mod.MenuItem(
                            "打开该环境日志目录",
                            _make_open_profile_logs_handler(sup.profile_dir(pid) / "logs"),
                        ),
                        pystray_mod.MenuItem("解除该环境绑定…", make_unbind_handler(pid, lbl)),
                    ),
                )
            )
        items.append(pystray_mod.Menu.SEPARATOR)
    items.extend(
        [
            pystray_mod.MenuItem(f"打开多环境状态页 ({sup.gateway_port})", on_open_status),
            pystray_mod.MenuItem("配置共享发布端令牌 (VCAT_MCP_TOKEN)…", on_set_token),
            pystray_mod.MenuItem("清理未使用的旧版本 Runtime 缓存", on_prune_runtimes),
            pystray_mod.MenuItem("打开外壳日志目录", on_open_logs),
            pystray_mod.Menu.SEPARATOR,
            pystray_mod.MenuItem("卸载执行端（含老版残留）…", on_uninstall),
            pystray_mod.MenuItem("退出执行端", on_quit),
        ]
    )
    return pystray_mod.Menu(*items)


def run_smoke_test(report_path: str = "") -> int:
    """Self-contained CI/post-build smoke test exercising real frozen startup, paired profile menu, and gateway health."""
    import json as _json
    import tempfile as _tempfile
    import traceback as _tb
    import httpx as _httpx

    result: dict = {"ok": False, "checks": {}, "agent_version": str(getattr(vcat_agent, "AGENT_VERSION", ""))}
    tmp_root = Path(_tempfile.mkdtemp(prefix="acq-agent-smoke-"))
    sup: shell_supervisor.ShellSupervisor | None = None
    try:
        # 1. Verify core modules & skill_runtime symbols
        sr = getattr(vcat_agent, "_skill_runtime", None)
        if not hasattr(vcat_agent, "VcatAgentRunner"):
            raise RuntimeError("vcat_agent 缺少 VcatAgentRunner")
        if sr is None or not all(hasattr(sr, a) for a in ("PluginManager", "LocalAssetRegistry", "SkillRunner")):
            raise RuntimeError("skill_runtime 缺少核心类 (PluginManager/LocalAssetRegistry/SkillRunner)")
        result["checks"]["modules"] = True

        # 2. Seed a synthetic paired profile so menu construction exercises the paired-profile submenu branch
        pid = shell_supervisor.make_profile_id("https://smoke.local", "smoke-user")
        pdir = tmp_root / "profiles" / pid
        pdir.mkdir(parents=True, exist_ok=True)
        (pdir / "profile.json").write_text(
            _json.dumps(
                {
                    "profile_id": pid,
                    "server_url": "https://smoke.local",
                    "server_origin": "https://smoke.local",
                    "owner_user_id": "smoke-user",
                    "node_id": "smoke-node-1",
                    "node_name": "SmokeHost",
                    "pinned_version": str(getattr(vcat_agent, "AGENT_VERSION", "3.10.0")),
                    "pinned_sha256": "",
                    "runtime_key": "",
                }
            ),
            encoding="utf-8",
        )
        (pdir / "node_credentials.json").write_text(
            _json.dumps({"node_id": "smoke-node-1", "node_secret": "smoke-secret", "owner_user_id": "smoke-user"}),
            encoding="utf-8",
        )

        # 3. Boot ShellSupervisor on ephemeral loopback port (in-proc worker avoids network calls in CI)
        sup = shell_supervisor.ShellSupervisor(
            root_dir=tmp_root,
            gateway_port=0,
            bundled_script_path=_resolve_bundled_agent_script(),
            use_subprocess_workers=False,
        )
        port = sup.start(handle_url="", acquire_lock=True)
        with _httpx.Client(timeout=5.0, trust_env=False) as hc:
            r = hc.get(f"http://127.0.0.1:{port}/health")
            if r.status_code != 200:
                raise RuntimeError(f"gateway /health 返回 HTTP {r.status_code}")
            body = r.json()
            if body.get("gateway_mode") != "multi_profile":
                raise RuntimeError(f"gateway_mode 异常: {body.get('gateway_mode')}")
        result["checks"]["gateway_health"] = True

        # 4. Exercise pystray Menu & MenuItem._assert_action with non-empty paired profiles
        import pystray as _pystray  # type: ignore

        def _noop(_i, _it):
            return None

        menu = _build_tray_menu(
            _pystray,
            sup,
            on_open_status=_noop,
            on_set_token=_noop,
            on_prune_runtimes=_noop,
            on_open_logs=_noop,
            on_uninstall=_noop,
            on_quit=_noop,
            make_unbind_handler=lambda _pid, _lbl: _noop,
        )
        if not menu.items:
            raise RuntimeError("托盘菜单为空")
        _make_status_icon("#10b981")
        result["checks"]["pystray_menu"] = True
        result["ok"] = True
    except Exception as exc:
        result["error"] = f"{exc!r}"
        result["traceback"] = _tb.format_exc()
    finally:
        if sup is not None:
            try:
                sup.stop()
            except Exception:
                pass
        try:
            import shutil as _shutil

            _shutil.rmtree(tmp_root, ignore_errors=True)
        except Exception:
            pass

    if report_path:
        try:
            rp = Path(report_path)
            rp.parent.mkdir(parents=True, exist_ok=True)
            rp.write_text(_json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass
    print(_json.dumps(result, ensure_ascii=False))
    return 0 if result["ok"] else 1


def main() -> int:
    os.environ.setdefault("ACQ_VCAT_INSTALL_KIND", "gui_app")
    os.environ["ACQ_VCAT_HOT_UPGRADE_ENABLED"] = "1"

    if "--smoke-test" in sys.argv[1:]:
        rep = ""
        for idx, arg in enumerate(sys.argv[1:], start=1):
            if arg == "--smoke-report" and idx + 1 < len(sys.argv):
                rep = sys.argv[idx + 1]
            elif arg.startswith("--smoke-report="):
                rep = arg.split("=", 1)[1]
        return run_smoke_test(report_path=rep)

    worker_rc = _maybe_exec_worker_script(sys.argv)
    if worker_rc is not None:
        return worker_rc

    root_dir = Path(os.environ.get("VCAT_STATE_DIR", str(Path.home() / ".acquisition-vcat-agent"))).expanduser()
    handle_url = _extract_protocol_arg(sys.argv)
    gateway_port = int(os.environ.get("VCAT_LOCAL_PORT", str(shell_supervisor.DEFAULT_GATEWAY_PORT)))

    # If the Shell Supervisor is already running on gateway_port, forward deep-link URL and exit cleanly.
    if handle_url and shell_supervisor.forward_protocol_url_to_shell(handle_url, gateway_port=gateway_port, root_dir=root_dir):
        return 0

    sup = shell_supervisor.ShellSupervisor(
        root_dir=root_dir,
        gateway_port=gateway_port,
        bundled_script_path=_resolve_bundled_agent_script(),
        use_subprocess_workers=True,
    )

    try:
        sup.start(handle_url=handle_url, acquire_lock=True)
    except RuntimeError as exc:
        if handle_url and shell_supervisor.forward_protocol_url_to_shell(handle_url, gateway_port=sup.gateway_port, root_dir=root_dir):
            return 0
        print(str(exc), file=sys.stderr)
        return 1

    stop_event = threading.Event()

    try:
        import pystray  # type: ignore
    except Exception:
        try:
            while not stop_event.is_set():
                stop_event.wait(timeout=1.0)
        except KeyboardInterrupt:
            pass
        finally:
            sup.stop()
        return 0

    def _on_open_status(_icon, _item):
        webbrowser.open(f"http://127.0.0.1:{sup.gateway_port}/")

    def _on_set_token(_icon, _item):
        def _ask():
            val = _prompt_native_input(
                "配置共享本机发布端服务令牌",
                "请粘贴本机渠道推广器服务令牌 (VCAT_MCP_TOKEN)，保存后自动同步至全部环境：",
                "",
            )
            if val:
                try:
                    sup.update_shared_mcp_token(val)
                except Exception:
                    pass

        threading.Thread(target=_ask, daemon=True).start()

    def _on_open_logs(_icon, _item):
        _open_folder(sup.logs_dir)

    def _on_prune_runtimes(_icon, _item):
        def _do_prune():
            try:
                active = {w["runtime_key"] for w in sup.list_workers() if w.get("alive")}
                sup.runtime_mgr.prune_unused(active, keep_recent=2)
            except Exception:
                pass

        threading.Thread(target=_do_prune, daemon=True).start()

    def _make_unbind_handler(profile_id: str, label: str):
        def _handler(_icon, _item):
            def _confirm_and_unbind():
                if _confirm_native_dialog(
                    "解除环境绑定",
                    f"确认解除该环境的本机绑定？\n\n{label}\n\n（不会影响本机已配对的其他环境或账号）",
                    confirm_label="确认解绑",
                ):
                    try:
                        sup.unbind_profile(profile_id)
                    except Exception:
                        pass

            threading.Thread(target=_confirm_and_unbind, daemon=True).start()

        return _handler

    def _on_uninstall(icon, _item):
        def _ask_and_uninstall():
            ok = _confirm_native_dialog(
                "卸载获客空间本机执行端",
                "确认卸载获客空间本机执行端？\n\n将清理本机图形化应用、开机自启守护以及全部环境 Profile（不会删除您的本地视频素材或渠道推广器数据）。",
                confirm_label="确认卸载",
            )
            if ok:
                vcat_agent.schedule_detached_uninstall(root_dir, delay_sec=1.2)
                stop_event.set()
                try:
                    sup.stop()
                except Exception:
                    pass
                try:
                    icon.stop()
                except Exception:
                    pass
                os._exit(0)

        threading.Thread(target=_ask_and_uninstall, daemon=True).start()

    def _on_quit(icon, _item):
        stop_event.set()
        try:
            sup.stop()
        except Exception:
            pass
        try:
            icon.stop()
        except Exception:
            pass

    def _build_menu():
        return _build_tray_menu(
            pystray,
            sup,
            on_open_status=_on_open_status,
            on_set_token=_on_set_token,
            on_prune_runtimes=_on_prune_runtimes,
            on_open_logs=_on_open_logs,
            on_uninstall=_on_uninstall,
            on_quit=_on_quit,
            make_unbind_handler=_make_unbind_handler,
        )

    def _run_headless_keepalive() -> None:
        try:
            while not stop_event.is_set():
                stop_event.wait(timeout=1.0)
        except KeyboardInterrupt:
            pass

    init_text, init_color = _shell_status_summary_and_color(sup)
    try:
        icon = pystray.Icon(
            "AcquisitionAgent",
            icon=_make_status_icon(init_color),
            title=f"获客空间执行端 · {init_text}",
            menu=_build_menu(),
        )
    except Exception as exc:
        try:
            import traceback

            log_path = sup.logs_dir / "desktop_app.log"
            log_path.parent.mkdir(parents=True, exist_ok=True)
            with open(log_path, "a", encoding="utf-8") as fh:
                fh.write(f"[desktop_app] 系统托盘初始化失败，自动降级为后台保活模式: {exc!r}\n{traceback.format_exc()}\n")
        except Exception:
            pass
        try:
            _run_headless_keepalive()
        finally:
            stop_event.set()
            sup.stop()
        return 0

    def _setup(tray_icon) -> None:
        tray_icon.visible = True
        _register_macos_url_handler(sup)

        def _refresh_loop() -> None:
            last_sig = (init_text, init_color, len(sup.list_profiles()), len(sup.list_workers()))
            while not stop_event.is_set():
                time.sleep(4.0)
                text, color = _shell_status_summary_and_color(sup)
                sig = (text, color, len(sup.list_profiles()), len(sup.list_workers()))
                if sig != last_sig:
                    last_sig = sig
                    tray_icon.title = f"获客空间执行端 · {text}"
                    try:
                        tray_icon.icon = _make_status_icon(color)
                    except Exception:
                        pass
                    try:
                        tray_icon.menu = _build_menu()
                        tray_icon.update_menu()
                    except Exception:
                        pass

        threading.Thread(target=_refresh_loop, daemon=True, name="tray-status-refresh").start()

    try:
        icon.run(setup=_setup)
    except Exception as exc:
        try:
            import traceback

            log_path = sup.logs_dir / "desktop_app.log"
            log_path.parent.mkdir(parents=True, exist_ok=True)
            with open(log_path, "a", encoding="utf-8") as fh:
                fh.write(f"[desktop_app] 系统托盘运行异常，自动降级为后台保活模式: {exc!r}\n{traceback.format_exc()}\n")
        except Exception:
            pass
        _run_headless_keepalive()
    finally:
        stop_event.set()
        sup.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
