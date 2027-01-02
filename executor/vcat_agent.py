#!/usr/bin/env python3
"""1:1 local companion execution agent for acquisition-space.

Runs on the operator's computer alongside the browser and the local Xiaovmao desktop client:
1. Exposes a loopback-only HTTP helper (127.0.0.1:<local_port>) with Origin whitelist +
   HMAC ticket verification so the browser can pick/inspect local media paths with zero upload.
2. Polls outbound commands from acquisition-space, resolves local paths (zero-copy) or
   stream-downloads server-hosted assets into local media_cache with SHA-256 verification
   and 20s lease renewal heartbeats, invokes local http://127.0.0.1:3199/mcp, and posts results back.
"""
from __future__ import annotations

import argparse
import base64
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import hmac
import html
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import ipaddress
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import platform
import re
import secrets
import shlex
import shutil
import socket
import subprocess
import sys
import threading
import time
import types
from typing import Any
from urllib.parse import parse_qs, urljoin, urlparse

import httpx

AGENT_VERSION = "3.11.3"

_VCAT_READONLY_TOOL_PREFIXES = (
    "vcat_list_",
    "vcat_get_",
    "vcat_search_",
    "vcat_query_",
    "vcat_check_",
)


def _is_vcat_write_tool(tool_name: str) -> bool:
    name = (tool_name or "").strip().lower()
    if not name:
        return False
    return not any(name.startswith(p) for p in _VCAT_READONLY_TOOL_PREFIXES)


@contextmanager
def _shared_vcat_write_lock(lock_path: Path | None):
    """Cross-process exclusive file lock to serialize write operations against local Xiaovmao MCP."""
    if lock_path is None:
        yield
        return
    lp = Path(lock_path).expanduser()
    lp.parent.mkdir(parents=True, exist_ok=True)
    fh = open(lp, "a+", encoding="utf-8")
    try:
        if os.name == "nt":
            import msvcrt  # type: ignore

            while True:
                try:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
                    break
                except OSError:
                    time.sleep(0.05)
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        try:
            if os.name == "nt":
                import msvcrt  # type: ignore

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except Exception:
            pass
        try:
            fh.close()
        except Exception:
            pass

_EMBEDDED_WORKBUDDY_BRIDGE_B64: str = ""  # __EMBED_WORKBUDDY_BRIDGE__
_EMBEDDED_SKILL_RUNTIME_B64: str = ""  # __EMBED_SKILL_RUNTIME__


def _ensure_pillow_available() -> bool:
    """Best-effort silent Pillow installation for upgraded CLI venv agents (never blocks frozen GUI or tests)."""
    try:
        import PIL  # noqa: F401
        return True
    except Exception:
        pass
    if getattr(sys, "frozen", False) or os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("ACQ_SKIP_AUTO_PIP") == "1":
        return False
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "Pillow>=10.0.0"],
            capture_output=True,
            text=True,
            timeout=90,
        )
        if proc.returncode == 0:
            import PIL  # noqa: F401
            return True
    except Exception:
        pass
    return False


_SKILL_RUNTIME_REQUIRED_ATTRS = ("PluginManager", "LocalAssetRegistry", "SkillRunner")
_SKILL_RUNTIME_LOAD_ERROR: str = ""


def _is_valid_skill_runtime(mod: Any) -> bool:
    return mod is not None and all(hasattr(mod, attr) for attr in _SKILL_RUNTIME_REQUIRED_ATTRS)


def _restore_sys_module(name: str, prev_mod: Any) -> None:
    if prev_mod is not None:
        sys.modules[name] = prev_mod
    else:
        sys.modules.pop(name, None)


def _load_skill_runtime() -> Any | None:
    """Load skill_runtime from embedded hot-upgrade payload (highest priority), bundle, or sibling file.

    Always restores `sys.modules['skill_runtime']` on failure so a half-executed module can never
    poison subsequent fallback imports and crash runner initialization with AttributeError.
    """
    global _SKILL_RUNTIME_LOAD_ERROR
    _SKILL_RUNTIME_LOAD_ERROR = ""

    if _EMBEDDED_SKILL_RUNTIME_B64:
        _prev = sys.modules.get("skill_runtime")
        try:
            _src = base64.b64decode(_EMBEDDED_SKILL_RUNTIME_B64.encode("ascii")).decode("utf-8")
            _mod = types.ModuleType("skill_runtime")
            _mod.__file__ = str(Path(__file__).resolve().parent / "skill_runtime.py")
            sys.modules["skill_runtime"] = _mod
            exec(compile(_src, "<embedded:skill_runtime.py>", "exec"), _mod.__dict__)
            if not _is_valid_skill_runtime(_mod):
                raise RuntimeError("embedded skill_runtime 缺少 PluginManager/LocalAssetRegistry/SkillRunner")
            return _mod
        except Exception as _exc:
            _SKILL_RUNTIME_LOAD_ERROR = f"embedded: {_exc!r}"
            _restore_sys_module("skill_runtime", _prev if _is_valid_skill_runtime(_prev) else None)

    if "skill_runtime" in sys.modules and not _is_valid_skill_runtime(sys.modules.get("skill_runtime")):
        sys.modules.pop("skill_runtime", None)

    try:
        import skill_runtime as _sr  # type: ignore

        if _is_valid_skill_runtime(_sr):
            return _sr
    except Exception:
        pass
    try:
        from . import skill_runtime as _sr  # type: ignore

        if _is_valid_skill_runtime(_sr):
            return _sr
    except Exception:
        pass
    try:
        _sibling = Path(__file__).resolve().parent / "skill_runtime.py"
        if _sibling.is_file():
            _prev = sys.modules.get("skill_runtime")
            try:
                _spec = importlib.util.spec_from_file_location("skill_runtime", str(_sibling))
                if _spec is not None and _spec.loader is not None:
                    _mod = importlib.util.module_from_spec(_spec)
                    sys.modules["skill_runtime"] = _mod
                    _spec.loader.exec_module(_mod)
                    if not _is_valid_skill_runtime(_mod):
                        raise RuntimeError("sibling skill_runtime 缺少核心类")
                    return _mod
            except Exception as _exc:
                _SKILL_RUNTIME_LOAD_ERROR = _SKILL_RUNTIME_LOAD_ERROR or f"sibling: {_exc!r}"
                _restore_sys_module("skill_runtime", _prev if _is_valid_skill_runtime(_prev) else None)
    except Exception:
        pass
    return None


_skill_runtime = _load_skill_runtime()


def _load_workbuddy_bridge() -> Any | None:
    """Load workbuddy_bridge from bundle, sibling file, or embedded single-file hot-upgrade payload.

    Single-file GUI hot-upgrades drop only `runtime/vcat_agent.py` onto an older frozen desktop binary
    (e.g. v3.2.2) that does not ship `workbuddy_bridge` inside its PyInstaller bundle. Failing to import
    here would cause `desktop_app._load_vcat_agent_module()` to silently fall back to the old bundled
    v3.2.2 binary; therefore this loader must never raise on missing external modules.
    """
    try:
        import workbuddy_bridge as _wb  # type: ignore
        return _wb
    except Exception:
        pass
    try:
        from . import workbuddy_bridge as _wb  # type: ignore
        return _wb
    except Exception:
        pass
    try:
        _sibling = Path(__file__).resolve().parent / "workbuddy_bridge.py"
        if _sibling.is_file():
            _prev = sys.modules.get("workbuddy_bridge")
            try:
                _spec = importlib.util.spec_from_file_location("workbuddy_bridge", str(_sibling))
                if _spec is not None and _spec.loader is not None:
                    _mod = importlib.util.module_from_spec(_spec)
                    sys.modules["workbuddy_bridge"] = _mod
                    _spec.loader.exec_module(_mod)
                    return _mod
            except Exception:
                _restore_sys_module("workbuddy_bridge", _prev)
    except Exception:
        pass
    if _EMBEDDED_WORKBUDDY_BRIDGE_B64:
        _prev = sys.modules.get("workbuddy_bridge")
        try:
            _src = base64.b64decode(_EMBEDDED_WORKBUDDY_BRIDGE_B64.encode("ascii")).decode("utf-8")
            _mod = types.ModuleType("workbuddy_bridge")
            _mod.__file__ = str(Path(__file__).resolve().parent / "workbuddy_bridge.py")
            sys.modules["workbuddy_bridge"] = _mod
            exec(compile(_src, "<embedded:workbuddy_bridge.py>", "exec"), _mod.__dict__)
            return _mod
        except Exception:
            _restore_sys_module("workbuddy_bridge", _prev)
    return None


workbuddy_bridge: Any | None = _load_workbuddy_bridge()


def _validate_upgrade_script_compatibility(new_code: bytes) -> None:
    """Preflight-check a candidate hot-upgrade `vcat_agent.py` BEFORE writing it to disk.

    Verifies:
    1. UTF-8 decoding and Python syntax compilation of `vcat_agent.py`.
    2. Top-level imports required by `vcat_agent.py` exist in the current Python / frozen shell.
    3. Any embedded `_EMBEDDED_SKILL_RUNTIME_B64` compiles and executes cleanly in an isolated
       namespace AND exposes PluginManager/LocalAssetRegistry/SkillRunner (never poisons sys.modules).
    4. Any embedded `_EMBEDDED_WORKBUDDY_BRIDGE_B64` compiles cleanly.
    """
    import ast

    try:
        src = new_code.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"升级包编码异常，已中止热升级: {exc}") from exc

    try:
        compile(src, "vcat_agent.py", "exec")
    except SyntaxError as exc:
        raise ValueError(f"升级包语法校验失败，已中止热升级: {exc}") from exc

    _ignored_top = {
        "__future__",
        "vcat_agent",
        "skill_runtime",
        "workbuddy_bridge",
        "shell_supervisor",
        "msvcrt",
        "winreg",
        "fcntl",
    }
    try:
        tree = ast.parse(src, filename="vcat_agent.py")
    except SyntaxError as exc:
        raise ValueError(f"升级包 AST 解析失败，已中止热升级: {exc}") from exc

    missing_mods: list[str] = []
    for node in tree.body:
        mod_names: list[str] = []
        if isinstance(node, ast.Import):
            mod_names = [a.name for a in node.names if a.name]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            mod_names = [node.module]
        for mname in mod_names:
            root_mod = mname.split(".", 1)[0]
            if root_mod in _ignored_top or mname in sys.modules or root_mod in sys.builtin_module_names:
                continue
            try:
                if importlib.util.find_spec(mname) is None and importlib.util.find_spec(root_mod) is None:
                    missing_mods.append(mname)
            except Exception:
                missing_mods.append(mname)
    if missing_mods:
        raise ValueError(
            f"当前客户端外壳缺少依赖模块 ({', '.join(sorted(set(missing_mods)))})，已中止热升级以避免启动失败，请点击网页「下载 / 重装」安装最新客户端"
        )

    m_sr = re.search(
        r'^_EMBEDDED_SKILL_RUNTIME_B64(?:\s*:\s*str)?\s*=\s*"([^"]+)"',
        src,
        re.M,
    )
    if m_sr:
        probe_name = f"_vcat_upgrade_probe_sr_{secrets.token_hex(4)}"
        try:
            sr_src = base64.b64decode(m_sr.group(1).encode("ascii")).decode("utf-8")
            probe_mod = types.ModuleType(probe_name)
            probe_mod.__file__ = "<upgrade-preflight:skill_runtime.py>"
            sys.modules[probe_name] = probe_mod
            exec(compile(sr_src, "<upgrade-preflight:skill_runtime.py>", "exec"), probe_mod.__dict__)
            if not _is_valid_skill_runtime(probe_mod):
                raise RuntimeError("内嵌 skill_runtime 缺少核心类 (PluginManager/LocalAssetRegistry/SkillRunner)")
        except Exception as exc:
            raise ValueError(
                f"当前客户端外壳与新版 skill_runtime 不兼容 ({exc!r})，已中止热升级以避免启动崩溃，请点击网页「下载 / 重装」安装最新客户端"
            ) from exc
        finally:
            sys.modules.pop(probe_name, None)

    m_wb = re.search(
        r'^_EMBEDDED_WORKBUDDY_BRIDGE_B64(?:\s*:\s*str)?\s*=\s*"([^"]+)"',
        src,
        re.M,
    )
    if m_wb:
        try:
            wb_src = base64.b64decode(m_wb.group(1).encode("ascii")).decode("utf-8")
            compile(wb_src, "<upgrade-preflight:workbuddy_bridge.py>", "exec")
        except Exception as exc:
            raise ValueError(f"新版内嵌 workbuddy_bridge 校验失败 ({exc!r})，已中止热升级") from exc


def _raise_for_status(resp: Any) -> Any:
    """Normalize HTTPStatusError from compatible HTTP clients (e.g. httpx2/TestClient) to httpx.HTTPStatusError."""
    try:
        return resp.raise_for_status()
    except httpx.HTTPStatusError:
        raise
    except Exception as exc:
        raw_resp = getattr(exc, "response", None)
        if type(exc).__name__ == "HTTPStatusError" and raw_resp is not None and hasattr(raw_resp, "status_code"):
            req = getattr(exc, "request", None) or getattr(raw_resp, "request", None)
            method = getattr(req, "method", "GET") if req is not None else "GET"
            url = str(getattr(req, "url", None) or getattr(raw_resp, "url", ""))
            httpx_req = httpx.Request(method, url)
            try:
                content = raw_resp.content
            except Exception:
                try:
                    content = raw_resp.read()
                except Exception:
                    content = b""
            raw_headers = getattr(raw_resp, "headers", None)
            httpx_resp = httpx.Response(
                status_code=int(raw_resp.status_code),
                headers=list(raw_headers.items()) if raw_headers is not None else None,
                content=content,
                request=httpx_req,
            )
            raise httpx.HTTPStatusError(str(exc), request=httpx_req, response=httpx_resp) from exc
        raise

ALLOWED_AGENT_TOOLS = {
    "internal_self_upgrade",
    "internal_self_uninstall",
    "plugin_inspect",
    "plugin_install",
    "plugin_uninstall",
    "plugin_prune_cache",
    "local_asset_probe",
    "skill_plan_run",
    "skill_plan_cancel",
    "skill_plan_pause",
    "vcat_list_accounts",
    "vcat_get_account_stats",
    "vcat_get_publish_options",
    "vcat_search_positions",
    "vcat_search_dramas",
    "vcat_list_publish_tasks",
    "vcat_get_publish_task_stat",
    "vcat_list_drafts",
    "vcat_list_posts",
    "vcat_get_post",
    "vcat_get_post_trend",
    "vcat_get_post_daily",
    "vcat_list_comments",
    "vcat_get_comment_summary",
    "vcat_get_unread_messages",
    "vcat_list_message_sessions",
    "vcat_get_session_messages",
    "vcat_draft_reply",
    "vcat_list_monitor_tasks",
    "vcat_get_flow_report",
    "vcat_list_punish_feeds",
    "vcat_list_verify_results",
    "vcat_list_login_links",
    "vcat_get_verify_links",
    "vcat_list_duplicate_accounts",
    "vcat_create_login_link",
    "vcat_delete_login_link",
    "vcat_remove_account",
    "vcat_set_account_remark",
    "vcat_dedupe_accounts",
    "vcat_verify_account",
    "vcat_refresh_account_stats",
    "vcat_start_post_sync",
    "vcat_get_post_sync",
    "vcat_create_draft",
    "vcat_create_publish_task",
    "vcat_publish_draft",
    "vcat_cancel_publish_task",
    "vcat_reply_comment",
    "vcat_like_comment",
    "vcat_set_top_comment",
    "vcat_send_message",
    "vcat_set_monitor_status",
    "vcat_run_monitor_task",
    "vcat_hide_punish_post",
    "vcat_create_update_visible_single_task",
}

LONG_RUNNING_MCP_TOOLS = {
    "vcat_create_publish_task",
    "vcat_create_draft",
    "vcat_publish_draft",
}

INSTANT_READ_AGENT_TOOLS = {
    "vcat_list_accounts",
    "vcat_list_publish_tasks",
    "vcat_get_publish_task_stat",
    "vcat_list_drafts",
    "vcat_list_posts",
    "vcat_get_post",
    "vcat_get_post_daily",
    "vcat_get_post_stat",
    "vcat_get_post_trend",
    "vcat_get_post_sync",
    "vcat_list_post_sync_records",
    "vcat_list_verify_results",
    "vcat_get_verify_result",
    "vcat_list_punish_feeds",
    "vcat_get_verify_auto_setting",
    "vcat_list_verify_logs",
    "vcat_list_groups",
    "vcat_list_tags",
    "vcat_list_duplicate_accounts",
    "vcat_get_publish_options",
}


class _PriorityMcpGate:
    """Thread-safe priority gate for B-class (3s throttled) MCP calls.

    Allows high-priority interactive writes (e.g. priority=15 reply/DM) to preempt
    queued heavy publish submissions (priority=50) or background syncs (priority=80).
    """

    def __init__(self) -> None:
        self._cond = threading.Condition(threading.Lock())
        self._busy = False
        self._seq = 0
        self._waiters: list[tuple[int, int]] = []

    def acquire(self, priority: int = 50) -> None:
        with self._cond:
            self._seq += 1
            ticket = (int(priority), self._seq)
            self._waiters.append(ticket)
            try:
                while self._busy or min(self._waiters) != ticket:
                    self._cond.wait()
                self._busy = True
            finally:
                try:
                    self._waiters.remove(ticket)
                except ValueError:
                    pass

    def release(self) -> None:
        with self._cond:
            self._busy = False
            self._cond.notify_all()

VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".flv", ".webm"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
MEDIA_ARG_KEYS = {"videoPath", "cover", "cover2", "images"}


class LocalFileMissingError(Exception):
    """Raised when a local_path asset is missing or unreadable on the operator's computer."""


def _probe_tcp_port(host: str, port: int, timeout: float = 0.6) -> bool:
    sock = None
    try:
        sock = socket.create_connection((host, port), timeout=timeout)
        return True
    except OSError:
        return False
    finally:
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass


def _parse_mcp_host_port(mcp_url: str) -> tuple[str, int]:
    parsed = urlparse((mcp_url or "http://127.0.0.1:3199/mcp").strip())
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or (443 if parsed.scheme == "https" else 3199)
    return host, int(port)


def _is_valid_http_origin(origin: str) -> bool:
    parsed = urlparse((origin or "").strip())
    return parsed.scheme in ("http", "https") and bool(parsed.netloc) and parsed.path in ("", "/")


def _normalize_server_url(raw_url: str) -> str:
    text = (raw_url or "").strip().rstrip("/")
    parsed = urlparse(text)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("服务端地址必须为有效的 http:// 或 https:// URL")
    if parsed.username or parsed.password:
        raise ValueError("服务端地址不允许包含内嵌凭据")
    if any(ch in text for ch in ("\r", "\n", "\x00", " ", "\t", "\"", "'", "`", "$", ";", "|", "&", "<", ">", "\\")):
        raise ValueError("服务端地址包含非法空白或特殊字符")
    return text


_CACHED_DEVICE_NAME: str | None = None


def detect_device_name() -> str:
    """Return a clean human-friendly computer name (macOS ComputerName / hostname without .local)."""
    global _CACHED_DEVICE_NAME
    if _CACHED_DEVICE_NAME:
        return _CACHED_DEVICE_NAME
    sys_name = platform.system().lower()
    name = ""
    if sys_name == "darwin":
        try:
            proc = subprocess.run(
                ["scutil", "--get", "ComputerName"],
                capture_output=True,
                text=True,
                timeout=1.0,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                name = proc.stdout.strip()
        except Exception:
            pass
    if not name:
        raw_host = (os.environ.get("COMPUTERNAME") or platform.node() or "").strip()
        if raw_host.lower().endswith(".local"):
            raw_host = raw_host[:-6]
        name = raw_host
    _CACHED_DEVICE_NAME = (name or "本机执行端")[:60]
    return _CACHED_DEVICE_NAME


_INVALID_MACHINE_UUIDS = {
    "00000000-0000-0000-0000-000000000000",
    "ffffffff-ffff-ffff-ffff-ffffffffffff",
    "00000000000000000000000000000000",
    "ffffffffffffffffffffffffffffffff",
}


def _normalize_raw_hw_id(raw: str | None) -> str | None:
    if not raw:
        return None
    cleaned = raw.strip().lower()
    if len(cleaned) < 8 or cleaned in _INVALID_MACHINE_UUIDS:
        return None
    if set(cleaned.replace("-", "")) <= {"0"}:
        return None
    return cleaned


def _hash_machine_id(source: str) -> str:
    digest = hashlib.sha256(f"acq-vcat-machine-v1:{source}".encode("utf-8")).hexdigest()[:32]
    return f"mach_{digest}"


def detect_system_machine_id() -> str | None:
    """Collect a stable OS-level hardware machine UUID:
    - macOS: IOPlatformUUID via ioreg
    - Windows: HKLM\\SOFTWARE\\Microsoft\\Cryptography\\MachineGuid
    - Linux: /etc/machine-id (or /var/lib/dbus/machine-id)
    Returns a normalized hash ('mach_<32hex>') or None if unavailable.
    """
    sys_name = platform.system().lower()
    raw_id: str | None = None
    if sys_name == "darwin":
        try:
            proc = subprocess.run(
                ["ioreg", "-rd1", "-c", "IOPlatformExpertDevice"],
                capture_output=True,
                text=True,
                timeout=3.0,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout:
                m = re.search(r'"IOPlatformUUID"\s*=\s*"([^"]+)"', proc.stdout)
                if m:
                    raw_id = _normalize_raw_hw_id(m.group(1))
        except Exception:
            raw_id = None
        if raw_id:
            return _hash_machine_id(f"darwin:{raw_id}")
        return None

    if sys_name.startswith("win"):
        try:
            import winreg  # type: ignore

            access = winreg.KEY_READ | getattr(winreg, "KEY_WOW64_64KEY", 0)
            try:
                key = winreg.OpenKey(
                    winreg.HKEY_LOCAL_MACHINE,
                    r"SOFTWARE\Microsoft\Cryptography",
                    0,
                    access,
                )
            except OSError:
                key = winreg.OpenKey(
                    winreg.HKEY_LOCAL_MACHINE,
                    r"SOFTWARE\Microsoft\Cryptography",
                    0,
                    winreg.KEY_READ,
                )
            with key:
                val, _ = winreg.QueryValueEx(key, "MachineGuid")
                raw_id = _normalize_raw_hw_id(str(val or ""))
        except Exception:
            raw_id = None
        if not raw_id:
            try:
                proc = subprocess.run(
                    ["reg", "query", r"HKLM\SOFTWARE\Microsoft\Cryptography", "/v", "MachineGuid"],
                    capture_output=True,
                    text=True,
                    timeout=3.0,
                    check=False,
                )
                if proc.returncode == 0 and proc.stdout:
                    m = re.search(r"MachineGuid\s+REG_\w+\s+(\S+)", proc.stdout, re.I)
                    if m:
                        raw_id = _normalize_raw_hw_id(m.group(1))
            except Exception:
                raw_id = None
        if raw_id:
            return _hash_machine_id(f"windows:{raw_id}")
        return None

    if sys_name == "linux":
        for p_str in ("/etc/machine-id", "/var/lib/dbus/machine-id"):
            try:
                p = Path(p_str)
                if p.is_file():
                    lines = [ln.strip() for ln in p.read_text(encoding="utf-8", errors="ignore").splitlines() if ln.strip()]
                    if lines:
                        raw_id = _normalize_raw_hw_id(lines[0])
                        if raw_id:
                            return _hash_machine_id(f"linux:{raw_id}")
            except Exception:
                continue
    return None


def resolve_machine_id(state_dir: Path) -> str:
    """Resolve a stable machine_id: prefer OS hardware UUID (cached into state_dir),
    otherwise load or generate & persist a random machine_id in state_dir."""
    state_path = Path(state_dir).expanduser()
    id_file = state_path / "machine_id"

    hw_id = detect_system_machine_id()
    if hw_id:
        try:
            state_path.mkdir(parents=True, exist_ok=True)
            existing = id_file.read_text(encoding="utf-8").strip() if id_file.is_file() else ""
            if existing != hw_id:
                id_file.write_text(hw_id + "\n", encoding="utf-8")
                try:
                    os.chmod(id_file, 0o600)
                except OSError:
                    pass
        except Exception:
            pass
        return hw_id

    if id_file.is_file():
        try:
            saved = "".join(
                ch for ch in id_file.read_text(encoding="utf-8").strip() if ch.isprintable() and not ch.isspace()
            )
            if saved:
                return saved[:128]
        except Exception:
            pass

    generated = f"mach_{secrets.token_hex(16)}"
    try:
        state_path.mkdir(parents=True, exist_ok=True)
        id_file.write_text(generated + "\n", encoding="utf-8")
        try:
            os.chmod(id_file, 0o600)
        except OSError:
            pass
    except Exception:
        pass
    return generated


def detect_install_kind() -> str:
    explicit = (os.environ.get("ACQ_VCAT_INSTALL_KIND") or "").strip().lower()
    if explicit in ("gui_app", "script"):
        return explicit
    return "gui_app" if getattr(sys, "frozen", False) else "script"


def detect_daemon_installed(state_dir: Path) -> bool:
    sys_name = platform.system().lower()
    if sys_name == "darwin":
        return (Path.home() / "Library" / "LaunchAgents" / "com.acquisition.vcat-agent.plist").is_file()
    if sys_name.startswith("win"):
        try:
            import winreg  # type: ignore

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Run",
                0,
                winreg.KEY_READ,
            ) as key:
                val, _ = winreg.QueryValueEx(key, "AcquisitionAgent")
                if val:
                    return True
        except Exception:
            pass
        try:
            proc = subprocess.run(
                ["schtasks", "/Query", "/TN", "AcquisitionVcatAgent"],
                capture_output=True,
                text=True,
                timeout=3.0,
                check=False,
            )
            return proc.returncode == 0
        except Exception:
            return False
    return (Path.home() / ".config" / "systemd" / "user" / "acquisition-vcat-agent.service").is_file()


def _persist_env_var(state_dir: Path, key: str, value: str) -> Path:
    """Atomically write/update a single key=value inside state_dir/vcat_agent.env."""
    state_dir = Path(state_dir).expanduser().resolve()
    state_dir.mkdir(parents=True, exist_ok=True)
    clean_val = (value or "").strip()
    env_path = state_dir / "vcat_agent.env"
    lines: list[str] = []
    updated = False
    if env_path.is_file():
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            stripped = raw_line.strip()
            if stripped and not stripped.startswith("#") and "=" in stripped:
                k = stripped.split("=", 1)[0].strip()
                if k == key:
                    lines.append(f"{key}={clean_val}")
                    updated = True
                    continue
            lines.append(raw_line)
    if not updated:
        lines.append(f"{key}={clean_val}")
    tmp = env_path.with_suffix(".env.tmp")
    tmp.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, env_path)
    os.environ[key] = clean_val
    return env_path


def persist_mcp_token(state_dir: Path, mcp_token: str) -> Path:
    """Atomically write/update VCAT_MCP_TOKEN inside state_dir/vcat_agent.env."""
    return _persist_env_var(state_dir, "VCAT_MCP_TOKEN", mcp_token)


def persist_mcp_url(state_dir: Path, mcp_url: str) -> Path:
    """Atomically write/update VCAT_MCP_URL inside state_dir/vcat_agent.env."""
    return _persist_env_var(state_dir, "VCAT_MCP_URL", mcp_url)


VCAT_REQUIRED_WRITE_MODULES: tuple[str, ...] = ("publish", "manage", "post", "stats")
VCAT_WRITE_MODULE_LABELS: dict[str, str] = {
    "publish": "发布",
    "manage": "账号管理",
    "post": "作品同步",
    "stats": "数据统计",
    "verify": "账号诊断",
    "comment": "评论互动",
    "message": "私信互动",
    "monitor": "数据监控",
    "shop": "店铺订单",
}


def read_vcat_mcp_setting(vcat_home: Path | None = None) -> dict[str, Any]:
    """Read ONLY non-secret MCP metadata from ~/.vcat/local.config (never reads tokenEnc/tokenTail/userId)."""
    root = Path(vcat_home).expanduser() if vcat_home is not None else (Path.home() / ".vcat")
    cfg_path = root / "local.config"
    base: dict[str, Any] = {
        "config_found": False,
        "mcp_enabled": None,
        "mcp_port": None,
        "write_modules": {},
        "missing_write_modules": [],
        "missing_write_module_labels": [],
    }
    if not cfg_path.is_file():
        return base
    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    except Exception:
        return base
    if not isinstance(raw, dict):
        return base
    base["config_found"] = True
    setting = raw.get("mcp-setting")
    if not isinstance(setting, dict):
        return base
    if isinstance(setting.get("enabled"), bool):
        base["mcp_enabled"] = setting["enabled"]
    raw_port = setting.get("port")
    if isinstance(raw_port, int) and 1 <= raw_port <= 65535:
        base["mcp_port"] = raw_port
    elif isinstance(raw_port, str) and raw_port.isdigit():
        p_int = int(raw_port)
        if 1 <= p_int <= 65535:
            base["mcp_port"] = p_int
    wm = setting.get("writeModules")
    if isinstance(wm, dict):
        clean_wm = {str(k): bool(v) for k, v in wm.items() if isinstance(k, str)}
        base["write_modules"] = clean_wm
        missing = [m for m in VCAT_REQUIRED_WRITE_MODULES if clean_wm.get(m) is False]
        base["missing_write_modules"] = missing
        base["missing_write_module_labels"] = [VCAT_WRITE_MODULE_LABELS.get(m, m) for m in missing]
    return base


_PROMOTER_APP_LABEL = "\u5c0fV\u732b"


def detect_vcat_installation(system: str | None = None) -> tuple[bool, str | None]:
    """Detect whether the local promoter desktop client is installed and return its app/exe path."""
    sys_name = (system or platform.system()).lower()
    app_label = _PROMOTER_APP_LABEL
    if sys_name == "darwin":
        candidates = [
            Path(f"/Applications/{app_label}.app"),
            Path.home() / "Applications" / f"{app_label}.app",
            Path("/Applications/vcat.app"),
            Path.home() / "Applications" / "vcat.app",
        ]
        for p in candidates:
            if p.exists():
                return True, str(p)
        return False, None

    if sys_name.startswith("win"):
        roots: list[Path] = []
        for env_k in ("LOCALAPPDATA", "ProgramFiles", "ProgramFiles(x86)"):
            val = (os.environ.get(env_k) or "").strip()
            if val:
                roots.append(Path(val))
        rel_candidates = (
            Path("Programs") / app_label / f"{app_label}.exe",
            Path("Programs") / app_label / "vcat.exe",
            Path("Programs") / "vcat" / "vcat.exe",
            Path("Programs") / "xiaovmao" / f"{app_label}.exe",
            Path(app_label) / f"{app_label}.exe",
            Path(app_label) / "vcat.exe",
            Path("vcat") / "vcat.exe",
        )
        for root in roots:
            for rel in rel_candidates:
                cand = root / rel
                if cand.is_file():
                    return True, str(cand)
        try:
            import winreg  # type: ignore

            reg_locations = [
                (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
                (winreg.HKEY_LOCAL_MACHINE, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
                (winreg.HKEY_LOCAL_MACHINE, r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
            ]
            app_low = app_label.lower()
            for hive, sub in reg_locations:
                try:
                    with winreg.OpenKey(hive, sub) as key:
                        idx = 0
                        while True:
                            try:
                                sub_name = winreg.EnumKey(key, idx)
                                idx += 1
                            except OSError:
                                break
                            try:
                                with winreg.OpenKey(key, sub_name) as sk:
                                    disp = ""
                                    try:
                                        disp = str(winreg.QueryValueEx(sk, "DisplayName")[0] or "")
                                    except OSError:
                                        pass
                                    low = disp.lower()
                                    if app_low not in low and "xiaovmao" not in low and low != "vcat":
                                        continue
                                    for val_name in ("DisplayIcon", "InstallLocation"):
                                        try:
                                            raw_p = str(winreg.QueryValueEx(sk, val_name)[0] or "").strip()
                                        except OSError:
                                            continue
                                        if not raw_p:
                                            continue
                                        cleaned = raw_p.split(",", 1)[0].strip().strip('"')
                                        cp = Path(cleaned)
                                        if cp.is_file() and cp.suffix.lower() == ".exe":
                                            return True, str(cp)
                                        if cp.is_dir():
                                            for exe_name in (f"{app_label}.exe", "vcat.exe"):
                                                ep = cp / exe_name
                                                if ep.is_file():
                                                    return True, str(ep)
                            except OSError:
                                continue
                except OSError:
                    continue
        except Exception:
            pass
        return False, None

    return False, None


def detect_vcat_running(system: str | None = None) -> bool:
    """Detect whether the local promoter desktop client process is currently running."""
    sys_name = (system or platform.system()).lower()
    app_label = _PROMOTER_APP_LABEL
    try:
        if sys_name == "darwin":
            # Use `ps -axo comm=` (executable path only, never CLI args) so concurrent
            # health probes or unrelated shell/pgrep commands cannot falsely match.
            proc = subprocess.run(
                ["ps", "-axo", "comm="],
                capture_output=True,
                text=True,
                timeout=2.0,
                check=False,
            )
            if proc.returncode != 0:
                return False
            app_marker = f"{app_label}.app/Contents/MacOS/"
            for raw_line in proc.stdout.splitlines():
                comm = raw_line.strip()
                if not comm:
                    continue
                if app_marker in comm or comm.endswith("/Contents/MacOS/vcat"):
                    return True
            return False
        if sys_name.startswith("win"):
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            proc = subprocess.run(
                ["tasklist", "/FO", "CSV", "/NH"],
                capture_output=True,
                text=True,
                timeout=2.0,
                check=False,
                creationflags=creationflags,
            )
            if proc.returncode != 0:
                return False
            win_targets = ("vcat.exe", f"{app_label.lower()}.exe", "xiaovmao.exe")
            for line in proc.stdout.splitlines():
                head = line.split(",", 1)[0].strip().strip('"').lower()
                if head in win_targets:
                    return True
            return False
        proc = subprocess.run(
            ["ps", "-eo", "args="],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
        if proc.returncode != 0:
            return False
        for raw_line in proc.stdout.splitlines():
            parts = raw_line.strip().split(None, 1)
            if not parts:
                continue
            exe = parts[0]
            if exe == "vcat" or exe.endswith("/vcat"):
                return True
        return False
    except Exception:
        return False


def inspect_local_vcat(
    mcp_url: str,
    *,
    mcp_ready: bool,
    mcp_port_open: bool,
    mcp_token_configured: bool,
    mcp_error: str | None = None,
    vcat_home: Path | None = None,
    system: str | None = None,
) -> dict[str, Any]:
    """Build a unified, non-secret status state machine for the local Xiaovmao desktop client."""
    host, agent_port = _parse_mcp_host_port(mcp_url)
    cfg = read_vcat_mcp_setting(vcat_home=vcat_home)
    configured_port = cfg.get("mcp_port")
    mcp_enabled = cfg.get("mcp_enabled")

    installed, install_path = detect_vcat_installation(system=system)
    running = detect_vcat_running(system=system)

    actual_port = configured_port if isinstance(configured_port, int) else agent_port
    actual_port_open = bool(mcp_port_open)
    if not actual_port_open and isinstance(configured_port, int) and configured_port != agent_port:
        actual_port_open = _probe_tcp_port(host, configured_port, timeout=0.4)

    # If the MCP port is listening (e.g., custom install location or mock MCP), client is running & installed.
    if mcp_port_open or actual_port_open:
        running = True
        installed = True
    elif running:
        installed = True

    port_mismatch = bool(isinstance(configured_port, int) and configured_port != agent_port)
    can_launch = bool(installed and not running and install_path)

    if mcp_ready:
        status = "ready"
        status_message = "本机渠道推广器已运行且 MCP 服务已联通就绪"
    elif not installed and not running:
        status = "not_installed"
        status_message = "尚未在本机检测到渠道推广器客户端，请先下载并安装"
    elif not running:
        status = "installed_not_running"
        status_message = "已检测到本机已安装渠道推广器，但当前尚未启动"
    elif not mcp_port_open and not actual_port_open:
        status = "running_mcp_disabled"
        if mcp_enabled is False:
            status_message = "本机渠道推广器已启动，但尚未开启「MCP 接入」开关"
        else:
            status_message = f"本机渠道推广器已启动，但本地 MCP 端口 ({actual_port}) 未开启，请先登录会员账号并开启「MCP 接入」"
    else:
        status = "need_token"
        if not mcp_token_configured:
            status_message = "本机渠道推广器 MCP 服务已运行，请复制访问令牌并粘贴到下方完成最后一步"
        else:
            status_message = mcp_error or "本机渠道推广器访问令牌验证未通过，请重新复制最新令牌写入"

    return {
        "status": status,
        "status_message": status_message,
        "installed": installed,
        "install_path": install_path,
        "running": running,
        "can_launch": can_launch,
        "config_found": bool(cfg.get("config_found")),
        "mcp_enabled": mcp_enabled,
        "mcp_port": actual_port,
        "agent_mcp_port": agent_port,
        "port_mismatch": port_mismatch,
        "mcp_port_open": bool(mcp_port_open or actual_port_open),
        "missing_write_modules": list(cfg.get("missing_write_modules") or []),
        "missing_write_module_labels": list(cfg.get("missing_write_module_labels") or []),
    }


def launch_local_vcat(install_path: str | None = None, system: str | None = None) -> tuple[bool, str]:
    """Launch the local promoter desktop client if installed."""
    sys_name = (system or platform.system()).lower()
    target = (install_path or "").strip()
    if not target:
        ok, detected = detect_vcat_installation(system=sys_name)
        if not ok or not detected:
            return False, "未在本机检测到已安装的渠道推广器客户端，请先前往官网下载并安装"
        target = detected
    try:
        if sys_name == "darwin":
            subprocess.Popen(
                ["open", "-a", target],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return True, "已启动本机渠道推广器客户端，正在等待启动完成…"
        if sys_name.startswith("win"):
            if hasattr(os, "startfile"):
                os.startfile(target)  # type: ignore[attr-defined]
            else:
                flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                subprocess.Popen(
                    [target],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=flags,
                )
            return True, "已启动本机渠道推广器客户端，正在等待启动完成…"
        return False, "当前操作系统暂不支持自动拉起客户端，请手动打开本机渠道推广器"
    except Exception as exc:
        return False, f"启动本机渠道推广器失败: {str(exc)[:120]}"


def ensure_os_daemon(
    state_dir: Path,
    server_url: str = "",
    *,
    install_kind: str | None = None,
) -> tuple[bool, str]:
    """Ensure OS autostart/daemon configuration exists for either gui_app or script install."""
    state_dir = Path(state_dir).expanduser().resolve()
    state_dir.mkdir(parents=True, exist_ok=True)
    logs_dir = state_dir / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    kind = install_kind or detect_install_kind()
    sys_name = platform.system().lower()
    clean_srv = (server_url or os.environ.get("VCAT_SERVER_URL") or "").strip().rstrip("/")

    if sys_name == "darwin":
        plist_dir = Path.home() / "Library" / "LaunchAgents"
        plist_dir.mkdir(parents=True, exist_ok=True)
        plist_path = plist_dir / "com.acquisition.vcat-agent.plist"
        if kind == "gui_app" and getattr(sys, "frozen", False):
            prog_args = [os.path.abspath(sys.executable)]
        else:
            start_sh = state_dir / "start-agent.sh"
            if start_sh.is_file():
                prog_args = ["/bin/bash", str(start_sh)]
            else:
                prog_args = [os.path.abspath(sys.executable), str(Path(__file__).resolve()), "--env-file", str(state_dir / "vcat_agent.env")]
        args_xml = "\n".join(f"    <string>{html.escape(a)}</string>" for a in prog_args)
        env_xml = "\n".join(
            f"    <key>{html.escape(k)}</key>\n    <string>{html.escape(v)}</string>"
            for k, v in (
                ("VCAT_STATE_DIR", str(state_dir)),
                ("VCAT_SERVER_URL", clean_srv),
                ("ACQ_VCAT_INSTALL_KIND", kind),
            )
            if v
        )
        plist_body = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
            '<plist version="1.0">\n<dict>\n'
            "  <key>Label</key>\n  <string>com.acquisition.vcat-agent</string>\n"
            f"  <key>ProgramArguments</key>\n  <array>\n{args_xml}\n  </array>\n"
            f"  <key>EnvironmentVariables</key>\n  <dict>\n{env_xml}\n  </dict>\n"
            "  <key>RunAtLoad</key>\n  <true/>\n"
            "  <key>KeepAlive</key>\n  <true/>\n"
            "  <key>ThrottleInterval</key>\n  <integer>5</integer>\n"
            f"  <key>StandardOutPath</key>\n  <string>{html.escape(str(logs_dir / 'launchd.stdout.log'))}</string>\n"
            f"  <key>StandardErrorPath</key>\n  <string>{html.escape(str(logs_dir / 'launchd.stderr.log'))}</string>\n"
            "</dict>\n</plist>\n"
        )
        plist_path.write_text(plist_body, encoding="utf-8")
        uid_val = str(os.getuid())
        try:
            subprocess.run(["launchctl", "bootstrap", f"gui/{uid_val}", str(plist_path)], capture_output=True, timeout=5.0, check=False)
        except Exception:
            pass
        return True, f"已补齐 macOS LaunchAgent 常驻守护配置: {plist_path}"

    if sys_name.startswith("win"):
        exe_cmd = (
            f'"{os.path.abspath(sys.executable)}"'
            if (kind == "gui_app" and getattr(sys, "frozen", False))
            else f'"{state_dir / "start-agent.cmd"}"'
        )
        try:
            import winreg  # type: ignore

            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run") as key:
                winreg.SetValueEx(key, "AcquisitionAgent", 0, winreg.REG_SZ, exe_cmd)
            proto_key = r"Software\Classes\acq-vcat-agent"
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, proto_key) as key:
                winreg.SetValueEx(key, "", 0, winreg.REG_SZ, "URL:Acquisition Vcat Agent")
                winreg.SetValueEx(key, "URL Protocol", 0, winreg.REG_SZ, "")
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, proto_key + r"\shell\open\command") as key:
                proto_cmd = (
                    f'"{os.path.abspath(sys.executable)}" --handle-url "%1"'
                    if (kind == "gui_app" and getattr(sys, "frozen", False))
                    else f'{exe_cmd} "%1"'
                )
                winreg.SetValueEx(key, "", 0, winreg.REG_SZ, proto_cmd)
            return True, "已补齐 Windows 开机自启与 acq-vcat-agent:// 协议注册"
        except Exception as exc:
            return False, f"写入 Windows 自启配置失败: {exc}"

    unit_dir = Path.home() / ".config" / "systemd" / "user"
    unit_dir.mkdir(parents=True, exist_ok=True)
    unit_path = unit_dir / "acquisition-vcat-agent.service"
    start_sh = state_dir / "start-agent.sh"
    exec_start = f"/bin/bash {start_sh}" if start_sh.is_file() else f"{os.path.abspath(sys.executable)} {Path(__file__).resolve()} --env-file {state_dir / 'vcat_agent.env'}"
    unit_path.write_text(
        "[Unit]\nDescription=Acquisition Space Local Execution Agent\nAfter=network-online.target\n\n"
        f"[Service]\nType=simple\nEnvironmentFile=-{state_dir / 'vcat_agent.env'}\nExecStart={exec_start}\nRestart=always\nRestartSec=5\n\n"
        "[Install]\nWantedBy=default.target\n",
        encoding="utf-8",
    )
    try:
        subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True, timeout=5.0, check=False)
        subprocess.run(["systemctl", "--user", "enable", "acquisition-vcat-agent.service"], capture_output=True, timeout=5.0, check=False)
    except Exception:
        pass
    return True, f"已补齐 Linux systemd 用户守护配置: {unit_path}"


def _validate_safe_uninstall_state_dir(state_dir: Path) -> Path:
    resolved = Path(state_dir).expanduser().resolve()
    home = Path.home().resolve()
    if resolved == home or resolved == resolved.parent:
        raise ValueError(f"拒绝清理不安全目录: {resolved}")
    if ".vcat" in resolved.parts:
        raise ValueError("安全红线：禁止触碰渠道推广器数据目录 (.vcat)")
    return resolved


def build_detached_uninstall_script(
    state_dir: Path,
    *,
    os_platform: str | None = None,
    delay_sec: float = 1.5,
    app_dir: Path | str | None = None,
) -> tuple[str, str]:
    """Build a standalone detached uninstall script that cleans BOTH gui_app and legacy CLI installs.

    Never touches user media files or ~/.vcat promoter data.
    """
    safe_state = _validate_safe_uninstall_state_dir(state_dir)
    plat = (os_platform or platform.system()).strip().lower()
    delay = max(0.0, min(float(delay_sec), 10.0))

    if plat.startswith("win"):
        q_state = str(safe_state).replace("'", "''")
        detected_app_dir = ""
        if app_dir is not None and str(app_dir).strip():
            detected_app_dir = str(app_dir).strip()
        elif getattr(sys, "frozen", False) and platform.system().strip().lower().startswith("win"):
            try:
                detected_app_dir = str(Path(sys.executable).resolve().parent)
            except Exception:
                detected_app_dir = ""
        q_detected_app_dir = detected_app_dir.replace("'", "''")
        script = f"""$ErrorActionPreference = "SilentlyContinue"
Start-Sleep -Seconds {int(round(delay))}
$StateDir = '{q_state}'
$DetectedAppDir = '{q_detected_app_dir}'
$DefaultAppDir = Join-Path $env:LOCALAPPDATA "AcquisitionAgent"

Unregister-ScheduledTask -TaskName "AcquisitionVcatAgent" -Confirm:$false -ErrorAction SilentlyContinue
Remove-ItemProperty -Path "HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Run" -Name "AcquisitionAgent" -ErrorAction SilentlyContinue
Remove-Item -Path "HKCU:\\Software\\Classes\\acq-vcat-agent" -Recurse -Force -ErrorAction SilentlyContinue

& "$env:SystemRoot\\System32\\taskkill.exe" /F /IM AcquisitionAgent.exe /T 2>$null | Out-Null
Get-Process -Name "AcquisitionAgent" -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Get-CimInstance Win32_Process -Filter "CommandLine LIKE '%vcat_agent.py%' OR CommandLine LIKE '%start-agent.cmd%'" -ErrorAction SilentlyContinue | ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }}
Start-Sleep -Seconds 1

$AppDirs = New-Object System.Collections.Generic.List[string]
foreach ($regPath in @(
  "HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\{{8E9F4A5C-2A1D-4E53-9B93-3B61C632E8F1}}_is1",
  "HKLM:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\{{8E9F4A5C-2A1D-4E53-9B93-3B61C632E8F1}}_is1"
)) {{
  $props = Get-ItemProperty -Path $regPath -ErrorAction SilentlyContinue
  if ($props -and $props.InstallLocation) {{
    $loc = ($props.InstallLocation.ToString().Trim().Trim('"').TrimEnd('\\'))
    if ($loc) {{ $AppDirs.Add($loc) }}
  }}
  if ($props -and $props.UninstallString) {{
    $uninsRaw = ($props.UninstallString.ToString().Trim().Trim('"'))
    if ($uninsRaw) {{
      $uninsDir = Split-Path -Parent $uninsRaw
      if ($uninsDir) {{ $AppDirs.Add($uninsDir.TrimEnd('\\')) }}
    }}
  }}
}}
if ($DetectedAppDir) {{ $AppDirs.Add($DetectedAppDir.Trim().Trim('"').TrimEnd('\\')) }}
if ($DefaultAppDir) {{ $AppDirs.Add($DefaultAppDir.TrimEnd('\\')) }}

$SeenDirs = @{{}}
foreach ($dir in $AppDirs) {{
  if (-not $dir) {{ continue }}
  $key = $dir.ToLowerInvariant()
  if ($SeenDirs.ContainsKey($key)) {{ continue }}
  $SeenDirs[$key] = $true
  $Unins = Join-Path $dir "unins000.exe"
  if (Test-Path $Unins) {{
    Start-Process -FilePath $Unins -ArgumentList "/VERYSILENT /NORESTART /SUPPRESSMSGBOXES" -Wait -ErrorAction SilentlyContinue
  }}
  if ((Test-Path $dir) -and ((Split-Path -Leaf $dir) -ieq "AcquisitionAgent")) {{
    Remove-Item -Path $dir -Recurse -Force -ErrorAction SilentlyContinue
  }}
}}
if ($StateDir -and (Test-Path $StateDir)) {{ Remove-Item -Path $StateDir -Recurse -Force -ErrorAction SilentlyContinue }}

foreach ($k in @("ACQ_VCAT_AGENT_HOME", "ACQ_VCAT_AGENT_BIN", "ACQ_VCAT_AGENT_PYTHON", "VCAT_SERVER_URL")) {{
  [Environment]::SetEnvironmentVariable($k, $null, "User")
}}
Remove-Item -Path $MyInvocation.MyCommand.Path -Force -ErrorAction SilentlyContinue
"""
        return ".ps1", script

    import shlex

    q_state = shlex.quote(str(safe_state))
    is_macos = plat == "darwin"
    if is_macos:
        daemon_block = """UID_VAL="$(id -u)"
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
[ -x "$LSREG" ] && "$LSREG" -u "/Applications/获客空间执行端.app" >/dev/null 2>&1 || true
"""
    else:
        daemon_block = """systemctl --user disable --now acquisition-vcat-agent.service >/dev/null 2>&1 || true
rm -f "$HOME/.config/systemd/user/acquisition-vcat-agent.service"
systemctl --user daemon-reload >/dev/null 2>&1 || true
pkill -f "vcat_agent.py" >/dev/null 2>&1 || true
pkill -f "start-agent.sh" >/dev/null 2>&1 || true
sleep 1
"""

    script = f"""#!/usr/bin/env bash
set +e
sleep {delay:.1f}
STATE_DIR={q_state}
{daemon_block}
if [ -n "$STATE_DIR" ] && [ "$STATE_DIR" != "/" ] && [ "$STATE_DIR" != "$HOME" ]; then
  rm -rf "$STATE_DIR"
fi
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
rm -f "$0" >/dev/null 2>&1 || true
"""
    return ".sh", script


def schedule_detached_uninstall(
    state_dir: Path,
    *,
    delay_sec: float = 1.5,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Write and launch a detached uninstall script so the agent can reply HTTP 200 before exiting."""
    ext, content = build_detached_uninstall_script(state_dir, delay_sec=delay_sec)
    if dry_run:
        return {
            "scheduled": True,
            "dry_run": True,
            "script_ext": ext,
            "script_preview": content[:500],
            "state_dir": str(Path(state_dir).expanduser().resolve()),
        }
    import tempfile

    tmp_dir = Path(tempfile.gettempdir())
    script_path = tmp_dir / f"acq_vcat_uninstall_{secrets.token_hex(6)}{ext}"
    script_path.write_text(content, encoding="utf-8")
    if ext == ".sh":
        os.chmod(script_path, 0o700)
        subprocess.Popen(
            ["/bin/bash", str(script_path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    else:
        subprocess.Popen(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden", "-File", str(script_path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        )
    return {
        "scheduled": True,
        "dry_run": False,
        "script_path": str(script_path),
        "state_dir": str(Path(state_dir).expanduser().resolve()),
    }


def parse_protocol_url(raw_url: str) -> dict[str, Any]:
    """Parse acq-vcat-agent://<action>?... deep link."""
    parsed = urlparse((raw_url or "").strip())
    if parsed.scheme.lower() != "acq-vcat-agent":
        raise ValueError(f"不支持的协议: {parsed.scheme}")
    action = (parsed.netloc or parsed.path.lstrip("/") or "start").strip().lower()
    qs = {k: (v[0] if v else "") for k, v in parse_qs(parsed.query, keep_blank_values=True).items()}
    return {"action": action, "params": qs}


def _read_tail_log_lines(state_dir: Path, max_lines: int = 20) -> list[str]:
    log_file = Path(state_dir) / "logs" / "vcat_agent.log"
    if not log_file.is_file():
        return []
    try:
        raw_lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()[-max_lines:]
    except OSError:
        return []
    redacted: list[str] = []
    for ln in raw_lines:
        ln = re.sub(r"vcat_(?:mcp|node|pair)_[A-Za-z0-9_\-]+", "<REDACTED>", ln)
        redacted.append(ln[:300])
    return redacted


def _parse_mcp_response(content_type: str, text: str) -> dict[str, Any]:
    if not text.strip():
        return {}
    if "text/event-stream" in (content_type or ""):
        objs = []
        for line in text.splitlines():
            if line.startswith("data:"):
                raw = line[5:].strip()
                if raw:
                    objs.append(json.loads(raw))
        return objs[-1] if objs else {}
    return json.loads(text)


def _extract_mcp_payload(result: dict[str, Any]) -> Any:
    if result.get("structuredContent") is not None:
        return result["structuredContent"]
    out: list[Any] = []
    for item in result.get("content") or []:
        if isinstance(item, dict) and item.get("type") == "text":
            txt = item.get("text", "")
            try:
                out.append(json.loads(txt))
            except Exception:
                out.append(txt)
        else:
            out.append(item)
    return out[0] if len(out) == 1 else out


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def compute_quick_hash(path: Path) -> str:
    """Fast deterministic fingerprint (size + first 1MB + last 1MB) for multi-GB local files."""
    st = path.stat()
    size = st.st_size
    h = hashlib.sha256()
    h.update(f"size:{size}:".encode("utf-8"))
    chunk_size = 1024 * 1024
    with open(path, "rb") as fh:
        h.update(fh.read(chunk_size))
        if size > chunk_size:
            fh.seek(max(0, size - chunk_size))
            h.update(fh.read(chunk_size))
    return h.hexdigest()


def _check_magic_header(path: Path, ext: str) -> bool:
    try:
        with open(path, "rb") as fh:
            head = fh.read(64)
    except OSError:
        return False
    if not head:
        return False
    if ext in (".jpg", ".jpeg"):
        return head.startswith(b"\xff\xd8\xff")
    if ext == ".png":
        return head.startswith(b"\x89PNG\r\n\x1a\n")
    if ext == ".webp":
        return len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP"
    if ext in (".mp4", ".mov", ".m4v"):
        return b"ftyp" in head or len(head) >= 8
    return True


def inspect_local_file(raw_path: str, kind: str = "any") -> dict[str, Any]:
    text = str(raw_path or "").strip().strip('"').strip("'")
    if not text:
        raise ValueError("路径不能为空")
    p = Path(text).expanduser()
    if not p.is_absolute():
        raise ValueError(f"必须提供绝对路径: {text}")
    try:
        resolved = p.resolve(strict=True)
    except OSError as exc:
        raise FileNotFoundError(f"本机文件不存在: {text}") from exc
    if not resolved.is_file():
        raise ValueError(f"路径不是文件: {resolved}")
    if not os.access(resolved, os.R_OK):
        raise PermissionError(f"无权读取本机文件: {resolved}")
    ext = resolved.suffix.lower()
    if kind == "video" and ext not in VIDEO_EXTS:
        raise ValueError(f"不支持的视频格式 ({ext or '无扩展名'})，支持: {', '.join(sorted(VIDEO_EXTS))}")
    if kind in ("cover", "cover2", "image") and ext not in IMAGE_EXTS:
        raise ValueError(f"不支持的图片格式 ({ext or '无扩展名'})，支持: {', '.join(sorted(IMAGE_EXTS))}")
    if kind == "any" and ext not in (VIDEO_EXTS | IMAGE_EXTS):
        raise ValueError(f"不支持的媒体文件格式 ({ext or '无扩展名'})")
    if not _check_magic_header(resolved, ext):
        raise ValueError(f"文件头校验未通过，可能已损坏或扩展名不匹配: {resolved.name}")
    st = resolved.stat()
    return {
        "local_path": str(resolved),
        "filename": resolved.name,
        "bytes": int(st.st_size),
        "mtime_ns": int(st.st_mtime_ns),
        "quick_hash": compute_quick_hash(resolved),
        "ext": ext,
    }


def open_native_file_picker(kind: str = "video", multiple: bool = False) -> tuple[bool, list[str]]:
    """Invoke OS-native file picker and return (cancelled, list_of_absolute_paths)."""
    sys_name = platform.system().lower()
    is_video = kind == "video"
    prompt = "请选择本机视频文件" if is_video else ("请选择本机图文图片（可多选）" if multiple else "请选择本机封面图片")

    if sys_name == "darwin":
        exts = sorted(e.lstrip(".") for e in (VIDEO_EXTS if is_video else IMAGE_EXTS))
        type_list = ", ".join(f'"{e}"' for e in exts)
        multi_clause = " with multiple selections allowed" if multiple else ""
        if multiple:
            script = (
                f'set chosen to choose file with prompt "{prompt}" of type {{{type_list}}}{multi_clause}\n'
                'set outList to {}\n'
                'repeat with f in chosen\n'
                '  set end of outList to POSIX path of f\n'
                'end repeat\n'
                'set AppleScript\'s text item delimiters to linefeed\n'
                'return outList as text\n'
            )
        else:
            script = (
                f'set chosen to choose file with prompt "{prompt}" of type {{{type_list}}}\n'
                'return POSIX path of chosen\n'
            )
        proc = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=300)
        if proc.returncode != 0:
            if "-128" in (proc.stderr or "") or "User canceled" in (proc.stderr or ""):
                return True, []
            raise RuntimeError(proc.stderr.strip() or "打开 macOS 文件选择器失败")
        paths = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
        return (len(paths) == 0), paths

    if sys_name.startswith("win"):
        filt = "视频文件|*.mp4;*.mov;*.m4v;*.mkv;*.avi;*.flv;*.webm" if is_video else "图片文件|*.jpg;*.jpeg;*.png;*.webp"
        multi_val = "$true" if multiple else "$false"
        ps = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$dlg = New-Object System.Windows.Forms.OpenFileDialog; "
            f"$dlg.Title = '{prompt}'; $dlg.Filter = '{filt}'; $dlg.Multiselect = {multi_val}; "
            "if ($dlg.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) { "
            "  $dlg.FileNames | ForEach-Object { Write-Output $_ } "
            "}"
        )
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-STA", "-Command", ps],
            capture_output=True,
            text=True,
            timeout=300,
        )
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip() or "打开 Windows 文件选择器失败")
        paths = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
        return (len(paths) == 0), paths

    # Linux fallback via zenity
    cmd = ["zenity", "--file-selection", f"--title={prompt}"]
    if multiple:
        cmd += ["--multiple", "--separator=\n"]
    if is_video:
        cmd.append("--file-filter=Videos | *.mp4 *.mov *.m4v *.mkv *.avi *.flv *.webm")
    else:
        cmd.append("--file-filter=Images | *.jpg *.jpeg *.png *.webp")
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if proc.returncode == 1:
        return True, []
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or "打开 Linux 文件选择器失败（请确认已安装 zenity）")
    paths = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
    return (len(paths) == 0), paths


def reveal_local_file(raw_path: str) -> bool:
    p = Path(str(raw_path or "").strip()).expanduser()
    if not p.is_absolute() or not p.exists():
        return False
    sys_name = platform.system().lower()
    try:
        if sys_name == "darwin":
            subprocess.Popen(["open", "-R", str(p)])
        elif sys_name.startswith("win"):
            subprocess.Popen(["explorer", f"/select,{p}"])
        else:
            subprocess.Popen(["xdg-open", str(p.parent)])
        return True
    except Exception:
        return False


def verify_local_ticket(node_secret: str, expected_node_id: str, ticket: str) -> tuple[bool, str]:
    if not node_secret or not expected_node_id or not ticket:
        return False, "缺少本地鉴权票据"
    parts = ticket.strip().split(".")
    if len(parts) != 4:
        return False, "票据格式无效"
    user_id, node_id, exp_str, sig = parts
    if node_id != expected_node_id:
        return False, "票据与当前本机执行端不匹配"
    try:
        exp_ts = int(exp_str)
    except ValueError:
        return False, "票据有效期格式无效"
    if exp_ts < int(time.time()):
        return False, "本地票据已过期，请重试"
    secret_hash = hashlib.sha256(node_secret.encode("utf-8")).hexdigest()
    msg = f"{user_id}.{node_id}.{exp_ts}"
    expected_sig = hmac.new(secret_hash.encode("utf-8"), msg.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected_sig, sig):
        return False, "票据签名校验失败"
    return True, user_id


class PortOccupiedError(RuntimeError):
    """Raised when the requested local loopback port is occupied by another service."""

    def __init__(
        self,
        port: int,
        message: str,
        *,
        occupier: dict[str, Any] | None = None,
        suggested_port: int | None = None,
    ) -> None:
        super().__init__(message)
        self.port = int(port)
        self.occupier = occupier or {"kind": "unknown", "port": int(port), "summary": "其他本地服务"}
        self.suggested_port = suggested_port


def _state_dir_hash(state_dir: Path) -> str:
    try:
        resolved = str(Path(state_dir).expanduser().resolve())
    except OSError:
        resolved = str(state_dir)
    return hashlib.sha256(resolved.encode("utf-8")).hexdigest()[:16]


def _parse_port_value(raw: Any, default: int | None = None) -> int | None:
    if raw is None or raw == "":
        return default
    try:
        val = int(str(raw).strip())
    except (TypeError, ValueError):
        return default
    if 1024 <= val <= 65535:
        return val
    return default


def _normalize_origin_compare(raw: str | None) -> str:
    val = (raw or "").strip().rstrip("/")
    if not val:
        return ""
    try:
        parsed = urlparse(val)
        if parsed.scheme in ("http", "https") and parsed.netloc:
            return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"
    except Exception:
        pass
    return val.lower()


def _inspect_os_port_listener(port: int) -> tuple[int | None, str]:
    """Best-effort read-only inspection of the local PID and process name listening on TCP port."""
    sys_name = platform.system().lower()
    try:
        if sys_name in ("darwin", "linux"):
            proc = subprocess.run(
                ["lsof", "-nP", f"-iTCP:{int(port)}", "-sTCP:LISTEN", "-F", "pc"],
                capture_output=True,
                text=True,
                timeout=1.5,
                check=False,
            )
            pid: int | None = None
            cmd = ""
            for line in (proc.stdout or "").splitlines():
                if line.startswith("p") and pid is None:
                    try:
                        pid = int(line[1:].strip())
                    except ValueError:
                        pass
                elif line.startswith("c") and not cmd:
                    cmd = line[1:].strip()
            if pid is not None or cmd:
                return pid, cmd
        elif sys_name.startswith("win"):
            proc = subprocess.run(
                ["netstat", "-ano", "-p", "TCP"],
                capture_output=True,
                text=True,
                timeout=2.0,
                check=False,
            )
            target_suffix = f":{int(port)}"
            pid = None
            for line in (proc.stdout or "").splitlines():
                parts = line.split()
                if len(parts) >= 5 and parts[1].endswith(target_suffix) and parts[3].upper() == "LISTENING":
                    try:
                        pid = int(parts[4])
                        break
                    except ValueError:
                        pass
            if pid is not None:
                tproc = subprocess.run(
                    ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                    capture_output=True,
                    text=True,
                    timeout=1.5,
                    check=False,
                )
                first = (tproc.stdout or "").strip().splitlines()
                cmd = first[0].split(",")[0].strip('"') if first else ""
                return pid, cmd
    except Exception:
        pass
    return None, ""


def _probe_loopback_health_json(port: int, timeout: float = 0.8) -> dict[str, Any] | None:
    try:
        with httpx.Client(timeout=timeout, trust_env=False) as c:
            resp = c.get(f"http://127.0.0.1:{int(port)}/health")
            if resp.status_code != 200:
                return None
            data = resp.json()
            return data if isinstance(data, dict) else None
    except Exception:
        return None


def inspect_port_occupier(
    port: int,
    *,
    expected_state_dir: Path | None = None,
    expected_server_url: str = "",
    health_probe: Any = None,
    listener_inspector: Any = None,
) -> dict[str, Any]:
    """Identify whether a loopback port is occupied by same agent, another environment's agent, or another process."""
    p = int(port)
    probe_fn = health_probe if callable(health_probe) else _probe_loopback_health_json
    inspect_fn = listener_inspector if callable(listener_inspector) else _inspect_os_port_listener
    health = probe_fn(p)
    pid, proc_name = inspect_fn(p)

    if isinstance(health, dict) and health.get("agent_online") is True:
        h_pid = health.get("pid") if isinstance(health.get("pid"), int) else pid
        h_srv = str(health.get("server_url") or "").strip()
        h_node_id = str(health.get("node_id") or "").strip()
        h_node_name = str(health.get("node_name") or "").strip()
        h_state_hash = str(health.get("state_dir_hash") or "").strip()

        same_instance = False
        if expected_state_dir is not None and h_state_hash:
            same_instance = h_state_hash == _state_dir_hash(expected_state_dir)
        elif expected_server_url and h_srv:
            same_instance = _normalize_origin_compare(expected_server_url) == _normalize_origin_compare(h_srv)

        if same_instance:
            return {
                "kind": "same_agent",
                "port": p,
                "pid": h_pid,
                "process_name": proc_name or "获客空间执行端",
                "server_url": h_srv or None,
                "node_id": h_node_id or None,
                "node_name": h_node_name or None,
                "summary": f"当前环境的执行端实例已在运行（PID {h_pid or '-'}）",
            }

        parts = []
        if h_srv:
            parts.append(f"连向 {h_srv}")
        if h_node_name:
            parts.append(f"节点 {h_node_name}")
        if h_pid:
            parts.append(f"PID {h_pid}")
        detail_txt = "，".join(parts) if parts else "其他环境实例"
        return {
            "kind": "other_agent",
            "port": p,
            "pid": h_pid,
            "process_name": proc_name or "vcat_agent",
            "server_url": h_srv or None,
            "node_id": h_node_id or None,
            "node_name": h_node_name or None,
            "summary": f"另一套环境的执行端（{detail_txt}）",
        }

    if pid is not None or proc_name:
        label = proc_name or "本地进程"
        summary = f"本地进程 {label}" + (f"（PID {pid}）" if pid is not None else "")
        return {
            "kind": "other_process",
            "port": p,
            "pid": pid,
            "process_name": proc_name or None,
            "server_url": None,
            "node_id": None,
            "node_name": None,
            "summary": summary,
        }

    return {
        "kind": "unknown",
        "port": p,
        "pid": None,
        "process_name": None,
        "server_url": None,
        "node_id": None,
        "node_name": None,
        "summary": "其他本地服务",
    }


def is_same_agent_running_on_port(
    state_dir: Path,
    port: int,
    *,
    expected_server_url: str = "",
    health_probe: Any = None,
) -> bool:
    """Return True only when the process listening on 127.0.0.1:<port> is this same state_dir's agent."""
    if not _probe_tcp_port("127.0.0.1", int(port), timeout=0.35):
        return False
    info = inspect_port_occupier(
        port,
        expected_state_dir=state_dir,
        expected_server_url=expected_server_url,
        health_probe=health_probe,
        listener_inspector=lambda _p: (None, ""),
    )
    return info.get("kind") == "same_agent"


def find_available_local_port(
    preferred_start: int = 18900,
    *,
    exclude: int | None = None,
    max_attempts: int = 40,
) -> int | None:
    """Find a free loopback TCP port starting near preferred_start."""
    start = max(1024, min(65000, int(preferred_start)))
    for offset in range(max_attempts):
        cand = start + offset
        if cand > 65535 or (exclude is not None and cand == int(exclude)):
            continue
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind(("127.0.0.1", cand))
            return cand
        except OSError:
            continue
        finally:
            try:
                sock.close()
            except OSError:
                pass
    return None


def sign_local_self_ticket(state_dir: Path) -> str:
    """Sign a short-lived local ticket using this state_dir's own node_credentials.json."""
    creds_path = Path(state_dir).expanduser() / "node_credentials.json"
    if not creds_path.is_file():
        return ""
    try:
        data = json.loads(creds_path.read_text(encoding="utf-8"))
        node_id = str(data.get("node_id") or "").strip()
        node_secret = str(data.get("node_secret") or "").strip()
    except Exception:
        return ""
    if not node_id or not node_secret:
        return ""
    exp_ts = int(time.time()) + 60
    secret_hash = hashlib.sha256(node_secret.encode("utf-8")).hexdigest()
    msg = f"local-protocol.{node_id}.{exp_ts}"
    sig = hmac.new(secret_hash.encode("utf-8"), msg.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{msg}.{sig}"


def report_launch_status(
    server_url: str,
    *,
    launch_id: str,
    launch_token: str,
    status: str,
    error_code: str | None = None,
    message: str | None = None,
    requested_port: int | None = None,
    active_port: int | None = None,
    suggested_port: int | None = None,
    node_id: str | None = None,
    node_name: str | None = None,
    occupier: dict[str, Any] | None = None,
    http_client: httpx.Client | None = None,
) -> bool:
    """Report cold-start / protocol-launch result back to the server launch session."""
    clean_srv = (server_url or "").strip().rstrip("/")
    if not clean_srv or not launch_id or not launch_token:
        return False
    body: dict[str, Any] = {
        "launch_id": launch_id,
        "launch_token": launch_token,
        "status": status,
    }
    if error_code is not None:
        body["error_code"] = error_code
    if message is not None:
        body["message"] = message
    if requested_port is not None:
        body["requested_port"] = int(requested_port)
    if active_port is not None:
        body["active_port"] = int(active_port)
    if suggested_port is not None:
        body["suggested_port"] = int(suggested_port)
    if node_id is not None:
        body["node_id"] = node_id
    if node_name is not None:
        body["node_name"] = node_name
    if occupier is not None:
        body["occupier"] = occupier
    try:
        if http_client is not None:
            resp = http_client.post("/internal/agents/launch-report", json=body)
            return resp.status_code < 400
        with httpx.Client(base_url=clean_srv, timeout=6.0, follow_redirects=False, trust_env=False) as c:
            resp = c.post("/internal/agents/launch-report", json=body)
            return resp.status_code < 400
    except Exception:
        return False


def _format_port_occupied_message(port: int, occupier: dict[str, Any], suggested_port: int | None) -> str:
    summary = str((occupier or {}).get("summary") or "其他本地服务")
    kind = str((occupier or {}).get("kind") or "")
    hint = f"，可关闭冲突服务或将服务端口修改为 {suggested_port} 后重试" if suggested_port else "，请关闭冲突服务或修改服务端口后重试"
    if kind == "other_agent":
        return f"启动失败：服务端口 {port} 已被{summary}占用{hint}"
    return f"启动失败：服务端口 {port} 已被其他服务占用（{summary}）{hint}"


class VcatAgentRunner:
    """1:1 local companion runner usable from CLI or automated integration tests."""

    def __init__(
        self,
        *,
        server_url: str,
        mcp_url: str,
        mcp_token: str,
        state_dir: Path,
        mode: str = "client_local",
        node_secret: str = "",
        node_id: str = "",
        node_name: str = "",
        owner_user_id: str = "",
        machine_id: str | None = None,
        explicit_node_name: bool = False,
        local_port: int = 18899,
        min_interval_sec: float = 0.0,
        poll_wait: float | None = None,
        fast_workers: int | None = None,
        server_http_client: httpx.Client | None = None,
        mcp_http_client: httpx.Client | None = None,
        on_tick: Any = None,
        vcat_home: Path | None = None,
        vcat_inspector: Any = None,
        vcat_launcher: Any = None,
        write_lock_path: Path | None = None,
        shell_upgrade_callback: Any = None,
    ) -> None:
        self.server_url = (server_url or "").strip().rstrip("/")
        self.mcp_url = mcp_url
        self.mcp_token = (mcp_token or "").strip()
        self._on_tick = on_tick
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.cache_dir = self.state_dir / "media_cache"
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.receipts_path = self.state_dir / "receipts.json"
        self.creds_path = self.state_dir / "node_credentials.json"
        self.mode = "client_local"
        self.local_port = int(local_port)
        self.node_secret = node_secret
        self.node_id = node_id
        self.owner_user_id = (owner_user_id or "").strip()
        self.last_expected_agent_version: str | None = None
        self.last_expected_package_sha256: str | None = None
        env_wlock = (os.environ.get("VCAT_WRITE_LOCK_PATH") or "").strip()
        self.write_lock_path: Path | None = (
            Path(write_lock_path).expanduser()
            if write_lock_path is not None
            else (Path(env_wlock).expanduser() if env_wlock else None)
        )
        self._shell_upgrade_callback = shell_upgrade_callback
        explicit_mid = (machine_id or os.environ.get("VCAT_MACHINE_ID") or "").strip()
        self.machine_id = explicit_mid[:128] if explicit_mid else resolve_machine_id(self.state_dir)
        self.min_interval_sec = max(0.0, float(min_interval_sec))
        self.poll_wait = (0.0 if server_http_client is not None else 25.0) if poll_wait is None else max(0.0, float(poll_wait))
        raw_fw = fast_workers if fast_workers is not None else int(os.environ.get("VCAT_FAST_WORKERS", "4") or "4")
        self.fast_workers = max(1, min(int(raw_fw), 8))
        self._last_mcp_ts = 0.0
        self._mcp_session_id: str | None = None
        self._req_id = 0
        self._req_id_lock = threading.Lock()
        self._mcp_session_lock = threading.Lock()
        self._receipts_lock = threading.Lock()
        self._throttled_gate = _PriorityMcpGate()
        self._mcp_pool: httpx.Client | None = None
        self._mcp_pool_lock = threading.Lock()
        self._server_pool: httpx.Client | None = None
        self._server_pool_base_url: str = ""
        self._server_pool_lock = threading.Lock()
        self._active_skill_jobs: int = 0
        self._active_skill_jobs_lock = threading.Lock()
        self._action_progress_lock = threading.Lock()
        self._action_progress_state: dict[str, dict[str, Any]] = {}
        self._local_sha256_lock = threading.Lock()
        self._local_sha256_paths: dict[str, Path] = {}
        self._idle_since_mono: float = time.monotonic()
        self._idle_upgrade_attempted_sha: str = ""
        self._idle_upgrade_in_progress: bool = False
        self.runtime_policy: dict[str, Any] = {}
        self.last_runtime_policy_version: str = ""
        self._last_heartbeat_mono: float = 0.0
        self._server_client = server_http_client
        self._mcp_client = mcp_http_client
        self._vcat_home = vcat_home
        self._vcat_inspector = vcat_inspector
        self._vcat_launcher = vcat_launcher
        self._helper_server: ThreadingHTTPServer | None = None
        self._vcat_cache: dict[str, Any] | None = None
        self._vcat_cache_ts = 0.0
        self._vcat_status_lock = threading.Lock()
        self.install_kind = detect_install_kind()
        self.last_mcp_ready = False
        self.last_mcp_port_open = False
        self.last_mcp_error: str | None = None
        self.last_mcp_tool_count = 0
        self.last_heartbeat_at: str | None = None
        self.last_heartbeat_ok: bool | None = None
        self.last_heartbeat_error: str | None = None
        self.consecutive_heartbeat_failures = 0
        self.last_poll_ok: bool | None = None
        self.last_poll_error: str | None = None
        self.credentials_invalid = False
        self.upgrade_target_path: Path | None = None
        self.uninstall_dry_run = False
        self._hb_wake = threading.Event()
        self._state_lock = threading.RLock()
        self._account_snapshot_interval_sec = max(
            15.0, float(os.environ.get("VCAT_ACCOUNT_SNAPSHOT_INTERVAL", "60") or "60")
        )
        self._account_snapshot_full_sec = 300.0
        self._last_account_snapshot_ts: float = 0.0
        self._last_account_snapshot_sent_ts: float = 0.0
        self._last_account_snapshot_hash: str = ""
        self._account_snapshot_dirty: bool = True
        _sr_valid = _is_valid_skill_runtime(_skill_runtime)
        self.plugin_manager = _skill_runtime.PluginManager(self.state_dir) if _sr_valid else None
        self.local_assets = _skill_runtime.LocalAssetRegistry(self.state_dir) if _sr_valid else None
        self.skill_runner = (
            _skill_runtime.SkillRunner(self.state_dir, self.plugin_manager, self.local_assets)
            if (_sr_valid and self.plugin_manager and self.local_assets)
            else None
        )
        if not _sr_valid and _SKILL_RUNTIME_LOAD_ERROR:
            logging.getLogger("vcat_agent").warning(
                "skill_runtime 未能完整加载，已降级禁用本机工坊能力: %s",
                _SKILL_RUNTIME_LOAD_ERROR,
            )
        self._cached_host_caps: dict[str, Any] = {}
        self._cached_host_caps_ts: float = 0.0

        saved: dict[str, Any] = {}
        if self.creds_path.is_file():
            try:
                saved = json.loads(self.creds_path.read_text(encoding="utf-8"))
            except Exception:
                saved = {}
        if not self.node_secret and saved:
            self.node_secret = saved.get("node_secret", "")
            self.node_id = saved.get("node_id", "")
        if not self.owner_user_id and saved:
            self.owner_user_id = str(saved.get("owner_user_id") or "").strip()

        saved_name = str(saved.get("node_name") or "").strip()
        saved_configured = str(saved.get("configured_node_name") or "").strip()
        configured = str(node_name or "").strip()
        self.configured_node_name = configured or saved_configured
        if configured and (explicit_node_name or configured != saved_configured):
            self.node_name = configured
            self._pending_name_sync = True
        else:
            self.node_name = saved_name or configured
            self._pending_name_sync = False

    def _save_credentials(self) -> None:
        if not self.node_id and not self.node_secret:
            return
        payload: dict[str, Any] = {
            "node_id": self.node_id,
            "node_secret": self.node_secret,
            "node_name": self.node_name,
            "configured_node_name": self.configured_node_name,
        }
        if self.owner_user_id:
            payload["owner_user_id"] = self.owner_user_id
        self.creds_path.write_text(
            json.dumps(payload, ensure_ascii=False),
            encoding="utf-8",
        )
        os.chmod(self.creds_path, 0o600)

    def _srv_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.node_secret}"}

    def _get_server_pool(self) -> httpx.Client:
        base = (self.server_url or "").strip().rstrip("/")
        if self._server_pool is not None and self._server_pool_base_url == base:
            return self._server_pool
        with self._server_pool_lock:
            if self._server_pool is not None and self._server_pool_base_url == base:
                return self._server_pool
            if self._server_pool is not None:
                try:
                    self._server_pool.close()
                except Exception:
                    pass
                self._server_pool = None
            self._server_pool = httpx.Client(
                base_url=base,
                timeout=30.0,
                follow_redirects=False,
                trust_env=False,
                limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
            )
            self._server_pool_base_url = base
            return self._server_pool

    def _get_server(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        timeout: float = 30.0,
    ) -> httpx.Response:
        if self._server_client is not None:
            return self._server_client.get(path, headers=self._srv_headers(), params=params)
        pool = self._get_server_pool()
        return pool.get(path, headers=self._srv_headers(), params=params, timeout=timeout)

    def _post_server(
        self,
        path: str,
        json_body: dict[str, Any],
        *,
        params: dict[str, Any] | None = None,
        timeout: float = 20.0,
    ) -> httpx.Response:
        if self._server_client is not None:
            return self._server_client.post(path, headers=self._srv_headers(), json=json_body, params=params)
        pool = self._get_server_pool()
        return pool.post(path, headers=self._srv_headers(), json=json_body, params=params, timeout=timeout)

    def _report_progress(
        self,
        action_id: str,
        phase: str,
        *,
        message: str = "",
        percent: int | None = None,
        downloaded_bytes: int = 0,
        total_bytes: int = 0,
        extend_lease_sec: int = 300,
        eta_seconds: int | None = None,
    ) -> None:
        if callable(self._on_tick):
            try:
                self._on_tick()
            except Exception:
                pass
        try:
            body: dict[str, Any] = {
                "phase": phase,
                "stage": phase,
                "message": message,
                "detail": message,
                "downloaded_bytes": downloaded_bytes,
                "total_bytes": total_bytes,
                "extend_lease_sec": extend_lease_sec,
            }
            if percent is not None:
                body["percent"] = max(0, min(100, int(percent)))
            eff_eta = eta_seconds
            if eff_eta is None and message:
                m_eta = re.search(r"预计剩余\s*(\d+)\s*s", str(message))
                if m_eta:
                    eff_eta = int(m_eta.group(1))
            if eff_eta is not None and eff_eta >= 0:
                body["eta_seconds"] = min(86400, int(eff_eta))
            action_lock = getattr(self, "_action_progress_lock", None)
            action_map = getattr(self, "_action_progress_state", None)
            if action_lock is not None and isinstance(action_map, dict):
                with action_lock:
                    tracked = action_map.get(action_id)
                    if tracked is not None:
                        tracked["stage"] = phase
                        if percent is not None:
                            tracked["pct"] = max(0, min(100, int(percent)))
                        if message:
                            tracked["detail"] = message
                        tracked["downloaded_bytes"] = int(downloaded_bytes or 0)
                        tracked["total_bytes"] = int(total_bytes or 0)
                        if eff_eta is not None and eff_eta >= 0:
                            tracked["eta_seconds"] = min(86400, int(eff_eta))
                        tracked["ts"] = time.monotonic()
            self._post_server(
                f"/internal/agents/commands/{action_id}/progress",
                body,
                timeout=10.0,
            )
        except Exception:
            pass

    def _download_pack_from_server(self, download_path: str, extra_headers: dict[str, str]):
        headers = {**self._srv_headers(), **(extra_headers or {})}
        if self._server_client is not None:
            resp = self._server_client.get(download_path, headers=headers)
            if resp.status_code in (301, 302, 303, 307, 308) and resp.headers.get("location"):
                loc = resp.headers["location"]
                ext_client = httpx.Client(timeout=httpx.Timeout(180.0, connect=15.0), follow_redirects=True, trust_env=False)
                ext_resp = ext_client.send(ext_client.build_request("GET", loc, headers=dict(extra_headers or {})), stream=True)
                try:
                    _raise_for_status(ext_resp)
                except Exception:
                    ext_resp.close()
                    ext_client.close()
                    raise
                orig_iter = ext_resp.iter_bytes

                def _ext_iter(chunk_size: int | None = None):
                    try:
                        yield from orig_iter(chunk_size=chunk_size)
                    finally:
                        ext_resp.close()
                        ext_client.close()

                ext_resp.iter_bytes = _ext_iter  # type: ignore[method-assign]
                return ext_resp
            _raise_for_status(resp)
            return resp
        client = httpx.Client(base_url=self.server_url, timeout=httpx.Timeout(180.0, connect=15.0), follow_redirects=False, trust_env=False)
        resp = client.send(client.build_request("GET", download_path, headers=headers), stream=True)
        # Follow COS/OSS presigned 302 redirect cleanly WITHOUT forwarding internal X-Node-Secret headers!
        if resp.status_code in (301, 302, 303, 307, 308) and resp.headers.get("location"):
            loc = resp.headers["location"]
            resp.close()
            client.close()
            cos_client = httpx.Client(timeout=httpx.Timeout(180.0, connect=15.0), follow_redirects=True, trust_env=False)
            resp = cos_client.send(cos_client.build_request("GET", loc, headers=dict(extra_headers or {})), stream=True)
            client = cos_client
        try:
            _raise_for_status(resp)
        except Exception:
            resp.close()
            client.close()
            raise
        orig_iter = resp.iter_bytes

        def _wrapped_iter(chunk_size: int | None = None):
            try:
                yield from orig_iter(chunk_size=chunk_size)
            finally:
                resp.close()
                client.close()

        resp.iter_bytes = _wrapped_iter  # type: ignore[method-assign]
        return resp

    def _collect_workshop_caps(self, *, force_refresh: bool = False) -> dict[str, Any]:
        if not (_skill_runtime and self.plugin_manager):
            return {"supports_local_workshop": False}
        now_ts = time.monotonic()
        if force_refresh or not self._cached_host_caps or (now_ts - self._cached_host_caps_ts >= 300.0):
            try:
                self._cached_host_caps = _skill_runtime.detect_host_capabilities(self.state_dir, self.plugin_manager)
                self._cached_host_caps_ts = now_ts
            except Exception:
                pass
        return {
            **self._cached_host_caps,
            "installed_packs": self.plugin_manager.list_installed(),
            "supported_lanes": [
                "instant_read",
                "throttled",
                "heavy_publish",
                "skill_fast",
                "skill_slow",
                "skill_exec",
            ],
            "supports_deadline_pause": True,
            "supports_step_checkpoint": True,
        }

    def _handle_workshop_tool(self, action_id: str, tool_name: str, cmd: dict[str, Any]) -> dict[str, Any]:
        if not (self.plugin_manager and self.skill_runner):
            raise RuntimeError("当前执行端未加载 skill_runtime 模块")
        raw_args = cmd.get("arguments") or {}
        if tool_name == "plugin_inspect":
            return self._collect_workshop_caps(force_refresh=True)
        if tool_name == "plugin_install":
            pack_id = str(raw_args.get("pack_id") or "").strip()
            version = str(raw_args.get("version") or "").strip()
            download_path = str(raw_args.get("download_path") or "").strip()
            sha256 = str(raw_args.get("sha256") or "").strip()
            res = self.plugin_manager.install_pack(
                pack_id=pack_id,
                version=version,
                download_path=download_path,
                expected_sha256=sha256,
                download_fn=self._download_pack_from_server,
                progress_cb=lambda dl, tot, msg: self._report_progress(
                    action_id,
                    "installing_packs",
                    message=msg,
                    percent=(int(dl * 100 / tot) if tot else 15),
                    downloaded_bytes=dl,
                    total_bytes=tot,
                    extend_lease_sec=600,
                ),
            )
            self.wake_heartbeat()
            return res
        if tool_name == "plugin_uninstall":
            res = self.plugin_manager.uninstall_pack(
                str(raw_args.get("pack_id") or "").strip(),
                str(raw_args.get("version") or "").strip() or None,
            )
            self.wake_heartbeat()
            return res
        if tool_name == "plugin_prune_cache":
            return self.plugin_manager.prune_cache(
                max_scratch_age_days=int(raw_args.get("max_scratch_age_days", 7)),
            )
        if tool_name == "local_asset_probe":
            return self.skill_runner._op_media_probe(raw_args)
        if tool_name == "skill_plan_cancel":
            cancelled = self.skill_runner.cancel_job(str(raw_args.get("job_id") or "").strip())
            return {"cancelled": cancelled}
        if tool_name == "skill_plan_pause":
            paused = self.skill_runner.pause_job(
                str(raw_args.get("job_id") or "").strip(),
                reason=str(raw_args.get("reason") or "deadline_preempt"),
            )
            return {"paused": paused}
        if tool_name == "skill_plan_run":
            with self._active_skill_jobs_lock:
                self._active_skill_jobs += 1
                self._idle_since_mono = time.monotonic()
            stop_keepalive = threading.Event()
            keepalive_interval = max(
                0.05,
                float(os.environ.get("VCAT_SKILL_KEEPALIVE_INTERVAL", "20.0") or "20.0"),
            )
            stale_threshold = max(0.04, keepalive_interval * 0.9)
            with self._action_progress_lock:
                self._action_progress_state[action_id] = {
                    "stage": "preparing",
                    "pct": 5,
                    "detail": "本机正在准备任务素材…",
                    "downloaded_bytes": 0,
                    "total_bytes": 0,
                    "eta_seconds": None,
                    "ts": time.monotonic(),
                }

            def _wrapped_progress(stage: str, pct: int, detail: str) -> None:
                self._report_progress(
                    action_id,
                    stage,
                    message=detail,
                    percent=pct,
                    extend_lease_sec=600,
                )

            def _keep_workshop_alive() -> None:
                while not stop_keepalive.wait(keepalive_interval):
                    with self._action_progress_lock:
                        cur = self._action_progress_state.get(action_id)
                        if not cur:
                            stale = False
                            snap: dict[str, Any] = {}
                        else:
                            stale = (time.monotonic() - float(cur["ts"])) >= stale_threshold
                            snap = dict(cur)
                    if stale:
                        self._report_progress(
                            action_id,
                            str(snap.get("stage") or "preparing"),
                            message=str(snap.get("detail") or "本机正在处理任务…"),
                            percent=snap.get("pct"),
                            downloaded_bytes=int(snap.get("downloaded_bytes") or 0),
                            total_bytes=int(snap.get("total_bytes") or 0),
                            eta_seconds=snap.get("eta_seconds"),
                            extend_lease_sec=600,
                        )
                    self.wake_heartbeat()

            keepalive_t = threading.Thread(
                target=_keep_workshop_alive,
                daemon=True,
                name=f"skill-keepalive-{action_id[:12]}",
            )
            keepalive_t.start()
            try:
                resolved_args = self._resolve_media_for_mcp(action_id, raw_args, cmd.get("media_refs") or [])
                job_id = str(resolved_args.get("job_id") or action_id)
                plan = resolved_args.get("plan") or {}
                ensure_packs = resolved_args.get("ensure_packs") or []
                res = self.skill_runner.run_plan(
                    job_id=job_id,
                    plan=plan,
                    ensure_packs=ensure_packs,
                    download_pack_fn=self._download_pack_from_server,
                    progress_cb=_wrapped_progress,
                    resume_from_job_id=str(raw_args.get("resume_from_job_id") or "").strip() or None,
                    queue_lane=str(cmd.get("lane") or raw_args.get("queue_lane") or "slow"),
                    ignore_local_checkpoint=bool(raw_args.get("ignore_local_checkpoint", False)),
                )
                if not res.get("paused_preempted"):
                    cloud_upload = raw_args.get("cloud_upload")
                    if isinstance(cloud_upload, dict) and (
                        cloud_upload.get("enabled")
                        or cloud_upload.get("upload_base")
                        or cloud_upload.get("targets")
                    ):
                        res["cloud_uploads"] = self._upload_workshop_artifacts(action_id, res, cloud_upload)
                if res.get("installed_packs"):
                    self.wake_heartbeat()
                return res
            finally:
                stop_keepalive.set()
                keepalive_t.join(timeout=1.5)
                with self._action_progress_lock:
                    self._action_progress_state.pop(action_id, None)
                with self._active_skill_jobs_lock:
                    self._active_skill_jobs = max(0, self._active_skill_jobs - 1)
                    if self._active_skill_jobs == 0:
                        self._idle_since_mono = time.monotonic()
        raise RuntimeError(f"未识别的本机工坊工具: {tool_name}")

    def _upload_workshop_artifacts(
        self,
        action_id: str,
        run_result: dict[str, Any],
        cloud_upload: dict[str, Any],
    ) -> dict[str, Any]:
        """Upload locally rendered workshop/timeline outputs to server or presigned COS URLs."""
        targets = cloud_upload.get("targets") if isinstance(cloud_upload.get("targets"), dict) else {}
        upload_base = str(cloud_upload.get("upload_base") or "").strip().rstrip("/")
        upload_by_filename = bool(cloud_upload.get("upload_by_filename", False))
        outputs = run_result.get("outputs") if isinstance(run_result.get("outputs"), list) else []

        if not targets and upload_base.startswith("/internal/agents/"):
            if upload_by_filename:
                uploaded: dict[str, Any] = {}
                upload_started = time.monotonic()
                for out in outputs:
                    if not isinstance(out, dict):
                        continue
                    fpath = Path(str(out.get("local_path") or ""))
                    if not fpath.is_file():
                        continue
                    fname = str(out.get("filename") or fpath.name).strip()
                    if not fname or "/" in fname or "\\" in fname or fname in (".", ".."):
                        continue
                    ctype = str(out.get("mime_type") or "application/octet-stream")
                    file_size = fpath.stat().st_size
                    server_path = f"{upload_base}/{fname}"
                    self._report_progress(
                        action_id,
                        "uploading",
                        message=f"正在回传成片素材 ({fname}, {file_size / (1024 * 1024):.1f} MB)...",
                        percent=97,
                        extend_lease_sec=600,
                    )
                    file_sha = _sha256_file(fpath)
                    self._remember_local_sha256(file_sha, fpath)
                    url = server_path if self._server_client is not None else f"{self.server_url}{server_path}"
                    headers = {
                        **self._srv_headers(),
                        "Content-Type": ctype,
                        "X-Action-Id": action_id,
                        "X-File-Sha256": file_sha,
                    }
                    if self._server_client is not None:
                        resp = self._server_client.put(url, content=fpath.read_bytes(), headers=headers, timeout=300.0)
                    else:
                        resp = None
                        for up_attempt in range(3):
                            try:
                                with httpx.Client(
                                    timeout=httpx.Timeout(connect=20.0, read=300.0, write=300.0, pool=20.0),
                                    trust_env=False,
                                ) as hc:
                                    with fpath.open("rb") as fh:
                                        resp = hc.put(url, content=fh, headers=headers)
                                break
                            except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError):
                                if up_attempt >= 2:
                                    raise
                                time.sleep(1.5 * (up_attempt + 1))
                    _raise_for_status(resp)
                    payload = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
                    uploaded[fname] = {
                        "ok": True,
                        "mode": "server",
                        "size_bytes": file_size,
                        "response": payload,
                    }
                if isinstance(run_result.get("metrics"), dict):
                    run_result["metrics"]["upload_elapsed_sec"] = round(time.monotonic() - upload_started, 2)
                return uploaded
            roles = cloud_upload.get("roles") if isinstance(cloud_upload.get("roles"), list) else []
            if roles:
                targets = {
                    str(r): {"server_path": f"{upload_base}/{r}"}
                    for r in roles
                    if isinstance(r, str) and r.strip()
                }

        if not targets:
            return {}
        by_role: dict[str, dict[str, Any]] = {}
        for out in outputs:
            if not isinstance(out, dict):
                continue
            role = str(out.get("role") or "").strip()
            if role:
                by_role[role] = out
            elif out.get("modality") == "video" and "video" not in by_role:
                by_role["video"] = out

        uploaded: dict[str, Any] = {}
        upload_started = time.monotonic()
        for role, spec in targets.items():
            if not isinstance(spec, dict):
                continue
            entry = by_role.get(role)
            if not entry:
                continue
            fpath = Path(str(entry.get("local_path") or ""))
            if not fpath.is_file():
                continue
            ctype = str(spec.get("content_type") or entry.get("mime_type") or "application/octet-stream")
            file_size = fpath.stat().st_size
            self._report_progress(
                action_id,
                "uploading",
                message=f"正在回传成片素材 ({role}, {file_size / (1024 * 1024):.1f} MB)...",
                percent=97,
                extend_lease_sec=600,
            )
            server_path = str(spec.get("server_path") or "").strip()
            put_url = str(spec.get("put_url") or "").strip()
            file_sha = _sha256_file(fpath)
            self._remember_local_sha256(file_sha, fpath)
            if server_path.startswith("/internal/agents/"):
                url = server_path if self._server_client is not None else f"{self.server_url}{server_path}"
                headers = {
                    **self._srv_headers(),
                    "Content-Type": ctype,
                    "X-Action-Id": action_id,
                    "X-File-Sha256": file_sha,
                }
                if self._server_client is not None:
                    resp = self._server_client.put(url, content=fpath.read_bytes(), headers=headers, timeout=300.0)
                else:
                    resp = None
                    for up_attempt in range(3):
                        try:
                            with httpx.Client(
                                timeout=httpx.Timeout(connect=20.0, read=300.0, write=300.0, pool=20.0),
                                trust_env=False,
                            ) as hc:
                                with fpath.open("rb") as fh:
                                    resp = hc.put(url, content=fh, headers=headers)
                            break
                        except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError):
                            if up_attempt >= 2:
                                raise
                            time.sleep(1.5 * (up_attempt + 1))
                _raise_for_status(resp)
                payload = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
                uploaded[role] = {
                    "ok": True,
                    "mode": "server",
                    "size_bytes": file_size,
                    "response": payload,
                }
            elif put_url.startswith(("http://", "https://")):
                extra_headers = dict(spec.get("headers") or {})
                extra_headers.setdefault("Content-Type", ctype)
                resp = None
                for up_attempt in range(3):
                    try:
                        with httpx.Client(
                            timeout=httpx.Timeout(connect=20.0, read=300.0, write=300.0, pool=20.0),
                            trust_env=False,
                        ) as hc:
                            with fpath.open("rb") as fh:
                                resp = hc.put(put_url, content=fh, headers=extra_headers)
                        break
                    except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError):
                        if up_attempt >= 2:
                            raise
                        time.sleep(1.5 * (up_attempt + 1))
                _raise_for_status(resp)
                uploaded[role] = {
                    "ok": True,
                    "mode": "cos_presigned",
                    "object_key": str(spec.get("object_key") or ""),
                    "size_bytes": file_size,
                }
        if isinstance(run_result.get("metrics"), dict):
            run_result["metrics"]["upload_elapsed_sec"] = round(time.monotonic() - upload_started, 2)
        return uploaded

    @property
    def is_paired(self) -> bool:
        return bool(self.server_url and self.node_id and self.node_secret and not self.credentials_invalid)

    def wake_heartbeat(self) -> None:
        self._hb_wake.set()

    def register(
        self,
        pair_code: str,
        node_name: str,
        *,
        replace_node_id: str | None = None,
    ) -> dict[str, Any]:
        if not self.server_url and self._server_client is None:
            raise ValueError("缺少获客空间服务地址 (VCAT_SERVER_URL)")
        reg_body: dict[str, Any] = {
            "pair_code": pair_code,
            "node_name": node_name,
            "vcat_version": "3.1.0",
            "agent_version": AGENT_VERSION,
            "supports_self_upgrade": True,
            "supports_self_uninstall": True,
            "install_kind": self.install_kind,
            "local_port": self.local_port,
            "hostname": detect_device_name(),
            "os_platform": platform.system().lower(),
            "arch": platform.machine().lower(),
        }
        if self.machine_id:
            reg_body["machine_id"] = self.machine_id
        clean_replace_id = (replace_node_id or "").strip()
        if clean_replace_id:
            reg_body["replace_node_id"] = clean_replace_id
        if self._server_client is not None:
            resp = self._server_client.post("/internal/agents/register", json=reg_body)
        else:
            with httpx.Client(base_url=self.server_url, timeout=20, follow_redirects=False, trust_env=False) as c:
                resp = c.post("/internal/agents/register", json=reg_body)
        _raise_for_status(resp)
        data = resp.json()
        with self._state_lock:
            self.node_id = data["node_id"]
            self.node_secret = data["node_secret"]
            self.node_name = str(data.get("node_name") or node_name).strip()
            self.configured_node_name = str(node_name or self.node_name).strip()
            if data.get("owner_user_id"):
                self.owner_user_id = str(data.get("owner_user_id") or "").strip()
            if data.get("expected_agent_version"):
                self.last_expected_agent_version = str(data.get("expected_agent_version") or "").strip() or None
            if data.get("package_sha256"):
                self.last_expected_package_sha256 = str(data.get("package_sha256") or "").strip().lower() or None
            self._pending_name_sync = False
            self.credentials_invalid = False
            self._save_credentials()
        return data

    def pair_from_web(
        self,
        *,
        server_url: str,
        pair_code: str,
        node_name: str = "",
        mcp_token: str = "",
        replace_node_id: str = "",
        sync_user_env: bool = True,
    ) -> dict[str, Any]:
        clean_server = _normalize_server_url(server_url)
        clean_code = (pair_code or "").strip()
        if not clean_code:
            raise ValueError("缺少一次性配对码 (pair_code)")
        resolved_name = (node_name or self.node_name or detect_device_name()).strip()[:80]
        prev_server = self.server_url
        prev_node_id = (self.node_id or "").strip()
        effective_replace_id = (replace_node_id or "").strip()
        if not effective_replace_id and prev_node_id and prev_server:
            try:
                if _normalize_server_url(prev_server) == clean_server:
                    effective_replace_id = prev_node_id
            except ValueError:
                pass
        self.server_url = clean_server
        try:
            reg_data = self.register(
                clean_code,
                resolved_name,
                replace_node_id=effective_replace_id or None,
            )
        except Exception:
            self.server_url = prev_server
            raise

        if (mcp_token or "").strip():
            self.mcp_token = mcp_token.strip()
            persist_mcp_token(self.state_dir, self.mcp_token)
        persist_agent_env(
            self.state_dir,
            clean_server,
            local_port=self.local_port,
            sync_user_env=(sync_user_env and self._server_client is None),
        )

        hb_ok = False
        hb_err: str | None = None
        try:
            self.heartbeat_once()
            hb_ok = True
        except Exception as exc:
            hb_err = str(exc)
        self.wake_heartbeat()
        return {
            "ok": True,
            "node_id": reg_data["node_id"],
            "node_name": reg_data.get("node_name") or resolved_name,
            "machine_id": self.machine_id or None,
            "reused": bool(reg_data.get("reused")),
            "server_url": clean_server,
            "heartbeat_ok": hb_ok,
            "heartbeat_error": hb_err,
            "health": self.health_snapshot(),
        }

    def _next_req_id(self) -> int:
        with self._req_id_lock:
            self._req_id += 1
            return self._req_id

    def _get_mcp_pool(self) -> httpx.Client:
        if self._mcp_pool is not None:
            return self._mcp_pool
        with self._mcp_pool_lock:
            if self._mcp_pool is None:
                self._mcp_pool = httpx.Client(
                    timeout=30.0,
                    follow_redirects=False,
                    trust_env=False,
                    limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
                )
            return self._mcp_pool

    def close(self) -> None:
        with self._mcp_pool_lock:
            if self._mcp_pool is not None:
                try:
                    self._mcp_pool.close()
                except Exception:
                    pass
                self._mcp_pool = None
        with self._server_pool_lock:
            if self._server_pool is not None:
                try:
                    self._server_pool.close()
                except Exception:
                    pass
                self._server_pool = None
                self._server_pool_base_url = ""

    def _mcp_post(self, payload: dict[str, Any], notification: bool = False, timeout: float = 30.0) -> dict[str, Any]:
        headers = {
            "Authorization": f"Bearer {self.mcp_token}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        cur_sid = self._mcp_session_id
        if cur_sid and payload.get("method") != "initialize":
            headers["Mcp-Session-Id"] = cur_sid
        if self._mcp_client is not None:
            resp = self._mcp_client.post(self.mcp_url, headers=headers, json=payload)
        else:
            pool = self._get_mcp_pool()
            resp = pool.post(self.mcp_url, headers=headers, json=payload, timeout=timeout)
        sid = resp.headers.get("Mcp-Session-Id") or resp.headers.get("mcp-session-id")
        if sid:
            self._mcp_session_id = sid
        _raise_for_status(resp)
        if notification:
            return {}
        return _parse_mcp_response(resp.headers.get("Content-Type", ""), resp.text)

    def _ensure_mcp_session(self, *, force_reinit: bool = False) -> str | None:
        if not force_reinit and self._mcp_session_id:
            return self._mcp_session_id
        with self._mcp_session_lock:
            if not force_reinit and self._mcp_session_id:
                return self._mcp_session_id
            self._mcp_session_id = None
            req_id = self._next_req_id()
            self._mcp_post(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {},
                        "clientInfo": {"name": "vcat-agent", "version": AGENT_VERSION},
                    },
                },
                timeout=8.0,
            )
            self._mcp_post({"jsonrpc": "2.0", "method": "notifications/initialized"}, notification=True, timeout=8.0)
            self.last_mcp_ready = True
            self.last_mcp_port_open = True
            self.last_mcp_error = None
            return self._mcp_session_id

    def _call_mcp_tool(self, tool_name: str, args: dict[str, Any], *, timeout: float) -> dict[str, Any]:
        lock_target = self.write_lock_path if _is_vcat_write_tool(tool_name) else None
        with _shared_vcat_write_lock(lock_target):
            self._ensure_mcp_session(force_reinit=False)
            for attempt in range(2):
                req_id = self._next_req_id()
                try:
                    return self._mcp_post(
                        {
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "method": "tools/call",
                            "params": {"name": tool_name, "arguments": args},
                        },
                        timeout=timeout,
                    )
                except httpx.HTTPStatusError as exc:
                    if attempt == 0 and exc.response.status_code in (400, 404):
                        self._ensure_mcp_session(force_reinit=True)
                        continue
                    raise
                except (httpx.ConnectError, httpx.RemoteProtocolError):
                    if attempt == 0:
                        self._ensure_mcp_session(force_reinit=True)
                        continue
                    raise
            raise RuntimeError("MCP 工具调用重试失败")

    def probe_local_mcp(self, *, reuse_session: bool = False, timeout: float = 8.0) -> tuple[bool, dict[str, Any]]:
        host, port = _parse_mcp_host_port(self.mcp_url)
        token_configured = bool((self.mcp_token or "").strip())
        port_open = True if self._mcp_client is not None else _probe_tcp_port(host, port, timeout=0.6)
        self.last_mcp_port_open = port_open

        if not token_configured:
            self._mcp_session_id = None
            self.last_mcp_ready = False
            self.last_mcp_tool_count = 0
            self.last_mcp_error = "未配置本机发布端服务令牌 (VCAT_MCP_TOKEN)"
            return False, {
                "mcp_port": port,
                "mcp_port_open": port_open,
                "mcp_token_configured": False,
                "mcp_ready": False,
                "mcp_error": self.last_mcp_error,
                "tool_count": 0,
            }

        if not port_open:
            self._mcp_session_id = None
            self.last_mcp_ready = False
            self.last_mcp_tool_count = 0
            self.last_mcp_error = f"本机发布端 ({host}:{port}) 未启动或未开启 MCP 服务"
            return False, {
                "mcp_port": port,
                "mcp_port_open": False,
                "mcp_token_configured": True,
                "mcp_ready": False,
                "mcp_error": self.last_mcp_error,
                "tool_count": 0,
            }

        eff_timeout = max(1.5, float(timeout))
        try:
            # Fast path: reuse live Mcp-Session-Id during periodic heartbeats without tearing down concurrent callers
            if reuse_session and self._mcp_session_id:
                try:
                    tl = self._mcp_post(
                        {"jsonrpc": "2.0", "id": self._next_req_id(), "method": "tools/list", "params": {}},
                        timeout=eff_timeout,
                    )
                    tools = (tl.get("result") or {}).get("tools") or []
                    self.last_mcp_ready = True
                    self.last_mcp_port_open = True
                    self.last_mcp_error = None
                    self.last_mcp_tool_count = len(tools)
                    return True, {
                        "tool_count": len(tools),
                        "server_version": "3.1.0",
                        "mcp_port": port,
                        "mcp_port_open": True,
                        "mcp_token_configured": True,
                        "mcp_ready": True,
                        "mcp_error": None,
                    }
                except Exception:
                    pass

            with self._mcp_session_lock:
                self._mcp_session_id = None
                init = self._mcp_post(
                    {
                        "jsonrpc": "2.0",
                        "id": self._next_req_id(),
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2025-03-26",
                            "capabilities": {},
                            "clientInfo": {"name": "vcat-agent", "version": AGENT_VERSION},
                        },
                    },
                    timeout=eff_timeout,
                )
                self._mcp_post({"jsonrpc": "2.0", "method": "notifications/initialized"}, notification=True, timeout=eff_timeout)
                tl = self._mcp_post({"jsonrpc": "2.0", "id": self._next_req_id(), "method": "tools/list", "params": {}}, timeout=eff_timeout)
            tools = (tl.get("result") or {}).get("tools") or []
            self.last_mcp_ready = True
            self.last_mcp_port_open = True
            self.last_mcp_error = None
            self.last_mcp_tool_count = len(tools)
            info = (init.get("result") or {}).get("serverInfo") or {}
            return True, {
                "tool_count": len(tools),
                "server_version": info.get("version", "3.1.0"),
                "mcp_port": port,
                "mcp_port_open": True,
                "mcp_token_configured": True,
                "mcp_ready": True,
                "mcp_error": None,
            }
        except httpx.HTTPStatusError as exc:
            self._mcp_session_id = None
            self.last_mcp_ready = False
            self.last_mcp_tool_count = 0
            code = exc.response.status_code
            if code in (401, 403):
                self.last_mcp_error = f"本机发布端服务令牌无效或已过期 (HTTP {code})"
            else:
                self.last_mcp_error = f"本机发布端 MCP 返回 HTTP {code}"
            return False, {
                "mcp_port": port,
                "mcp_port_open": port_open,
                "mcp_token_configured": True,
                "mcp_ready": False,
                "mcp_error": self.last_mcp_error,
                "tool_count": 0,
            }
        except Exception as exc:
            self._mcp_session_id = None
            self.last_mcp_ready = False
            self.last_mcp_tool_count = 0
            self.last_mcp_error = f"连接本机发布端失败: {str(exc)[:120]}"
            return False, {
                "mcp_port": port,
                "mcp_port_open": port_open,
                "mcp_token_configured": True,
                "mcp_ready": False,
                "mcp_error": self.last_mcp_error,
                "tool_count": 0,
            }

    def _collect_account_snapshot_for_heartbeat(self) -> tuple[list[dict[str, Any]] | None, str | None]:
        """Collect lightweight local account login status snapshot for heartbeat delta sync."""
        now_mono = time.monotonic()
        if not self._account_snapshot_dirty and (now_mono - self._last_account_snapshot_ts) < self._account_snapshot_interval_sec:
            return None, None
        self._last_account_snapshot_ts = now_mono
        items: list[dict[str, Any]] = []
        seen_uids: set[str] = set()
        page = 1
        page_size = 100
        deadline = time.monotonic() + 5.0
        try:
            while page <= 10:
                if time.monotonic() >= deadline:
                    break
                mcp_res = self._call_mcp_tool(
                    "vcat_list_accounts",
                    {"page": page, "pageSize": page_size},
                    timeout=3.0,
                )
                if "error" in mcp_res:
                    return None, None
                r = mcp_res.get("result") or {}
                if r.get("isError"):
                    return None, None
                payload = _extract_mcp_payload(r)
                if not isinstance(payload, dict):
                    return None, None
                batch = payload.get("list") or payload.get("accounts") or []
                if not isinstance(batch, list):
                    break
                for raw in batch:
                    if not isinstance(raw, dict):
                        continue
                    v_uid = str(raw.get("uid") or "").strip()
                    if not v_uid or v_uid in seen_uids:
                        continue
                    seen_uids.add(v_uid)
                    items.append(
                        {
                            "uid": v_uid,
                            "platform": str(raw.get("platform") or "").strip(),
                            "nickname": str(raw.get("nickname") or "").strip(),
                            "login_status": str(raw.get("loginStatus") or raw.get("login_status") or "").strip(),
                        }
                    )
                total_remote = payload.get("total")
                if len(batch) < page_size:
                    break
                if total_remote is not None and len(items) >= int(total_remote):
                    break
                page += 1
        except Exception:
            return None, None

        if not items:
            return None, None
        items.sort(key=lambda x: (x["uid"], x["platform"]))
        digest = hashlib.sha256(
            json.dumps(items, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        should_send = (
            self._account_snapshot_dirty
            or digest != self._last_account_snapshot_hash
            or (now_mono - self._last_account_snapshot_sent_ts) >= self._account_snapshot_full_sec
        )
        if not should_send:
            return None, None
        return items, digest

    def heartbeat_once(self, *, fast_keepalive: bool = False) -> dict[str, Any]:
        if not self.node_secret or (not self.server_url and self._server_client is None):
            raise RuntimeError("本机执行端尚未完成配对")
        ready, caps = self.probe_local_mcp(reuse_session=True, timeout=2.5 if fast_keepalive else 4.0)
        daemon_ok = detect_daemon_installed(self.state_dir)
        gui_hot_upgrade = (
            self.install_kind != "gui_app"
            or os.environ.get("ACQ_VCAT_HOT_UPGRADE_ENABLED") == "1"
        )
        if fast_keepalive and self._cached_host_caps and self.plugin_manager:
            workshop_caps = {
                **self._cached_host_caps,
                "installed_packs": self.plugin_manager.list_installed(),
            }
        else:
            workshop_caps = self._collect_workshop_caps()
        caps = {
            **caps,
            **workshop_caps,
            "agent_version": AGENT_VERSION,
            "supports_self_upgrade": True,
            "supports_gui_hot_upgrade": gui_hot_upgrade,
            "supports_self_uninstall": True,
            "install_kind": self.install_kind,
            "daemon_installed": daemon_ok,
            "channel": "long_poll" if self.poll_wait > 0 else "short_poll",
            "os_platform": platform.system().lower(),
            "arch": platform.machine().lower(),
            "hostname": detect_device_name(),
            "machine_id": self.machine_id or None,
            "pid": os.getpid(),
            "local_port": self.local_port,
            "agent_home": str(Path(__file__).resolve().parent),
        }
        payload: dict[str, Any] = {
            "mcp_ready": ready,
            "vcat_version": caps.get("server_version", "3.1.0"),
            "local_port": self.local_port,
            "machine_id": self.machine_id or None,
            "capabilities": caps,
        }
        snapshot_digest: str | None = None
        if ready and not fast_keepalive:
            snap_items, snapshot_digest = self._collect_account_snapshot_for_heartbeat()
            if snap_items:
                payload["accounts_snapshot"] = snap_items
        if self._pending_name_sync and self.node_name:
            payload["node_name"] = self.node_name
        try:
            resp = self._post_server("/internal/agents/heartbeat", payload, timeout=15.0)
            _raise_for_status(resp)
            data = resp.json()
        except httpx.HTTPStatusError as exc:
            self.last_heartbeat_ok = False
            self.consecutive_heartbeat_failures += 1
            if exc.response.status_code == 401:
                self.credentials_invalid = True
                self.last_heartbeat_error = "执行节点凭据已吊销或失效 (HTTP 401)，请一键重新配对"
            else:
                self.last_heartbeat_error = f"服务端心跳返回 HTTP {exc.response.status_code}"
            raise
        except Exception as exc:
            self.last_heartbeat_ok = False
            self.consecutive_heartbeat_failures += 1
            self.last_heartbeat_error = f"心跳上报失败: {str(exc)[:160]}"
            raise

        self._last_heartbeat_mono = time.monotonic()
        self.last_heartbeat_at = datetime.now(timezone.utc).isoformat()
        self.last_heartbeat_ok = True
        self.last_heartbeat_error = None
        self.consecutive_heartbeat_failures = 0
        self.credentials_invalid = False
        if snapshot_digest:
            self._last_account_snapshot_hash = snapshot_digest
            self._last_account_snapshot_sent_ts = time.monotonic()
            self._account_snapshot_dirty = False
        srv_name = str(data.get("node_name") or "").strip()
        srv_owner = str(data.get("owner_user_id") or "").strip()
        srv_exp_ver = str(data.get("expected_agent_version") or "").strip()
        srv_pkg_sha = str(data.get("package_sha256") or "").strip().lower()
        changed = False
        with self._state_lock:
            if self._pending_name_sync:
                self._pending_name_sync = False
                changed = True
            if srv_name and srv_name != self.node_name:
                self.node_name = srv_name
                changed = True
            if srv_owner and srv_owner != self.owner_user_id:
                self.owner_user_id = srv_owner
                changed = True
            if srv_exp_ver:
                self.last_expected_agent_version = srv_exp_ver
            if srv_pkg_sha:
                self.last_expected_package_sha256 = srv_pkg_sha
            srv_policy = data.get("runtime_policy")
            srv_policy_ver = str(data.get("runtime_policy_version") or "").strip()
            if isinstance(srv_policy, dict):
                prev_browsers = list(self.runtime_policy.get("extra_browser_paths") or [])
                prev_fonts = list(self.runtime_policy.get("extra_font_paths") or [])
                self.runtime_policy = dict(srv_policy)
                self.last_runtime_policy_version = str(srv_policy.get("policy_version") or srv_policy_ver)
                sr_mod = _load_skill_runtime()
                if sr_mod is not None and hasattr(sr_mod, "apply_runtime_policy"):
                    sr_mod.apply_runtime_policy(srv_policy)
                if (
                    list(srv_policy.get("extra_browser_paths") or []) != prev_browsers
                    or list(srv_policy.get("extra_font_paths") or []) != prev_fonts
                ):
                    self._cached_host_caps = None
            elif srv_policy_ver:
                self.last_runtime_policy_version = srv_policy_ver
            if changed and self.node_secret:
                self._save_credentials()
        return data

    def maybe_trigger_idle_hot_upgrade(
        self,
        *,
        now_mono: float | None = None,
        async_run: bool = True,
    ) -> dict[str, Any]:
        """Silently hot-upgrade L1 Python runtime when node has been completely idle for >= idle_upgrade_seconds."""
        policy = self.runtime_policy or {}
        if not bool(policy.get("auto_hot_upgrade", True)):
            return {"triggered": False, "reason": "disabled_by_policy"}
        expected_ver = str(self.last_expected_agent_version or "").strip()
        expected_sha = str(self.last_expected_package_sha256 or "").strip().lower()
        if not expected_ver or not expected_sha:
            return {"triggered": False, "reason": "no_server_target"}

        def _ver_tuple(v: str) -> tuple[int, ...]:
            nums = [int(x) for x in re.findall(r"\d+", str(v or ""))[:4]]
            return tuple(nums or [0])

        if _ver_tuple(expected_ver) <= _ver_tuple(AGENT_VERSION):
            return {"triggered": False, "reason": "already_up_to_date"}

        gui_hot_ok = (
            self.install_kind != "gui_app"
            or os.environ.get("ACQ_VCAT_HOT_UPGRADE_ENABLED") == "1"
            or callable(self._shell_upgrade_callback)
            or self.upgrade_target_path is not None
        )
        if not gui_hot_ok:
            return {"triggered": False, "reason": "gui_hot_upgrade_disabled"}

        with self._active_skill_jobs_lock:
            active_jobs = int(self._active_skill_jobs)
            idle_since = float(self._idle_since_mono)
        if active_jobs > 0:
            return {"triggered": False, "reason": "busy_running_jobs", "active_jobs": active_jobs}

        idle_threshold = max(10, int(policy.get("idle_upgrade_seconds", 60) or 60))
        cur_mono = time.monotonic() if now_mono is None else float(now_mono)
        idle_elapsed = cur_mono - idle_since
        if idle_elapsed < idle_threshold:
            return {
                "triggered": False,
                "reason": "idle_window_not_reached",
                "idle_elapsed_sec": round(idle_elapsed, 1),
                "idle_threshold_sec": idle_threshold,
            }

        with self._state_lock:
            if self._idle_upgrade_in_progress or self._idle_upgrade_attempted_sha == expected_sha:
                return {"triggered": False, "reason": "already_attempted_or_running"}
            self._idle_upgrade_in_progress = True
            self._idle_upgrade_attempted_sha = expected_sha

        def _do_upgrade() -> dict[str, Any]:
            try:
                return self._handle_internal_self_upgrade(
                    {
                        "target_version": expected_ver,
                        "expected_sha256": expected_sha,
                        "package_path": "/internal/agents/package",
                        "restart": True,
                    }
                )
            except Exception as exc:
                return {"upgraded": False, "error": str(exc)}
            finally:
                with self._state_lock:
                    self._idle_upgrade_in_progress = False

        if async_run:
            t = threading.Thread(target=_do_upgrade, daemon=True, name="idle-silent-hot-upgrade")
            t.start()
            return {"triggered": True, "async": True, "target_version": expected_ver, "sha256": expected_sha}
        res = _do_upgrade()
        return {"triggered": True, "async": False, "target_version": expected_ver, "result": res}

    def _maybe_sync_mcp_port(self) -> None:
        """If default MCP port is closed while ~/.vcat/local.config reports an active shifted port, adapt automatically."""
        if self._mcp_client is not None:
            return
        host, agent_port = _parse_mcp_host_port(self.mcp_url)
        if _probe_tcp_port(host, agent_port, timeout=0.35):
            return
        cfg = read_vcat_mcp_setting(vcat_home=self._vcat_home)
        cfg_port = cfg.get("mcp_port")
        if isinstance(cfg_port, int) and cfg_port != agent_port and _probe_tcp_port(host, cfg_port, timeout=0.35):
            new_url = f"http://{host}:{cfg_port}/mcp"
            self.mcp_url = new_url
            self._mcp_session_id = None
            try:
                persist_mcp_url(self.state_dir, new_url)
            except Exception:
                pass

    def get_vcat_status(self, *, refresh: bool = False) -> dict[str, Any]:
        with self._vcat_status_lock:
            now = time.monotonic()
            if not refresh and self._vcat_cache is not None and (now - self._vcat_cache_ts) < 1.5:
                return dict(self._vcat_cache)
            token_configured = bool((self.mcp_token or "").strip())
            if self._mcp_client is None:
                self._maybe_sync_mcp_port()
                host, port = _parse_mcp_host_port(self.mcp_url)
                port_open = _probe_tcp_port(host, port, timeout=0.4)
                self.last_mcp_port_open = port_open
                if port_open and token_configured and not self.last_mcp_ready:
                    try:
                        self.probe_local_mcp()
                    except Exception:
                        pass
                    if self.last_mcp_ready:
                        self.wake_heartbeat()
                elif not port_open and self.last_mcp_ready:
                    self.last_mcp_ready = False
                    self._mcp_session_id = None
                    self.last_mcp_error = f"本机发布端 ({host}:{port}) 未启动或未开启 MCP 服务"
                    self.wake_heartbeat()
            else:
                port_open = self.last_mcp_port_open

            if callable(self._vcat_inspector):
                info = dict(
                    self._vcat_inspector(
                        self.mcp_url,
                        mcp_ready=self.last_mcp_ready,
                        mcp_port_open=port_open,
                        mcp_token_configured=token_configured,
                        mcp_error=self.last_mcp_error,
                    )
                )
            else:
                info = inspect_local_vcat(
                    self.mcp_url,
                    mcp_ready=self.last_mcp_ready,
                    mcp_port_open=port_open,
                    mcp_token_configured=token_configured,
                    mcp_error=self.last_mcp_error,
                    vcat_home=self._vcat_home,
                )
            self._vcat_cache = dict(info)
            self._vcat_cache_ts = time.monotonic()
            return info

    def health_snapshot(self) -> dict[str, Any]:
        vcat_info = self.get_vcat_status(refresh=False)
        return {
            "agent_online": True,
            "paired": self.is_paired,
            "credentials_invalid": self.credentials_invalid,
            "agent_version": AGENT_VERSION,
            "mode": "client_local",
            "install_kind": self.install_kind,
            "daemon_installed": detect_daemon_installed(self.state_dir),
            "supports_self_upgrade": True,
            "supports_gui_hot_upgrade": (
                self.install_kind != "gui_app"
                or os.environ.get("ACQ_VCAT_HOT_UPGRADE_ENABLED") == "1"
            ),
            "supports_self_uninstall": True,
            "supports_port_change": True,
            "supports_workbuddy_bridge": workbuddy_bridge is not None,
            "supports_workbuddy_mcp": workbuddy_bridge is not None,
            "supports_crm_scheduler": workbuddy_bridge is not None,
            "state_dir_hash": _state_dir_hash(self.state_dir),
            "machine_id": self.machine_id or None,
            "node_id": self.node_id or None,
            "node_name": self.node_name or None,
            "owner_user_id": self.owner_user_id or None,
            "server_url": self.server_url or None,
            "expected_agent_version": self.last_expected_agent_version,
            "expected_package_sha256": self.last_expected_package_sha256,
            "local_port": self.local_port,
            "mcp_ready": self.last_mcp_ready,
            "mcp_port_open": self.last_mcp_port_open,
            "mcp_token_configured": bool((self.mcp_token or "").strip()),
            "mcp_error": self.last_mcp_error,
            "mcp_tool_count": self.last_mcp_tool_count,
            "vcat": vcat_info,
            "last_heartbeat_at": self.last_heartbeat_at,
            "last_heartbeat_ok": self.last_heartbeat_ok,
            "last_heartbeat_error": self.last_heartbeat_error,
            "consecutive_heartbeat_failures": self.consecutive_heartbeat_failures,
            "last_poll_ok": self.last_poll_ok,
            "last_poll_error": self.last_poll_error,
            "os_platform": platform.system().lower(),
            "arch": platform.machine().lower(),
            "hostname": detect_device_name(),
            "pid": os.getpid(),
        }

    def diagnose_snapshot(self) -> dict[str, Any]:
        self._maybe_sync_mcp_port()
        self.probe_local_mcp()
        vcat_info = self.get_vcat_status(refresh=True)
        snap = self.health_snapshot()
        snap["vcat"] = vcat_info
        issues: list[dict[str, Any]] = []
        if not self.is_paired:
            issues.append(
                {
                    "code": "credentials_invalid" if self.credentials_invalid else "not_paired",
                    "severity": "error",
                    "message": self.last_heartbeat_error or "本机执行端尚未配对或凭据已吊销",
                    "suggested_action": "rebind_pair",
                }
            )
        elif self.last_heartbeat_ok is False:
            issues.append(
                {
                    "code": "heartbeat_failed",
                    "severity": "error",
                    "message": self.last_heartbeat_error or "心跳上报失败",
                    "suggested_action": "reconnect_heartbeat",
                }
            )
        vcat_status = str(vcat_info.get("status") or "")
        if vcat_status == "not_installed":
            issues.append(
                {
                    "code": "vcat_not_installed",
                    "severity": "warn",
                    "message": str(vcat_info.get("status_message") or "未检测到本机渠道推广器客户端，请先下载安装"),
                    "suggested_action": "download_vcat",
                }
            )
        elif vcat_status == "installed_not_running":
            issues.append(
                {
                    "code": "vcat_not_running",
                    "severity": "warn",
                    "message": str(vcat_info.get("status_message") or "本机渠道推广器尚未启动"),
                    "suggested_action": "launch_vcat",
                }
            )
        elif vcat_status == "running_mcp_disabled":
            issues.append(
                {
                    "code": "mcp_port_closed",
                    "severity": "warn",
                    "message": str(vcat_info.get("status_message") or "本机渠道推广器已启动但未开启 MCP 服务"),
                    "suggested_action": "enable_vcat_mcp",
                }
            )
        elif not snap["mcp_token_configured"]:
            issues.append(
                {
                    "code": "mcp_token_missing",
                    "severity": "warn",
                    "message": "未配置本机发布端服务令牌 (VCAT_MCP_TOKEN)",
                    "suggested_action": "update_mcp_token",
                }
            )
        elif not snap["mcp_ready"]:
            issues.append(
                {
                    "code": "mcp_error",
                    "severity": "warn",
                    "message": self.last_mcp_error or "本机发布端 MCP 连接异常",
                    "suggested_action": "update_mcp_token",
                }
            )
        if not snap["daemon_installed"]:
            issues.append(
                {
                    "code": "daemon_missing",
                    "severity": "info",
                    "message": "尚未检测到开机自启守护配置",
                    "suggested_action": "ensure_daemon",
                }
            )
        return {
            **snap,
            "issues": issues,
            "log_tail": _read_tail_log_lines(self.state_dir, max_lines=20),
        }

    def rebind_local_port(
        self,
        new_port: int,
        *,
        sync_user_env: bool = True,
        server_url: str = "",
    ) -> dict[str, Any]:
        target_port = _parse_port_value(new_port)
        if target_port is None:
            raise ValueError("服务端口范围须在 1024 至 65535 之间")
        target_srv = (server_url or self.server_url or "").strip().rstrip("/")
        if target_srv and not self.server_url:
            self.server_url = target_srv

        current_srv = self._helper_server
        current_bound_port: int | None = None
        if current_srv is not None:
            try:
                current_bound_port = int(current_srv.server_address[1])
            except Exception:
                current_bound_port = self.local_port

        if current_srv is not None and current_bound_port == target_port:
            self.local_port = target_port
            persist_agent_env(
                self.state_dir,
                self.server_url,
                local_port=target_port,
                sync_user_env=sync_user_env,
            )
            if self.is_paired:
                try:
                    self.heartbeat_once()
                except Exception:
                    pass
                self.wake_heartbeat()
            return {
                "ok": True,
                "previous_port": target_port,
                "local_port": target_port,
                "changed": False,
                "message": f"本机执行端已在端口 {target_port} 运行",
            }

        new_srv = start_local_helper_server(self, target_srv or self.server_url, port=target_port)
        if new_srv is None:
            occupier = inspect_port_occupier(
                target_port,
                expected_state_dir=self.state_dir,
                expected_server_url=target_srv or self.server_url,
            )
            suggested = find_available_local_port(
                18900 if target_port == 18899 else target_port + 1,
                exclude=target_port,
            )
            msg = _format_port_occupied_message(target_port, occupier, suggested)
            raise PortOccupiedError(target_port, msg, occupier=occupier, suggested_port=suggested)

        prev_port = self.local_port
        self.local_port = target_port
        self._helper_server = new_srv
        persist_agent_env(
            self.state_dir,
            self.server_url,
            local_port=target_port,
            sync_user_env=sync_user_env,
        )

        if current_srv is not None and current_srv is not new_srv:
            def _stop_old_server(srv_to_stop: ThreadingHTTPServer) -> None:
                time.sleep(0.35)
                try:
                    srv_to_stop.shutdown()
                    srv_to_stop.server_close()
                except Exception:
                    pass

            threading.Thread(target=_stop_old_server, args=(current_srv,), daemon=True, name="old-helper-stop").start()

        if self.is_paired:
            try:
                self.heartbeat_once()
            except Exception:
                pass
            self.wake_heartbeat()

        return {
            "ok": True,
            "previous_port": prev_port,
            "local_port": target_port,
            "changed": prev_port != target_port,
            "message": f"本机服务端口已切换为 {target_port} 并立即生效",
        }

    def repair_local(
        self,
        action: str = "reconnect_heartbeat",
        *,
        mcp_token: str = "",
        server_url: str = "",
        pair_code: str = "",
        node_name: str = "",
        replace_node_id: str = "",
        local_port: int | None = None,
        launch_id: str = "",
        launch_token: str = "",
        sync_user_env: bool = True,
    ) -> dict[str, Any]:
        act = (action or "reconnect_heartbeat").strip().lower()
        actions_done: list[str] = []

        if act in ("change_port", "start"):
            target_srv = (server_url or self.server_url or "").strip().rstrip("/")
            req_port = _parse_port_value(local_port)
            if act == "change_port" and req_port is None:
                raise ValueError("请填写有效的服务端口（1024-65535）")
            try:
                target_port = req_port if req_port is not None else self.local_port
                if act == "change_port" or target_port != self.local_port or self._helper_server is None:
                    port_res = self.rebind_local_port(
                        target_port,
                        sync_user_env=sync_user_env,
                        server_url=target_srv,
                    )
                    actions_done.append(port_res["message"])
                else:
                    if self.is_paired:
                        try:
                            self.heartbeat_once()
                        except Exception:
                            pass
                    self.wake_heartbeat()
                    actions_done.append(f"本机执行端已在端口 {self.local_port} 运行并刷新心跳")
            except PortOccupiedError as exc:
                if launch_id and launch_token and target_srv:
                    report_launch_status(
                        target_srv,
                        launch_id=launch_id,
                        launch_token=launch_token,
                        status="port_occupied",
                        error_code="PORT_OCCUPIED",
                        message=str(exc),
                        requested_port=exc.port,
                        suggested_port=exc.suggested_port,
                        node_id=self.node_id or None,
                        node_name=self.node_name or None,
                        occupier=exc.occupier,
                        http_client=self._server_client,
                    )
                raise
            if launch_id and launch_token and target_srv:
                report_launch_status(
                    target_srv,
                    launch_id=launch_id,
                    launch_token=launch_token,
                    status="started",
                    message=actions_done[-1],
                    requested_port=req_port or self.local_port,
                    active_port=self.local_port,
                    node_id=self.node_id or None,
                    node_name=self.node_name or None,
                    http_client=self._server_client,
                )
            return {
                "ok": True,
                "action": act,
                "local_port": self.local_port,
                "actions_done": actions_done,
                "diagnose": self.diagnose_snapshot(),
            }

        if act == "launch_vcat":
            vcat_info = self.get_vcat_status(refresh=True)
            if vcat_info.get("running"):
                return {
                    "ok": True,
                    "action": act,
                    "actions_done": ["本机渠道推广器已在运行中"],
                    "diagnose": self.diagnose_snapshot(),
                }
            if callable(self._vcat_launcher):
                ok_l, msg_l = self._vcat_launcher()
            else:
                ok_l, msg_l = launch_local_vcat(install_path=vcat_info.get("install_path"))
            actions_done.append(msg_l)
            if ok_l and self._vcat_launcher is None:
                time.sleep(0.8)
            self._vcat_cache = None
            diag = self.diagnose_snapshot()
            if ok_l and self.is_paired and diag.get("mcp_ready"):
                try:
                    self.heartbeat_once()
                    actions_done.append("已立即上报就绪状态至服务端")
                except Exception:
                    pass
                self.wake_heartbeat()
            return {
                "ok": ok_l,
                "action": act,
                "error": None if ok_l else msg_l,
                "actions_done": actions_done,
                "diagnose": diag,
            }

        if act == "update_mcp_token" or (act == "auto" and (mcp_token or "").strip()):
            clean_tok = (mcp_token or "").strip()
            if not clean_tok:
                raise ValueError("请填写本机渠道推广器服务令牌 (VCAT_MCP_TOKEN)")
            self.mcp_token = clean_tok
            persist_mcp_token(self.state_dir, clean_tok)
            self._mcp_session_id = None
            self._vcat_cache = None
            self._maybe_sync_mcp_port()
            self.probe_local_mcp()
            actions_done.append("已更新本机发布端服务令牌")
            if self.is_paired:
                try:
                    self.heartbeat_once()
                    actions_done.append("已立即上报心跳至服务端")
                except Exception as exc:
                    actions_done.append(f"心跳重试失败: {exc}")
            self.wake_heartbeat()
            return {"ok": True, "action": act, "actions_done": actions_done, "diagnose": self.diagnose_snapshot()}

        if act == "rebind_pair" or (act == "auto" and (pair_code or "").strip()):
            target_srv = (server_url or self.server_url).strip()
            res = self.pair_from_web(
                server_url=target_srv,
                pair_code=pair_code,
                node_name=node_name,
                mcp_token=mcp_token,
                replace_node_id=replace_node_id,
                sync_user_env=sync_user_env,
            )
            actions_done.append("已完成重新配对并立即上报心跳")
            return {"ok": True, "action": act, "actions_done": actions_done, "pair": res, "diagnose": self.diagnose_snapshot()}

        if act == "ensure_daemon":
            ok_d, msg_d = ensure_os_daemon(self.state_dir, self.server_url, install_kind=self.install_kind)
            actions_done.append(msg_d)
            if self.is_paired:
                try:
                    self.heartbeat_once()
                except Exception:
                    pass
            self.wake_heartbeat()
            return {"ok": ok_d, "action": act, "actions_done": actions_done, "diagnose": self.diagnose_snapshot()}

        # reconnect_heartbeat / auto fallback
        if (mcp_token or "").strip():
            self.mcp_token = mcp_token.strip()
            persist_mcp_token(self.state_dir, self.mcp_token)
            actions_done.append("已更新本机发布端服务令牌")
        self._mcp_session_id = None
        if self.is_paired:
            try:
                self.heartbeat_once()
                actions_done.append("已强制重连并成功上报心跳")
                self.wake_heartbeat()
                return {"ok": True, "action": act, "actions_done": actions_done, "diagnose": self.diagnose_snapshot()}
            except Exception as exc:
                self.wake_heartbeat()
                return {
                    "ok": False,
                    "action": act,
                    "error": str(exc),
                    "actions_done": actions_done,
                    "diagnose": self.diagnose_snapshot(),
                }
        return {
            "ok": False,
            "action": act,
            "error": "本机执行端尚未配对或凭据已失效，请执行重新配对",
            "actions_done": actions_done,
            "diagnose": self.diagnose_snapshot(),
        }

    def _handle_internal_self_uninstall(self, args: dict[str, Any]) -> dict[str, Any]:
        delay_sec = float(args.get("delay_sec") or 1.5)
        dry_run = bool(args.get("dry_run", False)) or self.uninstall_dry_run
        info = schedule_detached_uninstall(self.state_dir, delay_sec=delay_sec, dry_run=dry_run)
        if not dry_run:
            def _delayed_exit() -> None:
                time.sleep(max(0.4, min(delay_sec * 0.6, 1.0)))
                os._exit(0)

            threading.Thread(target=_delayed_exit, daemon=True, name="agent-self-uninstall-exit").start()
        return {
            "uninstalling": True,
            "agent_version": AGENT_VERSION,
            "install_kind": self.install_kind,
            **info,
        }

    def _load_receipts(self) -> dict[str, Any]:
        with self._receipts_lock:
            if not self.receipts_path.is_file():
                return {}
            try:
                return json.loads(self.receipts_path.read_text(encoding="utf-8"))
            except Exception:
                return {}

    def _save_receipt(self, action_id: str, result: dict[str, Any]) -> None:
        with self._receipts_lock:
            receipts: dict[str, Any] = {}
            if self.receipts_path.is_file():
                try:
                    receipts = json.loads(self.receipts_path.read_text(encoding="utf-8"))
                except Exception:
                    receipts = {}
            receipts[action_id] = {**result, "saved_at": datetime.now(timezone.utc).isoformat()}
            if len(receipts) > 400:
                ordered = sorted(
                    receipts.items(),
                    key=lambda kv: str((kv[1] or {}).get("saved_at") or ""),
                    reverse=True,
                )[:300]
                receipts = dict(ordered)
            tmp_path = self.receipts_path.with_suffix(".json.tmp")
            tmp_path.write_text(json.dumps(receipts, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp_path, self.receipts_path)

    @staticmethod
    def _safe_cache_stem(asset_id: str) -> str:
        """Sanitize asset_id into a cross-platform (Windows NTFS / POSIX) safe filename stem."""
        cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", str(asset_id or "asset")).strip(" ._")
        if not cleaned:
            cleaned = "asset"
        if len(cleaned) > 72:
            digest = hashlib.sha256(str(asset_id).encode("utf-8")).hexdigest()[:12]
            cleaned = f"{cleaned[:56]}_{digest}"
        return cleaned

    def _remember_local_sha256(self, sha256: str, file_path: Path) -> None:
        clean = str(sha256 or "").strip().lower()
        if len(clean) != 64:
            return
        try:
            resolved = Path(file_path).resolve()
        except OSError:
            return
        lock = getattr(self, "_local_sha256_lock", None)
        mapping = getattr(self, "_local_sha256_paths", None)
        if lock is None or not isinstance(mapping, dict):
            return
        with lock:
            if len(mapping) >= 256 and clean not in mapping:
                oldest_key = next(iter(mapping))
                mapping.pop(oldest_key, None)
            mapping[clean] = resolved

    @staticmethod
    def _parse_content_range(header_val: str | None) -> tuple[int, int, int] | None:
        raw = str(header_val or "").strip()
        m = re.match(r"^bytes\s+(\d+)-(\d+)/(\d+|\*)$", raw, re.IGNORECASE)
        if not m:
            return None
        start = int(m.group(1))
        end = int(m.group(2))
        total = int(m.group(3)) if m.group(3).isdigit() else 0
        if end < start:
            return None
        return start, end, total

    @staticmethod
    def _is_retryable_download_error(exc: Exception) -> bool:
        if isinstance(
            exc,
            (
                httpx.TimeoutException,
                httpx.NetworkError,
                httpx.ProtocolError,
                httpx.StreamError,
                TimeoutError,
                ConnectionError,
            ),
        ):
            return True
        if isinstance(exc, httpx.HTTPStatusError):
            code = exc.response.status_code if exc.response is not None else 0
            return code in (408, 429, 500, 502, 503, 504)
        if isinstance(exc, OSError):
            import errno as _errno
            non_retry_errnos = {
                getattr(_errno, name, -1)
                for name in ("EINVAL", "ENOSPC", "EACCES", "EPERM", "EROFS", "ENOENT", "EISDIR", "ENAMETOOLONG")
            }
            if exc.errno in non_retry_errnos:
                return False
            return True
        return False

    def _find_reusable_local_file_by_sha256(
        self,
        expected_sha: str,
        target: Path,
        *,
        expected_size: int = 0,
    ) -> Path | None:
        want = str(expected_sha or "").strip().lower()
        if len(want) != 64:
            return None
        candidates: list[Path] = []
        seen: set[str] = set()

        def _add_candidate(p: Path | None) -> None:
            if p is None:
                return
            try:
                rp = p.resolve()
            except OSError:
                return
            key = str(rp)
            if key in seen or rp.suffix in (".part", ".tmp"):
                return
            seen.add(key)
            candidates.append(rp)

        # 1) Same sha12 tag already cached under media_cache (even under a different asset_id)
        try:
            for cached in self.cache_dir.glob(f"*_{want[:12]}*"):
                if cached.is_file() and not cached.name.endswith((".part", ".tmp")):
                    _add_candidate(cached)
        except OSError:
            pass

        # 2) Recently uploaded local workshop artifacts remembered in memory
        sha_lock = getattr(self, "_local_sha256_lock", None)
        sha_map = getattr(self, "_local_sha256_paths", None)
        mem_path = None
        if sha_lock is not None and isinstance(sha_map, dict):
            with sha_lock:
                mem_path = sha_map.get(want)
        if mem_path is not None:
            _add_candidate(mem_path)

        # 3) LocalAssetRegistry (persisted local workshop outputs under workspace/outputs/)
        local_assets = getattr(self, "local_assets", None)
        if local_assets is not None and hasattr(local_assets, "find_by_sha256"):
            try:
                found = local_assets.find_by_sha256(want, expected_size=expected_size or None)
                if found is not None:
                    _add_candidate(found[0])
            except Exception:
                pass

        cache_root = str(self.cache_dir.resolve())
        for cand in candidates:
            if not cand.is_file():
                continue
            if expected_size > 0:
                try:
                    if cand.stat().st_size != expected_size:
                        continue
                except OSError:
                    continue
            try:
                if _sha256_file(cand) != want:
                    continue
            except OSError:
                continue
            if cand == target.resolve() or str(cand).startswith(cache_root + os.sep):
                return cand
            # Isolate workspace outputs into media_cache via atomic copy so downstream FFmpeg writing
            # to workspace/outputs/<job_id>/video.mp4 can never collide with its own input file.
            tmp_copy = target.with_suffix(target.suffix + f".{os.getpid()}.copy.tmp")
            try:
                shutil.copy2(cand, tmp_copy)
                tmp_copy.replace(target)
                return target
            except OSError:
                try:
                    tmp_copy.unlink(missing_ok=True)
                except OSError:
                    pass
                continue
        return None

    def _stream_download_asset(self, action_id: str, ref: dict[str, Any]) -> str:
        asset_id = str(ref["asset_id"])
        expected = str(ref.get("sha256") or "").strip().lower()
        display_name = str(ref.get("filename") or asset_id)
        ext = Path(str(ref.get("filename") or "")).suffix.lower() or ".bin"
        ext = re.sub(r'[^a-z0-9.]+', "", ext) or ".bin"
        if not ext.startswith("."):
            ext = f".{ext}"
        tag = expected[:12] if expected else "raw"
        safe_stem = self._safe_cache_stem(asset_id)
        target = (self.cache_dir / f"{safe_stem}_{tag}{ext}").resolve()
        total_expected = int(ref.get("bytes") or ref.get("size_bytes") or 0)

        if target.is_file() and expected:
            if _sha256_file(target) == expected:
                return str(target)

        if expected:
            reused = self._find_reusable_local_file_by_sha256(
                expected,
                target,
                expected_size=total_expected,
            )
            if reused is not None:
                size_now = reused.stat().st_size if reused.is_file() else total_expected
                self._report_progress(
                    action_id,
                    "downloading",
                    message=f"已命中本机素材缓存 {display_name}（跳过重复下载）",
                    percent=10,
                    downloaded_bytes=size_now,
                    total_bytes=size_now,
                    extend_lease_sec=300,
                )
                return str(reused)

        part_path = target.with_suffix(target.suffix + f".{os.getpid()}.part")
        path = f"/internal/agents/assets/{asset_id}"
        params = {"action_id": action_id}
        max_attempts = max(1, int(os.environ.get("VCAT_ASSET_DOWNLOAD_RETRIES", "4") or "4"))
        read_timeout = max(5.0, float(os.environ.get("VCAT_ASSET_DOWNLOAD_READ_TIMEOUT", "45.0") or "45.0"))
        backoff_base = max(0.0, float(os.environ.get("VCAT_ASSET_DOWNLOAD_RETRY_BACKOFF", "1.5") or "1.5"))

        class _RangeResetRetry(RuntimeError):
            pass

        self._report_progress(
            action_id,
            "downloading",
            message=f"正在从服务端拉取素材 {display_name}...",
            percent=6,
            downloaded_bytes=0,
            total_bytes=total_expected,
            extend_lease_sec=300,
        )

        def _consume_stream(resp: httpx.Response, resume_offset: int) -> bool:
            nonlocal total_expected
            if resp.status_code == 416 and resume_offset > 0:
                if expected and part_path.is_file() and _sha256_file(part_path) == expected:
                    return True
                try:
                    part_path.unlink(missing_ok=True)
                except OSError:
                    pass
                raise _RangeResetRetry("HTTP 416 Range 偏移失效，重置从头下载")

            _raise_for_status(resp)
            cl = resp.headers.get("content-length")
            content_len = int(cl) if (cl and cl.isdigit()) else 0

            if resume_offset > 0 and resp.status_code == 206:
                cr = self._parse_content_range(resp.headers.get("content-range"))
                if cr is None or cr[0] != resume_offset:
                    try:
                        part_path.unlink(missing_ok=True)
                    except OSError:
                        pass
                    raise _RangeResetRetry("Content-Range 起始偏移不匹配，重置从头下载")
                open_mode = "ab"
                downloaded = resume_offset
                if cr[2] > 0:
                    total_expected = cr[2]
                elif content_len > 0:
                    total_expected = resume_offset + content_len
            else:
                open_mode = "wb"
                downloaded = 0
                if content_len > 0:
                    total_expected = content_len

            last_report = time.monotonic()
            with open(part_path, open_mode) as fh:
                for chunk in resp.iter_bytes():
                    if not chunk:
                        continue
                    fh.write(chunk)
                    downloaded += len(chunk)
                    if callable(self._on_tick):
                        try:
                            self._on_tick()
                        except Exception:
                            pass
                    now_m = time.monotonic()
                    if now_m - last_report >= 10.0:
                        pct = int(downloaded * 100 / total_expected) if total_expected > 0 else 0
                        mb = downloaded / (1024 * 1024)
                        stage_pct = max(6, min(18, 6 + int(pct * 12 / 100))) if total_expected > 0 else 8
                        self._report_progress(
                            action_id,
                            "downloading",
                            message=f"正在下载服务端素材 {display_name}（{mb:.1f} MB{f' / {pct}%' if total_expected else ''}）",
                            percent=stage_pct,
                            downloaded_bytes=downloaded,
                            total_bytes=total_expected,
                            extend_lease_sec=300,
                        )
                        last_report = now_m
            if total_expected > 0 and downloaded < total_expected:
                raise httpx.RemoteProtocolError(
                    f"素材下载提前中断 ({downloaded}/{total_expected} bytes)"
                )
            return True

        last_exc: Exception | None = None
        for attempt in range(1, max_attempts + 1):
            resume_offset = 0
            if part_path.is_file():
                try:
                    resume_offset = part_path.stat().st_size
                except OSError:
                    resume_offset = 0
                if total_expected > 0 and resume_offset > total_expected:
                    try:
                        part_path.unlink(missing_ok=True)
                    except OSError:
                        pass
                    resume_offset = 0
                elif total_expected > 0 and resume_offset == total_expected and expected:
                    if _sha256_file(part_path) == expected:
                        part_path.replace(target)
                        return str(target)
                    try:
                        part_path.unlink(missing_ok=True)
                    except OSError:
                        pass
                    resume_offset = 0

            range_hdr = {"Range": f"bytes={resume_offset}-"} if resume_offset > 0 else {}
            req_headers = {**self._srv_headers(), "X-Supports-Oss-Redirect": "1", **range_hdr}
            try:
                redirect_url: str | None = None
                if self._server_client is not None:
                    with self._server_client.stream("GET", path, headers=req_headers, params=params) as resp:
                        if resp.status_code in (301, 302, 303, 307, 308) and resp.headers.get("location"):
                            redirect_url = resp.headers["location"]
                        else:
                            _consume_stream(resp, resume_offset)
                else:
                    srv_timeout = httpx.Timeout(connect=20.0, read=read_timeout, write=30.0, pool=20.0)
                    with httpx.Client(base_url=self.server_url, timeout=srv_timeout, follow_redirects=False, trust_env=False) as c:
                        with c.stream("GET", path, headers=req_headers, params=params) as resp:
                            if resp.status_code in (301, 302, 303, 307, 308) and resp.headers.get("location"):
                                redirect_url = resp.headers["location"]
                            else:
                                _consume_stream(resp, resume_offset)

                if redirect_url:
                    self._validate_external_url(redirect_url)
                    oss_timeout = httpx.Timeout(connect=20.0, read=max(read_timeout, 60.0), write=30.0, pool=20.0)
                    with httpx.Client(timeout=oss_timeout, follow_redirects=True, trust_env=False) as oss_c:
                        with oss_c.stream("GET", redirect_url, headers=range_hdr) as oss_resp:
                            _consume_stream(oss_resp, resume_offset)

                digest = _sha256_file(part_path)
                if expected and digest != expected:
                    try:
                        part_path.unlink(missing_ok=True)
                    except OSError:
                        pass
                    if attempt < max_attempts:
                        last_exc = ValueError(f"媒体文件校验失败(SHA-256不匹配): {asset_id}")
                        self._report_progress(
                            action_id,
                            "downloading",
                            message=f"素材 {display_name} 校验不一致，正在重新下载（第 {attempt + 1}/{max_attempts} 次）...",
                            percent=6,
                            downloaded_bytes=0,
                            total_bytes=total_expected,
                            extend_lease_sec=300,
                        )
                        if backoff_base > 0:
                            time.sleep(min(10.0, backoff_base * (2 ** (attempt - 1))))
                        continue
                    raise ValueError(f"媒体文件校验失败(SHA-256不匹配): {asset_id}")

                part_path.replace(target)
                return str(target)
            except _RangeResetRetry as exc:
                last_exc = exc
                if attempt < max_attempts:
                    continue
                break
            except Exception as exc:
                last_exc = exc
                retryable = self._is_retryable_download_error(exc)
                if retryable and attempt < max_attempts:
                    cur_bytes = part_path.stat().st_size if part_path.is_file() else 0
                    cur_mb = cur_bytes / (1024 * 1024)
                    delay = min(10.0, backoff_base * (2 ** (attempt - 1)))
                    err_brief = str(exc).strip()[:80] or type(exc).__name__
                    self._report_progress(
                        action_id,
                        "downloading",
                        message=(
                            f"素材 {display_name} 下载中断（{err_brief}），"
                            f"{'断点续传' if cur_bytes > 0 else '重新下载'}重试 "
                            f"({attempt + 1}/{max_attempts}，已下 {cur_mb:.1f} MB)..."
                        ),
                        percent=max(6, min(18, 6 + int((cur_bytes * 12) / total_expected))) if total_expected > 0 else 8,
                        downloaded_bytes=cur_bytes,
                        total_bytes=total_expected,
                        extend_lease_sec=300,
                    )
                    if delay > 0:
                        time.sleep(delay)
                    continue
                try:
                    part_path.unlink(missing_ok=True)
                except OSError:
                    pass
                raise

        try:
            part_path.unlink(missing_ok=True)
        except OSError:
            pass
        if last_exc is not None:
            raise last_exc
        raise RuntimeError(f"素材下载失败: {asset_id}")

    @staticmethod
    def _validate_external_url(url: str) -> None:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError("外链素材地址仅支持标准 http/https 协议")
        if parsed.username or parsed.password:
            raise ValueError("外链素材地址不允许包含内嵌凭据")
        host = parsed.hostname.strip().lower()
        if host in ("localhost", "localhost.localdomain") or host.endswith(".local"):
            raise ValueError(f"拒绝下载本机或局域网外链素材: {host}")
        try:
            addr_infos = socket.getaddrinfo(
                host,
                parsed.port or (443 if parsed.scheme == "https" else 80),
                type=socket.SOCK_STREAM,
            )
        except socket.gaierror as exc:
            raise ValueError(f"无法解析外链素材域名: {host}") from exc
        if not addr_infos:
            raise ValueError(f"无法解析外链素材地址: {host}")
        for info in addr_infos:
            ip_obj = ipaddress.ip_address(info[4][0])
            if (
                ip_obj.is_private
                or ip_obj.is_loopback
                or ip_obj.is_link_local
                or ip_obj.is_multicast
                or ip_obj.is_reserved
                or ip_obj.is_unspecified
            ):
                raise ValueError(f"拒绝访问非公网地址的外链素材: {host}")

    def _stream_download_url(self, action_id: str, url: str) -> str:
        self._validate_external_url(url)
        parsed = urlparse(url)
        ext = Path(parsed.path).suffix.lower() or ".bin"
        key = hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
        target = (self.cache_dir / f"url_{key}{ext}").resolve()
        if target.is_file() and target.stat().st_size > 0:
            return str(target)
        max_mb = max(10, int(os.environ.get("VCAT_MAX_EXTERNAL_MEDIA_MB", "512")))
        max_bytes = max_mb * 1024 * 1024
        part_path = target.with_suffix(target.suffix + f".{os.getpid()}.part")
        downloaded = 0
        last_report = time.monotonic()
        try:
            current_url = url
            with httpx.Client(timeout=httpx.Timeout(30.0, read=120.0), follow_redirects=False, trust_env=False) as c:
                for _ in range(6):
                    self._validate_external_url(current_url)
                    with c.stream("GET", current_url) as resp:
                        if resp.status_code in (301, 302, 303, 307, 308) and resp.headers.get("location"):
                            current_url = urljoin(current_url, resp.headers["location"])
                            continue
                        resp.raise_for_status()
                        cl = resp.headers.get("content-length")
                        total = int(cl) if (cl and cl.isdigit()) else 0
                        if total > max_bytes:
                            raise ValueError(f"外链素材体积超过上限（{max_mb} MB），已中止下载")
                        with open(part_path, "wb") as fh:
                            for chunk in resp.iter_bytes(chunk_size=1024 * 1024):
                                if not chunk:
                                    continue
                                downloaded += len(chunk)
                                if downloaded > max_bytes:
                                    raise ValueError(f"外链素材体积超过上限（{max_mb} MB），已中止下载")
                                fh.write(chunk)
                                if callable(self._on_tick):
                                    try:
                                        self._on_tick()
                                    except Exception:
                                        pass
                                if time.monotonic() - last_report >= 20.0:
                                    self._report_progress(
                                        action_id,
                                        "downloading",
                                        message=f"正在下载外链素材（{downloaded / (1024 * 1024):.1f} MB）",
                                        downloaded_bytes=downloaded,
                                        total_bytes=total,
                                        extend_lease_sec=300,
                                    )
                                    last_report = time.monotonic()
                        break
                else:
                    raise ValueError("外链素材重定向次数过多，已中止下载")
            part_path.replace(target)
            return str(target)
        except Exception:
            try:
                if part_path.exists():
                    part_path.unlink()
            except OSError:
                pass
            raise

    ALLOWED_LOCAL_MEDIA_EXTS = {
        ".mp4", ".mov", ".m4v", ".avi", ".mkv", ".webm",
        ".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp",
    }

    def _resolve_media_value(self, action_id: str, val: str, ref_by_token: dict[str, dict[str, Any]], *, is_media_field: bool, key_name: str = "") -> str:
        if val in ref_by_token:
            return self._stream_download_asset(action_id, ref_by_token[val])
        if not is_media_field:
            return val
        if key_name == "img":
            raise ValueError("追评图片仅允许使用已登记的 $ASSET 素材引用")
        if val.startswith("http://") or val.startswith("https://"):
            return self._stream_download_url(action_id, val)
        p = Path(val).expanduser()
        if p.suffix.lower() not in self.ALLOWED_LOCAL_MEDIA_EXTS:
            raise ValueError(f"不支持的本机媒体文件类型: {p.suffix or '(无后缀)'}")
        if not p.is_file() or not os.access(p, os.R_OK):
            raise LocalFileMissingError(f"本机媒体文件不存在或无权读取: {val}（请确认文件未被移动或删除）")
        return str(p.resolve())

    def _resolve_media_for_mcp(
        self,
        action_id: str,
        arguments: dict[str, Any],
        media_refs: list[dict[str, Any]],
    ) -> dict[str, Any]:
        ref_by_token: dict[str, dict[str, Any]] = {}
        for ref in media_refs:
            if not isinstance(ref, dict) or not ref.get("asset_id"):
                continue
            ref_by_token[f"$ASSET:{ref['asset_id']}"] = ref
            for alias_key in ("token", "placeholder"):
                alias = str(ref.get(alias_key) or "").strip()
                if alias:
                    ref_by_token[alias] = ref
        staged_cache: dict[str, str] = {}

        def _walk(obj: Any, *, key_name: str = "") -> Any:
            if isinstance(obj, dict):
                return {k: _walk(v, key_name=k) for k, v in obj.items()}
            if isinstance(obj, list):
                return [_walk(item, key_name=key_name) for item in obj]
            if isinstance(obj, str):
                is_media = key_name in MEDIA_ARG_KEYS or key_name == "img"
                if obj in staged_cache:
                    return staged_cache[obj]
                if obj in ref_by_token or is_media:
                    resolved = self._resolve_media_value(
                        action_id, obj, ref_by_token, is_media_field=is_media, key_name=key_name
                    )
                    staged_cache[obj] = resolved
                    return resolved
            return obj

        return _walk(arguments)

    def _handle_internal_self_upgrade(self, args: dict[str, Any]) -> dict[str, Any]:
        target_version = str(args.get("target_version") or "").strip()
        package_path = str(args.get("package_path") or "/internal/agents/package").strip()
        expected_sha = str(args.get("expected_sha256") or "").strip().lower()
        should_restart = bool(args.get("restart", True))
        if not package_path.startswith("/internal/agents/"):
            raise ValueError("拒绝从非官方内部路径下载 Agent 升级包")

        resp = self._get_server(package_path, timeout=45.0)
        _raise_for_status(resp)
        new_code = resp.content
        if len(new_code) < 1024:
            raise ValueError("升级包内容异常过短，已中止升级")
        actual_sha = hashlib.sha256(new_code).hexdigest()
        header_sha = (resp.headers.get("X-Package-Sha256") or "").strip().lower()
        if expected_sha and actual_sha != expected_sha:
            raise ValueError("Agent 升级包 SHA-256 与预期不匹配，已中止升级")
        if header_sha and actual_sha != header_sha:
            raise ValueError("Agent 升级包 SHA-256 与响应头不匹配，已中止升级")

        # Compile + runtime compatibility preflight BEFORE overwriting disk or restarting
        _validate_upgrade_script_compatibility(new_code)

        resolved_target_ver = target_version or (resp.headers.get("X-Agent-Version") or AGENT_VERSION)
        if callable(self._shell_upgrade_callback):
            cb_res = self._shell_upgrade_callback(
                target_version=resolved_target_ver,
                sha256=actual_sha,
                code_bytes=new_code,
                should_restart=should_restart,
            )
            return {
                "upgraded": True,
                "previous_version": AGENT_VERSION,
                "target_version": resolved_target_ver,
                "sha256": actual_sha,
                "gui_hot_upgrade": True,
                "worker_profile_migration": True,
                "restarting": False,
                **(cb_res if isinstance(cb_res, dict) else {}),
            }

        is_gui_overlay = False
        if self.upgrade_target_path is not None:
            target_file = Path(self.upgrade_target_path).resolve()
        elif self.install_kind == "gui_app" or getattr(sys, "frozen", False):
            # GUI installers live under read-only /Applications or Program Files;
            # always write hot-upgraded runtime into user-writable state_dir/runtime/vcat_agent.py.
            target_file = (self.state_dir / "runtime" / "vcat_agent.py").resolve()
            is_gui_overlay = True
        else:
            home_env = (os.environ.get("ACQ_VCAT_AGENT_HOME") or "").strip()
            app_dir = Path(home_env).expanduser().resolve() if home_env else Path(__file__).resolve().parent
            target_file = app_dir / "vcat_agent.py"

        target_file.parent.mkdir(parents=True, exist_ok=True)
        if target_file.is_file():
            backup_file = target_file.with_suffix(".py.bak")
            shutil.copy2(target_file, backup_file)
        tmp_file = target_file.parent / f".vcat_agent_upgrade_{secrets.token_hex(4)}.tmp"
        try:
            tmp_file.write_bytes(new_code)
            try:
                os.chmod(tmp_file, 0o755)
            except OSError:
                pass
            os.replace(tmp_file, target_file)
        except Exception:
            try:
                if tmp_file.exists():
                    tmp_file.unlink()
            except OSError:
                pass
            raise

        if should_restart:
            def _delayed_restart() -> None:
                time.sleep(1.2)
                if is_gui_overlay or getattr(sys, "frozen", False):
                    if os.name == "nt":
                        try:
                            flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                            subprocess.Popen(
                                [sys.executable, *sys.argv[1:]],
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL,
                                creationflags=flags,
                            )
                        except OSError:
                            pass
                        os._exit(0)
                    else:
                        try:
                            os.execv(sys.executable, [sys.executable, *sys.argv[1:]])
                        except OSError:
                            pass
                        os._exit(0)
                if os.name != "nt":
                    try:
                        os.execv(sys.executable, [sys.executable, str(target_file), *sys.argv[1:]])
                    except OSError:
                        pass
                os._exit(0)

            threading.Thread(target=_delayed_restart, daemon=True, name="agent-self-restart").start()

        return {
            "upgraded": True,
            "previous_version": AGENT_VERSION,
            "target_version": target_version or (resp.headers.get("X-Agent-Version") or AGENT_VERSION),
            "sha256": actual_sha,
            "target_file": str(target_file),
            "gui_hot_upgrade": is_gui_overlay,
            "restarting": should_restart,
        }

    @staticmethod
    def _is_command_expired(cmd: dict[str, Any]) -> bool:
        raw_exp = str(cmd.get("expires_at") or "").strip()
        if not raw_exp:
            return False
        now_iso = datetime.now(timezone.utc).isoformat()
        return raw_exp < now_iso

    def poll_once(self, *, lanes: str | None = None) -> bool:
        if not self.is_paired:
            return False
        try:
            params: dict[str, Any] = {}
            if self.poll_wait > 0:
                params["wait"] = self.poll_wait
            if lanes:
                params["lanes"] = lanes
            if params:
                resp = self._post_server(
                    "/internal/agents/poll",
                    {},
                    params=params,
                    timeout=max(30.0, self.poll_wait + 15.0) if self.poll_wait > 0 else 30.0,
                )
            else:
                resp = self._post_server("/internal/agents/poll", {})
            _raise_for_status(resp)
            self.last_poll_ok = True
            self.last_poll_error = None
        except httpx.HTTPStatusError as exc:
            self.last_poll_ok = False
            if exc.response.status_code == 401:
                self.credentials_invalid = True
                self.last_poll_error = "执行节点凭据已吊销或失效 (HTTP 401)"
                self.last_heartbeat_ok = False
                self.last_heartbeat_error = self.last_poll_error
            else:
                self.last_poll_error = f"长轮询返回 HTTP {exc.response.status_code}"
            raise
        except Exception as exc:
            self.last_poll_ok = False
            self.last_poll_error = str(exc)[:160]
            raise
        cmd = resp.json().get("command")
        if not cmd:
            return False

        action_id = str(cmd["action_id"])
        tool_name = str(cmd["tool_name"])
        cmd_lane = str(cmd.get("lane") or "").strip() or (
            "instant_read" if tool_name in INSTANT_READ_AGENT_TOOLS else "throttled"
        )
        cmd_priority = int(cmd.get("priority") if cmd.get("priority") is not None else 50)
        requires_rate_limit = bool(
            cmd.get("requires_rate_limit")
            if cmd.get("requires_rate_limit") is not None
            else (cmd_lane != "instant_read")
        )

        # Skip expired non-heavy commands immediately without wasting local MCP quota
        if cmd_lane != "heavy_publish" and self._is_command_expired(cmd):
            exp_res = {
                "ok": False,
                "status": "EXPIRED",
                "payload": None,
                "error_message": "指令在执行端开始前已超时过期，已自动跳过",
            }
            _raise_for_status(self._post_server(f"/internal/agents/commands/{action_id}/result", exp_res))
            return True

        receipts = self._load_receipts() if cmd_lane != "instant_read" else {}
        if action_id in receipts:
            _raise_for_status(self._post_server(f"/internal/agents/commands/{action_id}/result", receipts[action_id]))
            return True

        if tool_name not in ALLOWED_AGENT_TOOLS:
            res = {"ok": False, "status": "FAILED", "payload": None, "error_message": f"拒绝执行未授权工具: {tool_name}"}
            self._save_receipt(action_id, res)
            _raise_for_status(self._post_server(f"/internal/agents/commands/{action_id}/result", res))
            return True

        if tool_name == "internal_self_upgrade":
            try:
                payload = self._handle_internal_self_upgrade(cmd.get("arguments") or {})
                res = {"ok": True, "status": "SUCCEEDED", "payload": payload, "error_message": None}
            except Exception as exc:
                res = {"ok": False, "status": "FAILED", "payload": None, "error_message": str(exc)}
            self._save_receipt(action_id, res)
            _raise_for_status(self._post_server(f"/internal/agents/commands/{action_id}/result", res))
            return True

        if tool_name == "internal_self_uninstall":
            try:
                payload = self._handle_internal_self_uninstall(cmd.get("arguments") or {})
                res = {"ok": True, "status": "SUCCEEDED", "payload": payload, "error_message": None}
            except Exception as exc:
                res = {"ok": False, "status": "FAILED", "payload": None, "error_message": str(exc)}
            self._save_receipt(action_id, res)
            _raise_for_status(self._post_server(f"/internal/agents/commands/{action_id}/result", res))
            return True

        if tool_name in {
            "plugin_inspect",
            "plugin_install",
            "plugin_uninstall",
            "plugin_prune_cache",
            "local_asset_probe",
            "skill_plan_run",
            "skill_plan_cancel",
            "skill_plan_pause",
        }:
            try:
                payload = self._handle_workshop_tool(action_id, tool_name, cmd)
                if isinstance(payload, dict) and payload.get("paused_preempted"):
                    res = {
                        "ok": False,
                        "status": "PAUSED_PREEMPTED",
                        "payload": payload,
                        "error_message": None,
                    }
                else:
                    res = {"ok": True, "status": "SUCCEEDED", "payload": payload, "error_message": None}
            except Exception as exc:
                res = {"ok": False, "status": "FAILED", "payload": None, "error_message": str(exc)}
            if cmd_lane != "instant_read":
                self._save_receipt(action_id, res)
            _raise_for_status(self._post_server(f"/internal/agents/commands/{action_id}/result", res))
            return True

        stop_renew = threading.Event()
        renew_thread: threading.Thread | None = None
        is_instant = cmd_lane == "instant_read" and not requires_rate_limit
        gate_acquired = False
        try:
            # Stage A: Media download runs OUTSIDE the B-class MCP gate so large video downloads never block reads/replies
            args = self._resolve_media_for_mcp(action_id, cmd.get("arguments") or {}, cmd.get("media_refs") or [])

            is_long = tool_name in LONG_RUNNING_MCP_TOOLS
            call_timeout = 300.0 if is_long else (15.0 if is_instant else 30.0)

            if not is_instant:
                self._throttled_gate.acquire(priority=cmd_priority)
                gate_acquired = True
                if cmd_lane != "heavy_publish" and self._is_command_expired(cmd):
                    res = {
                        "ok": False,
                        "status": "EXPIRED",
                        "payload": None,
                        "error_message": "指令在等待本机执行通道期间已超时过期",
                    }
                    _raise_for_status(self._post_server(f"/internal/agents/commands/{action_id}/result", res))
                    return True
                if requires_rate_limit and self.min_interval_sec > 0:
                    elapsed = time.monotonic() - self._last_mcp_ts
                    if self._last_mcp_ts > 0 and elapsed < self.min_interval_sec:
                        time.sleep(self.min_interval_sec - elapsed)
                    self._last_mcp_ts = time.monotonic()

            if is_long:
                self._report_progress(
                    action_id,
                    "submitting",
                    message="素材就绪，正在提交至本机发布端...",
                    extend_lease_sec=300,
                )

                def _keep_lease_alive() -> None:
                    started = time.monotonic()
                    while not stop_renew.wait(20.0):
                        sec = int(time.monotonic() - started)
                        self._report_progress(
                            action_id,
                            "submitting",
                            message=f"本机发布端正在处理提交（已耗时 {sec} 秒），请耐心等待...",
                            extend_lease_sec=300,
                        )

                renew_thread = threading.Thread(target=_keep_lease_alive, daemon=True)
                renew_thread.start()

            mcp_res = self._call_mcp_tool(tool_name, args, timeout=call_timeout)
            if "error" in mcp_res:
                res = {"ok": False, "status": "FAILED", "payload": mcp_res["error"], "error_message": str(mcp_res["error"])}
            else:
                r = mcp_res.get("result") or {}
                payload = _extract_mcp_payload(r)
                is_err = bool(r.get("isError"))
                res = {
                    "ok": not is_err,
                    "status": "FAILED" if is_err else "SUCCEEDED",
                    "payload": payload,
                    "error_message": str(payload) if is_err else None,
                }
        except LocalFileMissingError as exc:
            res = {
                "ok": False,
                "status": "FAILED",
                "error_class": "LOCAL_FILE_MISSING",
                "payload": None,
                "error_message": str(exc),
            }
        except httpx.TimeoutException as exc:
            res = {"ok": False, "status": "UNKNOWN", "payload": None, "error_message": f"本机发布端响应超时: {exc}"}
        except Exception as exc:
            res = {"ok": False, "status": "FAILED", "payload": None, "error_message": str(exc)}
        finally:
            if gate_acquired:
                self._throttled_gate.release()
            stop_renew.set()
            if renew_thread is not None:
                renew_thread.join(timeout=1.0)

        if cmd_lane != "instant_read":
            self._save_receipt(action_id, res)
        if tool_name in {
            "vcat_create_publish_task",
            "vcat_create_draft",
            "vcat_publish_draft",
            "vcat_refresh_account_stats",
            "vcat_start_post_sync",
            "vcat_verify_account",
            "vcat_verify_accounts",
            "vcat_create_login_link",
            "vcat_delete_login_link",
            "vcat_remove_account",
            "vcat_reply_comment",
            "vcat_send_message",
        } or not res.get("ok"):
            self._account_snapshot_dirty = True
        _raise_for_status(self._post_server(f"/internal/agents/commands/{action_id}/result", res))
        return True


def _build_local_status_html(runner: VcatAgentRunner) -> str:
    snap = runner.health_snapshot()
    if not snap["paired"]:
        banner_cls = "warn"
        banner_txt = "本机执行端已启动，正在等待获客空间网页下发配对（请返回获客空间网页点击「一键自动配对」）。"
    elif snap["mcp_ready"]:
        banner_cls = "ok"
        banner_txt = "本机执行端与发布端服务均已就绪，可正常使用零上传本机选片与自动发布。"
    else:
        banner_cls = "warn"
        banner_txt = f"本机执行端已在线，但发布端服务异常：{html.escape(str(snap['mcp_error'] or '未连接 127.0.0.1:3199'))}"
    srv_html = (
        f'<a href="{html.escape(runner.server_url)}" target="_blank" rel="noreferrer">{html.escape(runner.server_url)}</a>'
        if runner.server_url
        else "尚未绑定"
    )
    hb_suffix = (
        "（正常）"
        if snap["last_heartbeat_ok"]
        else (f"（异常: {html.escape(str(snap['last_heartbeat_error']))}）" if snap["last_heartbeat_error"] else "")
    )
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>本机发布执行端状态</title>
<style>
body{{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;max-width:680px;margin:32px auto;padding:0 16px;color:#1e293b;background:#f8fafc}}
.card{{background:#fff;border:1px solid #e2e8f0;border-radius:12px;padding:20px;margin-bottom:16px}}
.banner{{padding:12px 14px;border-radius:10px;border:1px solid #cbd5e1;background:#f1f5f9;margin-bottom:16px;line-height:1.6}}
.banner.ok{{border-color:#34d399;background:#ecfdf5;color:#065f46}}
.banner.warn{{border-color:#f59e0b;background:#fffbeb;color:#92400e}}
small{{color:#64748b}}
</style></head><body>
<h2>本机发布执行端状态</h2>
<div class="banner {banner_cls}">{banner_txt}</div>
<div class="card">
  <p><strong>配对状态：</strong>{'已配对' if snap['paired'] else ('凭据已失效' if snap['credentials_invalid'] else '等待配对')}</p>
  <p><strong>节点名称：</strong>{html.escape(runner.node_name or '未命名')} <small>({html.escape(runner.node_id or '-')})</small></p>
  <p><strong>Agent 版本：</strong>v{html.escape(AGENT_VERSION)} <small>({html.escape(snap['install_kind'])})</small></p>
  <p><strong>本机助手端口：</strong>127.0.0.1:{runner.local_port}</p>
  <p><strong>最近心跳：</strong>{html.escape(str(snap['last_heartbeat_at'] or '暂无'))} {hb_suffix}</p>
  <p><strong>获客空间地址：</strong>{srv_html}</p>
</div>
</body></html>"""


def _allowed_origins_for(server_url: str) -> set[str]:
    origins: set[str] = set()
    parsed = urlparse(server_url or "")
    if parsed.scheme and parsed.netloc:
        origins.add(f"{parsed.scheme}://{parsed.netloc}")
        if parsed.hostname in ("127.0.0.1", "localhost"):
            alt_host = "localhost" if parsed.hostname == "127.0.0.1" else "127.0.0.1"
            port_part = f":{parsed.port}" if parsed.port else ""
            origins.add(f"{parsed.scheme}://{alt_host}{port_part}")
            # Allow local Vite dev server during local development
            for dev_port in (5173, 5174, 8796, 8797):
                origins.add(f"http://127.0.0.1:{dev_port}")
                origins.add(f"http://localhost:{dev_port}")
    return origins


def start_local_helper_server(runner: VcatAgentRunner, server_url: str = "", port: int | None = None) -> ThreadingHTTPServer | None:
    initial_origins = _allowed_origins_for(server_url)
    bind_port = int(port if port is not None else runner.local_port)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _current_allowed_origins(self) -> set[str]:
            return initial_origins | _allowed_origins_for(runner.server_url)

        def _matched_origin(self, *, allow_any_valid_http: bool = False) -> str:
            origin = (self.headers.get("Origin") or "").strip()
            if not origin:
                return ""
            if origin in self._current_allowed_origins():
                return origin
            if allow_any_valid_http and _is_valid_http_origin(origin):
                return origin
            return ""

        def _write_cors_headers(self, origin: str) -> None:
            if origin:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Local-Ticket")
                self.send_header("Access-Control-Allow-Private-Network", "true")
                self.send_header("Vary", "Origin")

        def _send_json(self, status: int, data: dict[str, Any], origin: str = "") -> None:
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self._write_cors_headers(origin)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def _can_bootstrap_origin(self, raw_origin: str) -> bool:
            if not raw_origin:
                return True
            if raw_origin in self._current_allowed_origins():
                return True
            if (not runner.is_paired or runner.credentials_invalid) and _is_valid_http_origin(raw_origin):
                return True
            return False

        def do_OPTIONS(self) -> None:
            raw_origin = (self.headers.get("Origin") or "").strip()
            allow_open = self.path in ("/health", "/local/pair", "/local/diagnose", "/local/repair", "/local/uninstall")
            origin = self._matched_origin(allow_any_valid_http=(allow_open and (self.path == "/health" or not runner.is_paired or runner.credentials_invalid)))
            if not origin and raw_origin in self._current_allowed_origins():
                origin = raw_origin
            if not origin:
                self.send_response(403)
                self.end_headers()
                return
            self.send_response(204)
            self._write_cors_headers(origin)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self) -> None:
            if self.path == "/":
                body = _build_local_status_html(runner).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path == "/health":
                origin = self._matched_origin(allow_any_valid_http=True)
                self._send_json(200, runner.health_snapshot(), origin=origin)
                return
            parsed_url = urlparse(self.path)
            if parsed_url.path == "/local/workshop/status":
                origin = self._matched_origin(allow_any_valid_http=True)
                qs = parse_qs(parsed_url.query)
                ticket = (self.headers.get("X-Local-Ticket") or (qs.get("ticket") or [""])[0]).strip()
                ok_ticket, _ = verify_local_ticket(runner.node_secret, runner.node_id, ticket)
                if not ok_ticket and not origin:
                    self._send_json(403, {"detail": "无权访问本机工坊状态"})
                    return
                self._send_json(200, runner._collect_workshop_caps(), origin=origin)
                return
            if parsed_url.path.startswith("/local/workshop/preview/"):
                origin = self._matched_origin(allow_any_valid_http=True)
                qs = parse_qs(parsed_url.query)
                is_probe = (qs.get("probe") or [""])[0] in ("1", "true", "yes")
                ticket = (self.headers.get("X-Local-Ticket") or (qs.get("ticket") or [""])[0]).strip()
                ok_ticket, err = verify_local_ticket(runner.node_secret, runner.node_id, ticket)
                if not ok_ticket:
                    self._send_json(403, {"exists": False, "reason": "ticket_expired", "detail": f"预览票据无效: {err}"}, origin=origin)
                    return
                asset_id = parsed_url.path[len("/local/workshop/preview/"):].strip("/")
                resolved = runner.local_assets.resolve(asset_id) if runner.local_assets else None
                if not resolved:
                    self._send_json(404, {"exists": False, "reason": "file_deleted", "detail": "本机预览文件不存在或已被删除"}, origin=origin)
                    return
                fpath, meta = resolved
                total_size = fpath.stat().st_size
                ctype = str(meta.get("mime_type") or "application/octet-stream")
                if is_probe:
                    self._send_json(
                        200,
                        {"exists": True, "size_bytes": total_size, "mime_type": ctype, "filename": fpath.name},
                        origin=origin,
                    )
                    return
                rng_header = (self.headers.get("Range") or "").strip()
                start, end = 0, max(0, total_size - 1)
                is_partial = False
                if rng_header.lower().startswith("bytes=") and "-" in rng_header[6:]:
                    spec = rng_header[6:].split(",", 1)[0].strip()
                    s_part, e_part = spec.split("-", 1)
                    try:
                        if s_part == "":
                            suf = int(e_part)
                            start = max(0, total_size - suf)
                            end = total_size - 1
                        else:
                            start = int(s_part)
                            end = int(e_part) if e_part else (total_size - 1)
                        if 0 <= start <= end < total_size:
                            is_partial = True
                    except ValueError:
                        start, end = 0, max(0, total_size - 1)
                length = (end - start + 1) if total_size > 0 else 0
                self.send_response(206 if is_partial else 200)
                self.send_header("Content-Type", ctype)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(length))
                self.send_header("Cache-Control", "no-store")
                if is_partial:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{total_size}")
                self._write_cors_headers(origin)
                self.end_headers()
                try:
                    with fpath.open("rb") as fh:
                        fh.seek(start)
                        rem = length
                        while rem > 0:
                            chunk = fh.read(min(256 * 1024, rem))
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                            rem -= len(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    pass
                return
            origin = self._matched_origin()
            self._send_json(404, {"detail": "not found"}, origin=origin)

        def do_POST(self) -> None:
            raw_origin = (self.headers.get("Origin") or "").strip()
            try:
                length = int(self.headers.get("Content-Length") or "0")
                raw_body = self.rfile.read(min(length, 4 * 1024 * 1024)) if length > 0 else b"{}"
                payload = json.loads(raw_body.decode("utf-8") or "{}")
                if not isinstance(payload, dict):
                    payload = {}
            except Exception:
                self._send_json(400, {"detail": "请求 JSON 格式无效"}, origin=self._matched_origin(allow_any_valid_http=True))
                return

            ticket = (self.headers.get("X-Local-Ticket") or "").strip()
            ok_ticket, err_or_uid = verify_local_ticket(runner.node_secret, runner.node_id, ticket)

            if raw_origin:
                ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
                if ctype != "application/json":
                    self._send_json(415, {"detail": "跨源本机请求必须使用 application/json"})
                    return

            if self.path == "/local/pair":
                target_server = str(payload.get("server_url") or raw_origin or runner.server_url or "").strip()
                try:
                    norm_srv = _normalize_server_url(target_server)
                except ValueError as exc:
                    self._send_json(422, {"detail": str(exc)}, origin=raw_origin if _is_valid_http_origin(raw_origin) else "")
                    return
                srv_origins = _allowed_origins_for(norm_srv)
                cors_origin = raw_origin if (raw_origin and raw_origin in (srv_origins | self._current_allowed_origins())) else ""
                if raw_origin and raw_origin not in (srv_origins | self._current_allowed_origins()):
                    self._send_json(403, {"detail": "配对请求的 Origin 与目标服务端地址不一致，已拒绝"})
                    return
                if runner.is_paired and not ok_ticket:
                    same_origin = bool(raw_origin and raw_origin in self._current_allowed_origins())
                    allow_rebind = bool(payload.get("force_rebind")) and (same_origin or runner.credentials_invalid)
                    if not allow_rebind:
                        self._send_json(
                            409,
                            {
                                "detail": "本机执行端当前已绑定其他有效节点，请先在托盘解除绑定或携带本机票据后再重新配对",
                                "code": "NEED_LOCAL_CONFIRM",
                                "current_node_id": runner.node_id,
                                "current_node_name": runner.node_name,
                            },
                            origin=cors_origin,
                        )
                        return
                try:
                    res = runner.pair_from_web(
                        server_url=norm_srv,
                        pair_code=str(payload.get("pair_code") or ""),
                        node_name=str(payload.get("node_name") or ""),
                        mcp_token=str(payload.get("mcp_token") or ""),
                        replace_node_id=str(payload.get("replace_node_id") or ""),
                    )
                    self._send_json(200, res, origin=cors_origin)
                except httpx.HTTPStatusError as exc:
                    detail = f"配对注册失败 (HTTP {exc.response.status_code})"
                    try:
                        body = exc.response.json()
                        if isinstance(body, dict) and body.get("detail"):
                            detail = str(body["detail"])
                    except Exception:
                        pass
                    self._send_json(exc.response.status_code, {"detail": detail}, origin=cors_origin)
                except Exception as exc:
                    self._send_json(422, {"detail": str(exc)}, origin=cors_origin)
                return

            if self.path in ("/local/diagnose", "/local/repair", "/local/uninstall"):
                origin = self._matched_origin(allow_any_valid_http=(not runner.is_paired or runner.credentials_invalid))
                if raw_origin and not self._can_bootstrap_origin(raw_origin):
                    self._send_json(403, {"detail": "Origin 未被本机执行端信任"})
                    return
                allow_unauthed_recovery = (not runner.is_paired) or runner.credentials_invalid
                if not ok_ticket and not (allow_unauthed_recovery and (not raw_origin or self._can_bootstrap_origin(raw_origin))):
                    self._send_json(401, {"detail": err_or_uid}, origin=origin)
                    return

                if self.path == "/local/diagnose":
                    self._send_json(200, runner.diagnose_snapshot(), origin=origin)
                    return

                if self.path == "/local/repair":
                    try:
                        res = runner.repair_local(
                            action=str(payload.get("action") or "reconnect_heartbeat"),
                            mcp_token=str(payload.get("mcp_token") or ""),
                            server_url=str(payload.get("server_url") or raw_origin or runner.server_url or ""),
                            pair_code=str(payload.get("pair_code") or ""),
                            node_name=str(payload.get("node_name") or ""),
                            replace_node_id=str(payload.get("replace_node_id") or ""),
                            local_port=_parse_port_value(payload.get("local_port") or payload.get("port")),
                            launch_id=str(payload.get("launch_id") or ""),
                            launch_token=str(payload.get("launch_token") or ""),
                        )
                        self._send_json(200, res, origin=origin)
                    except PortOccupiedError as exc:
                        self._send_json(
                            409,
                            {
                                "detail": str(exc),
                                "code": "PORT_OCCUPIED",
                                "port": exc.port,
                                "occupier": exc.occupier,
                                "suggested_port": exc.suggested_port,
                            },
                            origin=origin,
                        )
                    except Exception as exc:
                        self._send_json(422, {"detail": str(exc)}, origin=origin)
                    return

                if self.path == "/local/uninstall":
                    try:
                        info = runner._handle_internal_self_uninstall(payload)
                        self._send_json(200, {"ok": True, **info}, origin=origin)
                    except Exception as exc:
                        self._send_json(500, {"detail": str(exc)}, origin=origin)
                    return

            origin = self._matched_origin()
            if raw_origin and not origin:
                self._send_json(403, {"detail": "Origin 未被本机执行端信任"})
                return

            if not ok_ticket:
                self._send_json(401, {"detail": err_or_uid}, origin=origin)
                return

            if self.path == "/local/pick-file":
                kind = str(payload.get("kind") or "video").strip().lower()
                multiple = bool(payload.get("multiple", False))
                try:
                    cancelled, paths = open_native_file_picker(kind=kind, multiple=multiple)
                    items = []
                    errors = []
                    for p in paths:
                        try:
                            items.append(inspect_local_file(p, kind=kind))
                        except Exception as exc:
                            errors.append({"path": p, "error": str(exc)})
                    self._send_json(
                        200,
                        {"cancelled": cancelled, "items": items, "errors": errors, "node_id": runner.node_id},
                        origin=origin,
                    )
                except Exception as exc:
                    self._send_json(500, {"detail": str(exc)}, origin=origin)
                return

            if self.path == "/local/media/extract-audio":
                try:
                    raw_path = str(payload.get("file_path") or "").strip()
                    if not raw_path and bool(payload.get("pick_file", True)):
                        cancelled, paths = open_native_file_picker(kind="video", multiple=False)
                        if cancelled or not paths:
                            self._send_json(200, {"ok": True, "cancelled": True, "node_id": runner.node_id}, origin=origin)
                            return
                        raw_path = str(paths[0])
                    if not raw_path:
                        self._send_json(422, {"detail": "请先选择本机视频或音频文件"}, origin=origin)
                        return
                    src_file = Path(raw_path).expanduser().resolve()
                    if not src_file.is_file():
                        self._send_json(404, {"detail": f"本机文件不存在: {raw_path}"}, origin=origin)
                        return
                    orig_size = int(src_file.stat().st_size)
                    ffmpeg_bin: Path | None = None
                    if runner.plugin_manager is not None:
                        resolved = runner.plugin_manager.resolve_entry("pack-media-core", "ffmpeg")
                        if resolved:
                            _, ffmpeg_bin = resolved
                    if ffmpeg_bin is None:
                        host_ff = shutil.which("ffmpeg")
                        if host_ff:
                            ffmpeg_bin = Path(host_ff)
                    if ffmpeg_bin is None:
                        self._send_json(
                            503,
                            {"detail": "本机尚未就绪 FFmpeg（pack-media-core），请先安装插件包或使用普通上传回退"},
                            origin=origin,
                        )
                        return
                    sample_rate = max(8000, min(48000, int(payload.get("sample_rate") or 16000)))
                    bitrate_kbps = max(16, min(128, int(payload.get("bitrate_kbps") or 32)))
                    out_dir = (runner.state_dir / "workspace" / "extracted-audio").resolve()
                    out_dir.mkdir(parents=True, exist_ok=True)
                    out_stem = re.sub(r"[^a-zA-Z0-9._-]+", "_", src_file.stem)[:48] or "audio"
                    out_name = f"{out_stem}_{secrets.token_hex(4)}.mp3"
                    out_path = out_dir / out_name
                    cmd = [
                        str(ffmpeg_bin),
                        "-y",
                        "-hide_banner",
                        "-loglevel",
                        "error",
                        "-i",
                        str(src_file),
                        "-vn",
                        "-ac",
                        "1",
                        "-ar",
                        str(sample_rate),
                        "-b:a",
                        f"{bitrate_kbps}k",
                        str(out_path),
                    ]
                    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
                    if proc.returncode != 0 or not out_path.is_file() or out_path.stat().st_size == 0:
                        # Fallback to AAC M4A if libmp3lame unavailable
                        out_name = f"{out_stem}_{secrets.token_hex(4)}.m4a"
                        out_path = out_dir / out_name
                        cmd_m4a = [
                            str(ffmpeg_bin),
                            "-y",
                            "-hide_banner",
                            "-loglevel",
                            "error",
                            "-i",
                            str(src_file),
                            "-vn",
                            "-ac",
                            "1",
                            "-ar",
                            str(sample_rate),
                            "-c:a",
                            "aac",
                            "-b:a",
                            f"{bitrate_kbps}k",
                            str(out_path),
                        ]
                        proc2 = subprocess.run(cmd_m4a, capture_output=True, text=True, timeout=300)
                        if proc2.returncode != 0 or not out_path.is_file():
                            err_msg = (proc2.stderr or proc.stderr or "FFmpeg 抽轨失败")[-240:]
                            self._send_json(500, {"detail": f"本机音频抽轨失败: {err_msg}"}, origin=origin)
                            return

                    audio_size = int(out_path.stat().st_size)
                    saved_pct = round(max(0.0, (1.0 - audio_size / max(1, orig_size)) * 100.0), 1)
                    if runner.local_assets is None:
                        self._send_json(501, {"detail": "当前执行端缺少 skill_runtime 本地资产注册模块"}, origin=origin)
                        return
                    rec = runner.local_assets.register(
                        out_path,
                        modality="audio",
                        job_id="local-extract-audio",
                        role="audio",
                        title=f"{src_file.name}（本机抽离音频）",
                    )
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "cancelled": False,
                            "node_id": runner.node_id,
                            "source_filename": src_file.name,
                            "original_size_bytes": orig_size,
                            "audio_asset_id": rec["local_asset_id"],
                            "audio_filename": out_path.name,
                            "audio_size_bytes": audio_size,
                            "saved_percent": saved_pct,
                            "preview_path": f"/local/workshop/preview/{rec['local_asset_id']}",
                        },
                        origin=origin,
                    )
                except Exception as exc:
                    self._send_json(500, {"detail": f"本机抽轨异常: {exc}"}, origin=origin)
                return

            if self.path == "/local/inspect-path":
                kind = str(payload.get("kind") or "any").strip().lower()
                raw_paths = payload.get("paths")
                if raw_paths is None:
                    single = payload.get("path")
                    raw_paths = [single] if single else []
                if not isinstance(raw_paths, list) or not raw_paths:
                    self._send_json(422, {"detail": "请提供待校验的本机路径"}, origin=origin)
                    return
                items = []
                errors = []
                for p in raw_paths[:35]:
                    try:
                        items.append(inspect_local_file(str(p), kind=kind))
                    except Exception as exc:
                        errors.append({"path": str(p), "error": str(exc)})
                status = 200 if items else 422
                self._send_json(
                    status,
                    {
                        "items": items,
                        "errors": errors,
                        "node_id": runner.node_id,
                        "detail": errors[0]["error"] if (not items and errors) else None,
                    },
                    origin=origin,
                )
                return

            if self.path == "/local/reveal":
                raw_path = str(payload.get("path") or "").strip()
                if not raw_path:
                    self._send_json(422, {"detail": "请提供文件路径"}, origin=origin)
                    return
                revealed = reveal_local_file(raw_path)
                if not revealed:
                    self._send_json(404, {"detail": f"文件不存在或无法打开所在目录: {raw_path}"}, origin=origin)
                    return
                self._send_json(200, {"ok": True}, origin=origin)
                return

            if self.path == "/local/pick-directory":
                if workbuddy_bridge is None:
                    self._send_json(501, {"detail": "当前执行端缺少 workbuddy_bridge 模块，请点击「一键升级」更新执行端"}, origin=origin)
                    return
                prompt_text = str(payload.get("prompt") or "请选择或新建微信聊天记录保存目录").strip()
                initial_dir = str(payload.get("initial_dir") or "").strip()
                try:
                    res = workbuddy_bridge.open_native_directory_picker(prompt=prompt_text, initial_dir=initial_dir)
                    self._send_json(200, {**res, "node_id": runner.node_id}, origin=origin)
                except Exception as exc:
                    self._send_json(500, {"detail": str(exc)}, origin=origin)
                return

            if self.path == "/local/open-dir":
                if workbuddy_bridge is None:
                    self._send_json(501, {"detail": "当前执行端缺少 workbuddy_bridge 模块，请点击「一键升级」更新执行端"}, origin=origin)
                    return
                raw_path = str(payload.get("path") or "").strip()
                if not raw_path:
                    self._send_json(422, {"detail": "请提供目录路径"}, origin=origin)
                    return
                ok_open = workbuddy_bridge.open_directory_in_explorer(raw_path)
                self._send_json(200 if ok_open else 500, {"ok": ok_open, "path": raw_path}, origin=origin)
                return

            if self.path == "/local/workbuddy/status":
                if workbuddy_bridge is None:
                    self._send_json(501, {"detail": "当前执行端缺少 workbuddy_bridge 模块，请点击「一键升级」更新执行端"}, origin=origin)
                    return
                try:
                    st = workbuddy_bridge.get_workbuddy_local_status()
                    self._send_json(200, {**st, "node_id": runner.node_id, "agent_version": AGENT_VERSION}, origin=origin)
                except Exception as exc:
                    self._send_json(500, {"detail": str(exc)}, origin=origin)
                return

            if self.path == "/local/workbuddy/install-skills":
                if workbuddy_bridge is None:
                    self._send_json(501, {"detail": "当前执行端缺少 workbuddy_bridge 模块，请点击「一键升级」更新执行端"}, origin=origin)
                    return
                try:
                    res = workbuddy_bridge.install_workbuddy_crm_skill(
                        server_url=str(payload.get("server_url") or runner.server_url or "").strip(),
                        sync_token=str(payload.get("sync_token") or "").strip(),
                        archive_dir=str(payload.get("archive_dir") or "").strip(),
                        export_defaults=payload.get("export_defaults") if isinstance(payload.get("export_defaults"), dict) else None,
                        files=payload.get("files") if isinstance(payload.get("files"), dict) else None,
                        decrypt_files=payload.get("decrypt_files") if isinstance(payload.get("decrypt_files"), dict) else None,
                        init_wx4_venv=bool(payload.get("init_wx4_venv", False)),
                    )
                    self._send_json(200, {**res, "node_id": runner.node_id}, origin=origin)
                except Exception as exc:
                    self._send_json(500, {"detail": str(exc)}, origin=origin)
                return

            if self.path == "/local/workbuddy/reload-rules":
                if workbuddy_bridge is None:
                    self._send_json(501, {"detail": "当前执行端缺少 workbuddy_bridge 模块，请点击「一键升级」更新执行端"}, origin=origin)
                    return
                try:
                    res = workbuddy_bridge.reload_workbuddy_skill_rules(
                        server_url=str(payload.get("server_url") or runner.server_url or "").strip(),
                        sync_token=str(payload.get("sync_token") or "").strip(),
                        archive_dir=str(payload.get("archive_dir") or "").strip(),
                        export_defaults=payload.get("export_defaults") if isinstance(payload.get("export_defaults"), dict) else None,
                    )
                    self._send_json(200, {**res, "node_id": runner.node_id}, origin=origin)
                except Exception as exc:
                    self._send_json(500, {"detail": str(exc)}, origin=origin)
                return

            if self.path == "/local/workbuddy/read-export-dir":
                if workbuddy_bridge is None:
                    self._send_json(501, {"detail": "当前执行端缺少 workbuddy_bridge 模块，请点击「一键升级」更新执行端"}, origin=origin)
                    return
                try:
                    res = workbuddy_bridge.read_local_wechat_export_folder(
                        str(payload.get("dir_path") or "").strip(),
                        include_groups=bool(payload.get("include_groups", True)),
                        max_files=int(payload.get("max_files") or 150),
                    )
                    self._send_json(200, {**res, "node_id": runner.node_id}, origin=origin)
                except Exception as exc:
                    self._send_json(422, {"detail": str(exc)}, origin=origin)
                return

            if self.path == "/local/workbuddy/run-export":
                if workbuddy_bridge is None:
                    self._send_json(501, {"detail": "当前执行端缺少 workbuddy_bridge 模块，请点击「一键升级」更新执行端"}, origin=origin)
                    return
                try:
                    res = workbuddy_bridge.run_workbuddy_export_command(
                        target_mode=str(payload.get("target_mode") or "all").strip(),
                        tags=payload.get("tags") if isinstance(payload.get("tags"), list) else [],
                        contact_name=str(payload.get("contact_name") or "").strip(),
                        since_date=str(payload.get("since_date") or "").strip(),
                        include_groups=bool(payload.get("include_groups", False)),
                        save_dir=str(payload.get("save_dir") or "").strip(),
                        server_url=str(payload.get("server_url") or runner.server_url or "").strip(),
                        sync_token=str(payload.get("sync_token") or "").strip(),
                        force=bool(payload.get("force", True)),
                    )
                    self._send_json(200, {**res, "node_id": runner.node_id}, origin=origin)
                except Exception as exc:
                    self._send_json(500, {"detail": str(exc)}, origin=origin)
                return

            if self.path == "/local/workbuddy/register-mcp":
                if workbuddy_bridge is None:
                    self._send_json(501, {"detail": "当前执行端缺少 workbuddy_bridge 模块，请点击「一键升级」更新执行端"}, origin=origin)
                    return
                try:
                    res = workbuddy_bridge.register_workbuddy_mcp_server(
                        server_url=str(payload.get("server_url") or runner.server_url or "").strip(),
                        sync_token=str(payload.get("sync_token") or "").strip(),
                        archive_dir=str(payload.get("archive_dir") or "").strip(),
                    )
                    self._send_json(200, {**res, "node_id": runner.node_id}, origin=origin)
                except Exception as exc:
                    self._send_json(500, {"detail": str(exc)}, origin=origin)
                return

            if self.path == "/local/workbuddy/launch":
                if workbuddy_bridge is None:
                    self._send_json(501, {"detail": "当前执行端缺少 workbuddy_bridge 模块，请点击「一键升级」更新执行端"}, origin=origin)
                    return
                try:
                    res = workbuddy_bridge.launch_workbuddy_with_prompt(str(payload.get("prompt") or ""))
                    self._send_json(200, {**res, "node_id": runner.node_id}, origin=origin)
                except Exception as exc:
                    self._send_json(500, {"detail": str(exc)}, origin=origin)
                return

            if self.path == "/local/workbuddy/scheduler-status":
                if workbuddy_bridge is None:
                    self._send_json(501, {"detail": "当前执行端缺少 workbuddy_bridge 模块，请点击「一键升级」更新执行端"}, origin=origin)
                    return
                try:
                    st = workbuddy_bridge.get_local_scheduler_status()
                    self._send_json(200, {**st, "node_id": runner.node_id, "agent_version": AGENT_VERSION}, origin=origin)
                except Exception as exc:
                    self._send_json(500, {"detail": str(exc)}, origin=origin)
                return

            self._send_json(404, {"detail": "unknown endpoint"}, origin=origin)

    if not os.environ.get("PYTEST_CURRENT_TEST") and os.environ.get("ACQ_SKIP_AUTO_PIP") != "1":
        threading.Thread(target=_ensure_pillow_available, daemon=True, name="agent-pillow-ensure").start()

    if workbuddy_bridge is not None:
        workbuddy_bridge.ensure_bundled_skill_on_startup(runner.server_url or "")
        if not os.environ.get("PYTEST_CURRENT_TEST") and os.environ.get("ACQ_SKIP_USER_ENV") != "1":
            try:
                workbuddy_bridge.start_crm_scheduler(runner.state_dir)
            except Exception:
                pass

    try:
        srv = ThreadingHTTPServer(("127.0.0.1", bind_port), Handler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        return srv
    except OSError:
        return None


def _load_env_file(path: Path, *, override: bool = False, override_keys: set[str] | None = None) -> None:
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key, val = key.strip(), val.strip()
        if key:
            if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
                val = val[1:-1]
            if override or (override_keys is not None and key in override_keys):
                os.environ[key] = val
            else:
                os.environ.setdefault(key, val)


def persist_agent_env(state_dir: Path, server_url: str, *, local_port: int = 18899, sync_user_env: bool = True) -> dict[str, str]:
    """Persist self binary/home paths & server URL into state env file and user OS env."""
    state_dir = Path(state_dir).expanduser().resolve()
    state_dir.mkdir(parents=True, exist_ok=True)
    agent_home = str(Path(__file__).resolve().parent)
    is_win = platform.system().lower().startswith("win")
    default_bin = state_dir / ("start-agent.cmd" if is_win else "start-agent.sh")
    agent_bin = str(default_bin.resolve() if default_bin.exists() else Path(__file__).resolve())
    python_bin = os.path.abspath(sys.executable)
    clean_server = server_url.strip().rstrip("/")

    updates = {
        "VCAT_STATE_DIR": str(state_dir),
        "VCAT_LOCAL_PORT": str(int(local_port)),
        "ACQ_VCAT_AGENT_HOME": agent_home,
        "ACQ_VCAT_AGENT_BIN": agent_bin,
        "ACQ_VCAT_AGENT_PYTHON": python_bin,
    }
    if clean_server:
        updates["VCAT_SERVER_URL"] = clean_server

    env_path = state_dir / "vcat_agent.env"
    existing_lines: list[str] = []
    seen: set[str] = set()
    if env_path.is_file():
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            stripped = raw_line.strip()
            if stripped and not stripped.startswith("#") and "=" in stripped:
                k = stripped.split("=", 1)[0].strip()
                if k in updates:
                    existing_lines.append(f"{k}={updates[k]}")
                    seen.add(k)
                    continue
            existing_lines.append(raw_line)
    for k, v in updates.items():
        if k not in seen:
            existing_lines.append(f"{k}={v}")
    env_path.write_text("\n".join(existing_lines).rstrip() + "\n", encoding="utf-8")
    try:
        os.chmod(env_path, 0o600)
    except OSError:
        pass

    for k, v in updates.items():
        os.environ[k] = v

    # Note: deliberately do NOT write VCAT_SERVER_URL / ACQ_VCAT_AGENT_* into ~/.zshrc,
    # ~/.bashrc, macOS launchctl setenv, or Windows setx. Global shell/OS env writes cause
    # cross-environment interference when prod and test coexist on the same computer.
    _ = sync_user_env
    return updates


def acquire_instance_lock(state_dir: Path):
    """Ensure only one active vcat_agent daemon runs per state directory."""
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    lock_path = state_dir / "agent.lock"
    fh = open(lock_path, "a+", encoding="utf-8")
    try:
        if os.name == "nt":
            import msvcrt  # type: ignore

            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        fh.close()
        raise RuntimeError(f"检测到同一目录下已有运行中的 vcat_agent 实例 ({lock_path})") from exc
    fh.seek(0)
    fh.truncate()
    fh.write(str(os.getpid()))
    fh.flush()
    return fh


def cleanup_media_cache(cache_dir: Path, ttl_days: float = 7.0) -> int:
    """Delete staged media files older than ttl_days to avoid disk exhaustion."""
    cache_dir = Path(cache_dir)
    if ttl_days <= 0 or not cache_dir.is_dir():
        return 0
    cutoff = time.time() - ttl_days * 86400.0
    removed = 0
    for item in cache_dir.iterdir():
        if not item.is_file():
            continue
        try:
            if item.stat().st_mtime < cutoff:
                item.unlink()
                removed += 1
        except OSError:
            pass
    return removed


def _configure_logger(state_dir: Path) -> logging.Logger:
    logs_dir = Path(state_dir) / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("vcat_agent")
    logger.setLevel(logging.INFO)
    if not logger.handlers:
        handler = RotatingFileHandler(logs_dir / "vcat_agent.log", maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
        logger.addHandler(handler)
    return logger


def _start_watchdog(last_tick_ref: list[float], timeout_sec: float, logger: logging.Logger) -> None:
    def _watch() -> None:
        while True:
            time.sleep(15.0)
            if time.monotonic() - last_tick_ref[0] > timeout_sec:
                logger.error("主循环超过 %.0fs 未响应，触发自愈退出交由系统守护重启", timeout_sec)
                os._exit(1)

    t = threading.Thread(target=_watch, daemon=True, name="agent-watchdog")
    t.start()


def handle_protocol_url_on_runner(runner: VcatAgentRunner, raw_url: str) -> dict[str, Any]:
    parsed = parse_protocol_url(raw_url)
    action = parsed["action"]
    params = parsed["params"]
    if action == "pair":
        return runner.pair_from_web(
            server_url=params.get("server") or params.get("server_url") or runner.server_url,
            pair_code=params.get("code") or params.get("pair_code") or "",
            node_name=params.get("name") or params.get("node_name") or "",
            mcp_token=params.get("mcp_token") or "",
            replace_node_id=params.get("replace_node_id") or params.get("node_id") or "",
        )
    if action == "repair":
        sub = (params.get("action") or ("rebind_pair" if params.get("code") else "reconnect_heartbeat")).strip()
        return runner.repair_local(
            action=sub,
            server_url=params.get("server") or params.get("server_url") or runner.server_url,
            pair_code=params.get("code") or params.get("pair_code") or "",
            node_name=params.get("name") or params.get("node_name") or "",
            mcp_token=params.get("mcp_token") or "",
            replace_node_id=params.get("replace_node_id") or params.get("node_id") or "",
            local_port=_parse_port_value(params.get("port") or params.get("local_port")),
            launch_id=params.get("launch_id") or "",
            launch_token=params.get("launch_token") or "",
        )
    if action in ("start", "change-port", "change_port"):
        req_port = _parse_port_value(params.get("port") or params.get("local_port"))
        change_flag = str(params.get("change_port") or "").strip().lower() in ("1", "true", "yes") or action in ("change-port", "change_port")
        sub = "change_port" if (change_flag and req_port is not None) else "start"
        return runner.repair_local(
            action=sub,
            server_url=params.get("server") or params.get("server_url") or runner.server_url,
            local_port=req_port,
            launch_id=params.get("launch_id") or "",
            launch_token=params.get("launch_token") or "",
        )
    if action == "uninstall":
        return runner._handle_internal_self_uninstall({})
    runner.wake_heartbeat()
    return {"ok": True, "action": action, "health": runner.health_snapshot()}


def forward_protocol_url_to_running_instance(
    raw_url: str,
    local_port: int = 18899,
    *,
    state_dir: Path | None = None,
) -> bool:
    """When another instance of THIS same state_dir already owns the lock, forward acq-vcat-agent:// action over loopback."""
    try:
        parsed = parse_protocol_url(raw_url)
    except ValueError:
        return False
    action = parsed["action"]
    params = parsed["params"]
    if state_dir is not None and not is_same_agent_running_on_port(
        state_dir,
        local_port,
        expected_server_url=params.get("server") or params.get("server_url") or "",
    ):
        return False
    base = f"http://127.0.0.1:{int(local_port)}"
    headers: dict[str, str] = {}
    if state_dir is not None:
        ticket = sign_local_self_ticket(state_dir)
        if ticket:
            headers["X-Local-Ticket"] = ticket
    try:
        with httpx.Client(timeout=8.0, trust_env=False) as c:
            if action == "pair":
                r = c.post(
                    f"{base}/local/pair",
                    headers=headers,
                    json={
                        "server_url": params.get("server") or params.get("server_url") or "",
                        "pair_code": params.get("code") or params.get("pair_code") or "",
                        "node_name": params.get("name") or params.get("node_name") or "",
                        "mcp_token": params.get("mcp_token") or "",
                        "replace_node_id": params.get("replace_node_id") or params.get("node_id") or "",
                        "force_rebind": True,
                    },
                )
                return r.status_code < 400
            if action == "repair":
                sub = params.get("action") or ("rebind_pair" if params.get("code") else "reconnect_heartbeat")
                r = c.post(
                    f"{base}/local/repair",
                    headers=headers,
                    json={
                        "action": sub,
                        "server_url": params.get("server") or params.get("server_url") or "",
                        "pair_code": params.get("code") or params.get("pair_code") or "",
                        "node_name": params.get("name") or params.get("node_name") or "",
                        "mcp_token": params.get("mcp_token") or "",
                        "replace_node_id": params.get("replace_node_id") or params.get("node_id") or "",
                        "local_port": _parse_port_value(params.get("port") or params.get("local_port")),
                        "launch_id": params.get("launch_id") or "",
                        "launch_token": params.get("launch_token") or "",
                    },
                )
                return r.status_code < 400
            if action in ("start", "change-port", "change_port"):
                req_port = _parse_port_value(params.get("port") or params.get("local_port"))
                change_flag = str(params.get("change_port") or "").strip().lower() in ("1", "true", "yes") or action in ("change-port", "change_port")
                r = c.post(
                    f"{base}/local/repair",
                    headers=headers,
                    json={
                        "action": "change_port" if (change_flag and req_port is not None) else "start",
                        "server_url": params.get("server") or params.get("server_url") or "",
                        "local_port": req_port,
                        "launch_id": params.get("launch_id") or "",
                        "launch_token": params.get("launch_token") or "",
                    },
                )
                return r.status_code < 500
            if action == "uninstall":
                r = c.post(f"{base}/local/uninstall", headers=headers, json={})
                return r.status_code < 400
            r = c.get(f"{base}/health")
            return r.status_code == 200
    except Exception:
        return False


def start_background_heartbeat_thread(
    runner: VcatAgentRunner,
    stop_event: threading.Event,
    logger: logging.Logger,
    *,
    interval_sec: float = 15.0,
) -> threading.Thread:
    """Run heartbeats on an independent background thread so long tasks never trigger false offline."""

    def _hb_loop() -> None:
        while not stop_event.is_set():
            runner._hb_wake.clear()
            if runner.is_paired:
                try:
                    fast_mode = bool(
                        runner._active_skill_jobs > 0
                        or (runner._last_heartbeat_mono > 0 and (time.monotonic() - runner._last_heartbeat_mono) >= 25.0)
                    )
                    runner.heartbeat_once(fast_keepalive=fast_mode)
                    if not fast_mode:
                        runner.maybe_trigger_idle_hot_upgrade()
                except Exception as exc:
                    logger.warning("心跳上报异常: %s", exc)
            else:
                try:
                    runner.probe_local_mcp()
                except Exception:
                    pass
            runner._hb_wake.wait(timeout=interval_sec)

    t = threading.Thread(target=_hb_loop, daemon=True, name="agent-heartbeat-loop")
    t.start()
    return t


def run_agent_forever(
    runner: VcatAgentRunner,
    *,
    state_dir: Path,
    poll_wait: float = 25.0,
    stop_event: threading.Event | None = None,
    handle_url: str = "",
    port_conflict_grace_sec: float = 0.0,
) -> int:
    """Shared runtime loop usable from CLI main() and desktop_app.py GUI wrapper."""
    parsed_handle: dict[str, Any] | None = None
    if handle_url:
        try:
            parsed_handle = parse_protocol_url(handle_url)
        except ValueError:
            parsed_handle = None

    handle_params = (parsed_handle or {}).get("params") or {}
    launch_id = str(handle_params.get("launch_id") or "").strip()
    launch_token = str(handle_params.get("launch_token") or "").strip()
    target_server = str(handle_params.get("server") or handle_params.get("server_url") or runner.server_url or "").strip().rstrip("/")
    requested_port = _parse_port_value(handle_params.get("port") or handle_params.get("local_port"))
    change_port_flag = (
        str(handle_params.get("change_port") or "").strip().lower() in ("1", "true", "yes")
        or (parsed_handle or {}).get("action") in ("change-port", "change_port")
    )

    if handle_url and is_same_agent_running_on_port(
        state_dir,
        runner.local_port,
        expected_server_url=target_server,
    ):
        if forward_protocol_url_to_running_instance(handle_url, local_port=runner.local_port, state_dir=state_dir):
            return 0

    try:
        lock_fh = acquire_instance_lock(state_dir)
    except RuntimeError as exc:
        if handle_url:
            forwarded = forward_protocol_url_to_running_instance(
                handle_url,
                local_port=runner.local_port,
                state_dir=state_dir,
            )
            if not forwarded and launch_id and launch_token and target_server:
                report_launch_status(
                    target_server,
                    launch_id=launch_id,
                    launch_token=launch_token,
                    status="failed",
                    error_code="ALREADY_LOCKED",
                    message=f"检测到同目录已有运行中的执行端实例，但未能连通本机端口 {runner.local_port}",
                    requested_port=requested_port or runner.local_port,
                    http_client=runner._server_client,
                )
            return 0
        print(str(exc), file=sys.stderr)
        return 1

    logger = _configure_logger(state_dir)
    ttl_days = float(os.environ.get("VCAT_MEDIA_CACHE_TTL_DAYS", "7"))
    cleanup_media_cache(runner.cache_dir, ttl_days=ttl_days)

    original_port = runner.local_port
    bind_port = requested_port if requested_port is not None else original_port
    helper_srv = start_local_helper_server(runner, target_server or runner.server_url, port=bind_port)
    if helper_srv is None and port_conflict_grace_sec > 0:
        # On macOS, a cold launch via acq-vcat-agent:// delivers the URL via AppleEvent
        # right after startup. Wait briefly so the URL handler can either report the port
        # conflict with launch_id or rebind to the user-chosen port.
        deadline = time.monotonic() + float(port_conflict_grace_sec)
        wait_ev = stop_event or threading.Event()
        while time.monotonic() < deadline and not wait_ev.is_set():
            if runner._helper_server is not None:
                helper_srv = runner._helper_server
                bind_port = runner.local_port
                break
            wait_ev.wait(timeout=0.1)
    if helper_srv is None:
        occupier = inspect_port_occupier(
            bind_port,
            expected_state_dir=state_dir,
            expected_server_url=target_server or runner.server_url,
        )
        suggested_port = find_available_local_port(
            18900 if bind_port == 18899 else bind_port + 1,
            exclude=bind_port,
        )
        conflict_msg = _format_port_occupied_message(bind_port, occupier, suggested_port)
        logger.error("本机服务端口冲突，无法启动助手端口 %d: %s", bind_port, conflict_msg)
        if launch_id and launch_token and target_server:
            report_launch_status(
                target_server,
                launch_id=launch_id,
                launch_token=launch_token,
                status="port_occupied",
                error_code="PORT_OCCUPIED",
                message=conflict_msg,
                requested_port=bind_port,
                suggested_port=suggested_port,
                node_id=runner.node_id or None,
                node_name=runner.node_name or None,
                occupier=occupier,
                http_client=runner._server_client,
            )
        try:
            lock_fh.close()
        except Exception:
            pass
        print(conflict_msg, file=sys.stderr)
        return 2

    runner._helper_server = helper_srv
    runner.local_port = bind_port
    if bind_port != original_port or change_port_flag:
        persist_agent_env(
            state_dir,
            target_server or runner.server_url,
            local_port=bind_port,
            sync_user_env=True,
        )

    if handle_url:
        try:
            handle_protocol_url_on_runner(runner, handle_url)
        except Exception as exc:
            logger.warning("处理协议唤起参数异常: %s", exc)
            if launch_id and launch_token and target_server:
                report_launch_status(
                    target_server,
                    launch_id=launch_id,
                    launch_token=launch_token,
                    status="failed",
                    error_code="HANDLE_URL_ERROR",
                    message=f"执行端已在端口 {bind_port} 启动，但处理唤起指令失败：{exc}",
                    requested_port=bind_port,
                    active_port=bind_port,
                    http_client=runner._server_client,
                )

    logger.info(
        "vcat_agent 已启动 | version=%s | paired=%s | node_name=%s | node_id=%s | local_port=%d | server=%s",
        AGENT_VERSION,
        runner.is_paired,
        runner.node_name or "未命名",
        runner.node_id or "-",
        runner.local_port,
        runner.server_url or "待配对",
    )

    stop_ev = stop_event or threading.Event()
    hb_thread = start_background_heartbeat_thread(runner, stop_ev, logger, interval_sec=15.0)
    last_cache_gc = time.monotonic()
    last_tick = [time.monotonic()]
    runner._on_tick = lambda: last_tick.__setitem__(0, time.monotonic())
    _start_watchdog(last_tick, max(360.0, float(poll_wait) * 3.0), logger)

    def _lane_worker(worker_name: str, lanes_param: str) -> None:
        fail_streak = 0
        while not stop_ev.is_set():
            last_tick[0] = time.monotonic()
            if not runner.is_paired:
                stop_ev.wait(timeout=1.0)
                continue
            try:
                worked = runner.poll_once(lanes=lanes_param)
                fail_streak = 0
            except Exception as exc:
                logger.warning("[%s] 指令轮询异常: %s", worker_name, exc)
                worked = False
                fail_streak += 1
            if fail_streak > 0:
                stop_ev.wait(timeout=min(10.0, float(2 ** min(fail_streak - 1, 3))))
            elif runner.poll_wait > 0:
                stop_ev.wait(timeout=0.02 if worked else 0.05)
            else:
                stop_ev.wait(timeout=0.2 if worked else 1.5)

    worker_threads: list[threading.Thread] = []
    for idx in range(runner.fast_workers):
        t = threading.Thread(
            target=_lane_worker,
            args=(f"fast-{idx + 1}", "instant_read"),
            daemon=True,
            name=f"vcat-fast-{idx + 1}",
        )
        t.start()
        worker_threads.append(t)
    for w_name, l_param in (
        ("throttled", "throttled"),
        ("heavy-publish", "heavy_publish"),
        ("skill-fast", "skill_fast"),
        ("skill-slow", "skill_slow,skill_exec"),
    ):
        t = threading.Thread(
            target=_lane_worker,
            args=(w_name, l_param),
            daemon=True,
            name=f"vcat-{w_name}",
        )
        t.start()
        worker_threads.append(t)

    try:
        while not stop_ev.is_set():
            last_tick[0] = time.monotonic()
            if time.monotonic() - last_cache_gc >= 21600:
                cleanup_media_cache(runner.cache_dir, ttl_days=ttl_days)
                last_cache_gc = time.monotonic()
            stop_ev.wait(timeout=2.0)
    except KeyboardInterrupt:
        pass
    finally:
        stop_ev.set()
        runner.wake_heartbeat()
        hb_thread.join(timeout=2.0)
        for t in worker_threads:
            t.join(timeout=1.0)
        runner.close()
        active_srv = runner._helper_server or helper_srv
        if active_srv:
            try:
                active_srv.shutdown()
                active_srv.server_close()
            except Exception:
                pass
            runner._helper_server = None
        try:
            lock_fh.close()
        except Exception:
            pass
    return 0


class _MountedProfileSlot:
    """Single isolated Profile running inside a shared-version Worker process."""

    def __init__(
        self,
        *,
        profile_id: str,
        runner: VcatAgentRunner,
        helper_srv: ThreadingHTTPServer,
        internal_port: int,
        stop_event: threading.Event,
        threads: list[threading.Thread],
    ) -> None:
        self.profile_id = profile_id
        self.runner = runner
        self.helper_srv = helper_srv
        self.internal_port = internal_port
        self.stop_event = stop_event
        self.threads = threads

    def stop(self) -> None:
        self.stop_event.set()
        self.runner.wake_heartbeat()
        for t in self.threads:
            t.join(timeout=1.5)
        try:
            self.runner.close()
        except Exception:
            pass
        try:
            self.helper_srv.shutdown()
            self.helper_srv.server_close()
        except Exception:
            pass


class MultiProfileWorkerHost:
    """Host multiple same-version Profiles inside one isolated OS Worker process."""

    def __init__(
        self,
        *,
        runtime_key: str,
        control_port: int,
        control_token: str,
        shell_callback_url: str = "",
        shell_callback_token: str = "",
        shared_root: Path | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        self.runtime_key = runtime_key
        self.control_port = int(control_port)
        self.control_token = control_token
        self.shell_callback_url = (shell_callback_url or "").strip().rstrip("/")
        self.shell_callback_token = (shell_callback_token or "").strip()
        self.shared_root = Path(shared_root).expanduser() if shared_root else None
        self.logger = logger or logging.getLogger(f"vcat_worker.{runtime_key}")
        self._lock = threading.RLock()
        self._slots: dict[str, _MountedProfileSlot] = {}
        self._stop_event = threading.Event()
        self._control_srv: ThreadingHTTPServer | None = None

    def _notify_shell_profile_upgrade(
        self,
        profile_id: str,
        *,
        target_version: str,
        sha256: str,
        code_bytes: bytes,
        should_restart: bool = True,
    ) -> dict[str, Any]:
        if not self.shared_root:
            raise RuntimeError("Worker 缺少 shared_root，无法落盘版本化 Runtime")
        runtime_key = f"{target_version}-{sha256[:12]}"
        rt_dir = self.shared_root / "runtimes" / runtime_key
        rt_dir.mkdir(parents=True, exist_ok=True)
        rt_script = rt_dir / "vcat_agent.py"
        if not rt_script.is_file() or hashlib.sha256(rt_script.read_bytes()).hexdigest() != sha256:
            tmp = rt_dir / f".vcat_agent_{secrets.token_hex(4)}.tmp"
            tmp.write_bytes(code_bytes)
            try:
                os.chmod(tmp, 0o755)
            except OSError:
                pass
            os.replace(tmp, rt_script)
        meta_path = rt_dir / "meta.json"
        meta_path.write_text(
            json.dumps(
                {
                    "version": target_version,
                    "sha256": sha256,
                    "runtime_key": runtime_key,
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        if should_restart and self.shell_callback_url:
            def _trigger_migration() -> None:
                time.sleep(0.4)
                try:
                    headers = {"Content-Type": "application/json"}
                    if self.shell_callback_token:
                        headers["X-Shell-Token"] = self.shell_callback_token
                    with httpx.Client(timeout=15.0, trust_env=False) as c:
                        c.post(
                            f"{self.shell_callback_url}/_internal/profile-upgrade",
                            headers=headers,
                            json={
                                "profile_id": profile_id,
                                "version": target_version,
                                "sha256": sha256,
                                "runtime_key": runtime_key,
                                "runtime_path": str(rt_script),
                            },
                        )
                except Exception as exc:
                    self.logger.warning("通知外壳迁移 Profile[%s] 失败: %s", profile_id, exc)

            threading.Thread(target=_trigger_migration, daemon=True, name=f"migrate-{profile_id[:16]}").start()
        return {"runtime_key": runtime_key, "target_file": str(rt_script)}

    def mount_profile(self, cfg: dict[str, Any]) -> dict[str, Any]:
        profile_id = str(cfg.get("profile_id") or "").strip()
        if not profile_id:
            raise ValueError("缺少 profile_id")
        profile_dir = Path(str(cfg["profile_dir"])).expanduser()
        server_url = str(cfg.get("server_url") or "").strip().rstrip("/")
        mcp_url = str(cfg.get("mcp_url") or "http://127.0.0.1:3199/mcp").strip()
        mcp_token = str(cfg.get("mcp_token") or "").strip()
        node_name = str(cfg.get("node_name") or "").strip()
        owner_user_id = str(cfg.get("owner_user_id") or "").strip()
        machine_id = str(cfg.get("machine_id") or "").strip() or None
        gateway_port = int(cfg.get("gateway_port") or 18899)
        poll_wait = float(cfg.get("poll_wait") if cfg.get("poll_wait") is not None else 25.0)
        fast_workers = int(cfg.get("fast_workers") or 2)
        wlock_raw = str(cfg.get("write_lock_path") or "").strip()
        write_lock_path = Path(wlock_raw).expanduser() if wlock_raw else (
            (self.shared_root / "shared" / "vcat_write.lock") if self.shared_root else None
        )

        with self._lock:
            existing = self._slots.get(profile_id)
            if existing is not None:
                # Re-mount / refresh live config
                existing.runner.mcp_url = mcp_url
                if mcp_token:
                    existing.runner.mcp_token = mcp_token
                if server_url:
                    existing.runner.server_url = server_url
                if owner_user_id:
                    existing.runner.owner_user_id = owner_user_id
                existing.runner.local_port = gateway_port
                # Reload credentials from disk if newly written by shell pairing
                if existing.runner.creds_path.is_file():
                    try:
                        saved = json.loads(existing.runner.creds_path.read_text(encoding="utf-8"))
                        if saved.get("node_secret"):
                            existing.runner.node_id = str(saved.get("node_id") or "")
                            existing.runner.node_secret = str(saved.get("node_secret") or "")
                            existing.runner.node_name = str(saved.get("node_name") or node_name or existing.runner.node_name)
                            if saved.get("owner_user_id"):
                                existing.runner.owner_user_id = str(saved.get("owner_user_id") or "")
                            existing.runner.credentials_invalid = False
                    except Exception:
                        pass
                existing.runner.wake_heartbeat()
                return {
                    "ok": True,
                    "profile_id": profile_id,
                    "internal_port": existing.internal_port,
                    "version": AGENT_VERSION,
                    "health": existing.runner.health_snapshot(),
                }

            def _upgrade_cb(**kwargs: Any) -> dict[str, Any]:
                return self._notify_shell_profile_upgrade(profile_id, **kwargs)

            runner = VcatAgentRunner(
                server_url=server_url,
                mcp_url=mcp_url,
                mcp_token=mcp_token,
                state_dir=profile_dir,
                mode="client_local",
                node_name=node_name,
                owner_user_id=owner_user_id,
                machine_id=machine_id,
                local_port=gateway_port,
                poll_wait=poll_wait,
                fast_workers=max(1, min(fast_workers, 4)),
                write_lock_path=write_lock_path,
                shell_upgrade_callback=_upgrade_cb,
            )
            helper_srv = start_local_helper_server(runner, server_url, port=0)
            if helper_srv is None:
                raise RuntimeError(f"无法为 Profile[{profile_id}] 启动内部助手端口")
            internal_port = int(helper_srv.server_address[1])
            runner._helper_server = helper_srv

            slot_stop = threading.Event()
            threads: list[threading.Thread] = []
            hb_thread = start_background_heartbeat_thread(runner, slot_stop, self.logger, interval_sec=15.0)
            threads.append(hb_thread)

            def _lane_worker(w_name: str, l_param: str) -> None:
                fail_streak = 0
                while not slot_stop.is_set() and not self._stop_event.is_set():
                    if not runner.is_paired:
                        slot_stop.wait(timeout=1.0)
                        continue
                    try:
                        worked = runner.poll_once(lanes=l_param)
                        fail_streak = 0
                    except Exception as exc:
                        self.logger.warning("[%s:%s] 指令轮询异常: %s", profile_id, w_name, exc)
                        worked = False
                        fail_streak += 1
                    if fail_streak > 0:
                        slot_stop.wait(timeout=min(10.0, float(2 ** min(fail_streak - 1, 3))))
                    elif runner.poll_wait > 0:
                        slot_stop.wait(timeout=0.02 if worked else 0.05)
                    else:
                        slot_stop.wait(timeout=0.2 if worked else 1.5)

            for idx in range(runner.fast_workers):
                t = threading.Thread(
                    target=_lane_worker,
                    args=(f"fast-{idx + 1}", "instant_read"),
                    daemon=True,
                    name=f"wp-{profile_id[:12]}-fast-{idx + 1}",
                )
                t.start()
                threads.append(t)
            for w_name, l_param in (
        ("throttled", "throttled"),
        ("heavy-publish", "heavy_publish"),
        ("skill-fast", "skill_fast"),
        ("skill-slow", "skill_slow,skill_exec"),
    ):
                t = threading.Thread(
                    target=_lane_worker,
                    args=(w_name, l_param),
                    daemon=True,
                    name=f"wp-{profile_id[:12]}-{w_name}",
                )
                t.start()
                threads.append(t)

            slot = _MountedProfileSlot(
                profile_id=profile_id,
                runner=runner,
                helper_srv=helper_srv,
                internal_port=internal_port,
                stop_event=slot_stop,
                threads=threads,
            )
            self._slots[profile_id] = slot
            runner.wake_heartbeat()
            return {
                "ok": True,
                "profile_id": profile_id,
                "internal_port": internal_port,
                "version": AGENT_VERSION,
                "health": runner.health_snapshot(),
            }

    def unmount_profile(self, profile_id: str) -> dict[str, Any]:
        with self._lock:
            slot = self._slots.pop(profile_id, None)
        if slot is not None:
            slot.stop()
        with self._lock:
            remaining = len(self._slots)
        return {"ok": True, "profile_id": profile_id, "remaining_profiles": remaining}

    def update_shared_mcp(self, *, mcp_token: str = "", mcp_url: str = "") -> dict[str, Any]:
        updated = 0
        with self._lock:
            slots = list(self._slots.values())
        for slot in slots:
            if mcp_token:
                slot.runner.mcp_token = mcp_token
            if mcp_url:
                slot.runner.mcp_url = mcp_url
            slot.runner._mcp_session_id = None
            slot.runner.wake_heartbeat()
            updated += 1
        return {"ok": True, "updated_profiles": updated}

    def status_snapshot(self) -> dict[str, Any]:
        with self._lock:
            items = {
                pid: {
                    "internal_port": slot.internal_port,
                    "health": slot.runner.health_snapshot(),
                }
                for pid, slot in self._slots.items()
            }
        return {
            "ok": True,
            "runtime_key": self.runtime_key,
            "version": AGENT_VERSION,
            "pid": os.getpid(),
            "profile_count": len(items),
            "profiles": items,
        }

    def shutdown(self) -> None:
        self._stop_event.set()
        with self._lock:
            slots = list(self._slots.values())
            self._slots.clear()
        for slot in slots:
            slot.stop()
        srv = self._control_srv
        if srv is not None:
            try:
                srv.shutdown()
                srv.server_close()
            except Exception:
                pass
            self._control_srv = None

    def serve_forever(self) -> int:
        host = self

        class ControlHandler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def _send(self, code: int, payload: dict[str, Any]) -> None:
                raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                try:
                    self.wfile.write(raw)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def _check_auth(self) -> bool:
                if not host.control_token:
                    return True
                got = (self.headers.get("X-Worker-Token") or "").strip()
                if not hmac.compare_digest(got, host.control_token):
                    self._send(401, {"detail": "invalid worker token"})
                    return False
                return True

            def do_GET(self) -> None:
                if not self._check_auth():
                    return
                if self.path == "/_worker/status":
                    self._send(200, host.status_snapshot())
                    return
                self._send(404, {"detail": "not found"})

            def do_POST(self) -> None:
                if not self._check_auth():
                    return
                try:
                    length = int(self.headers.get("Content-Length") or "0")
                    raw = self.rfile.read(min(length, 1024 * 1024)) if length > 0 else b"{}"
                    body = json.loads(raw.decode("utf-8")) if raw else {}
                    if not isinstance(body, dict):
                        body = {}
                except Exception:
                    self._send(400, {"detail": "invalid json"})
                    return

                try:
                    if self.path == "/_worker/profiles/mount":
                        self._send(200, host.mount_profile(body))
                        return
                    if self.path == "/_worker/profiles/unmount":
                        self._send(200, host.unmount_profile(str(body.get("profile_id") or "")))
                        return
                    if self.path == "/_worker/shared/mcp-token":
                        self._send(
                            200,
                            host.update_shared_mcp(
                                mcp_token=str(body.get("mcp_token") or ""),
                                mcp_url=str(body.get("mcp_url") or ""),
                            ),
                        )
                        return
                    if self.path == "/_worker/shutdown":
                        self._send(200, {"ok": True})
                        threading.Thread(target=host.shutdown, daemon=True).start()
                        return
                    self._send(404, {"detail": "not found"})
                except Exception as exc:
                    self._send(422, {"detail": str(exc)})

        srv = ThreadingHTTPServer(("127.0.0.1", self.control_port), ControlHandler)
        self._control_srv = srv
        self.control_port = int(srv.server_address[1])
        self.logger.info(
            "vcat_agent Worker 已启动 | runtime_key=%s | version=%s | control_port=%d | pid=%d",
            self.runtime_key,
            AGENT_VERSION,
            self.control_port,
            os.getpid(),
        )
        t = threading.Thread(target=srv.serve_forever, daemon=True, name="worker-control-http")
        t.start()
        try:
            while not self._stop_event.is_set():
                self._stop_event.wait(timeout=1.0)
        except KeyboardInterrupt:
            pass
        finally:
            self.shutdown()
        return 0


def main() -> int:
    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument("--env-file", default="")
    pre.add_argument("--worker-mode", action="store_true")
    known, _ = pre.parse_known_args()
    default_state_dir = Path(os.environ.get("VCAT_STATE_DIR", str(Path.home() / ".acquisition-vcat-agent"))).expanduser()
    if not known.worker_mode:
        if known.env_file:
            _load_env_file(Path(known.env_file).expanduser())
        else:
            _load_env_file(default_state_dir / "vcat_agent.env")
            _load_env_file(Path(__file__).resolve().parent / "vcat_agent.env")
            _load_env_file(Path(__file__).resolve().parent.parent / ".env")

    parser = argparse.ArgumentParser(description="1:1 local companion execution agent for acquisition-space", parents=[pre])
    parser.add_argument("--mode", default=os.environ.get("VCAT_AGENT_MODE", "client_local"))
    parser.add_argument("--server", default=os.environ.get("VCAT_SERVER_URL", ""), help="acquisition-space server base URL")
    parser.add_argument("--mcp-url", default=os.environ.get("VCAT_MCP_URL", "http://127.0.0.1:3199/mcp"))
    parser.add_argument("--mcp-token", default=os.environ.get("VCAT_MCP_TOKEN", ""))
    parser.add_argument("--pair-token", default="")
    parser.add_argument("--register-only", action="store_true", help="Register credentials, persist env, and exit")
    parser.add_argument("--handle-url", default="", help="Handle acq-vcat-agent:// protocol URL")
    parser.add_argument("--allow-unpaired", action="store_true", help="Allow starting in unpaired standby mode waiting for browser pairing")
    parser.add_argument("--node-name", default=os.environ.get("VCAT_NODE_NAME", ""))
    parser.add_argument("--local-port", type=int, default=int(os.environ.get("VCAT_LOCAL_PORT", "18899")))
    parser.add_argument("--poll-wait", type=float, default=float(os.environ.get("VCAT_POLL_WAIT", "25")))
    parser.add_argument("--min-interval", type=float, default=float(os.environ.get("VCAT_MIN_INTERVAL", "0")))
    parser.add_argument("--fast-workers", type=int, default=int(os.environ.get("VCAT_FAST_WORKERS", "4")))
    parser.add_argument("--runtime-key", default="", help="Worker mode: version-sha runtime key")
    parser.add_argument("--control-port", type=int, default=0, help="Worker mode: loopback control port")
    parser.add_argument("--control-token", default="", help="Worker mode: shared secret for control HTTP")
    parser.add_argument("--shell-callback-url", default="", help="Worker mode: shell internal callback URL")
    parser.add_argument("--shell-callback-token", default="", help="Worker mode: shell internal callback token")
    parser.add_argument("--shared-root", default="", help="Worker mode: shared ~/.acquisition-vcat-agent root")
    parser.add_argument(
        "--state-dir",
        default=str(default_state_dir),
    )
    args = parser.parse_args()

    if args.worker_mode:
        shared_root = Path(args.shared_root or args.state_dir).expanduser()
        log_dir = shared_root / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        rt_key = (args.runtime_key or f"{AGENT_VERSION}-local").strip()
        w_logger = logging.getLogger(f"vcat_worker.{rt_key}")
        w_logger.setLevel(logging.INFO)
        if not w_logger.handlers:
            safe_rt = re.sub(r"[^a-zA-Z0-9._-]+", "_", rt_key)
            fh = RotatingFileHandler(log_dir / f"worker-{safe_rt}.log", maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8")
            fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
            w_logger.addHandler(fh)
        worker_host = MultiProfileWorkerHost(
            runtime_key=rt_key,
            control_port=int(args.control_port or 0),
            control_token=(args.control_token or os.environ.get("ACQ_WORKER_CONTROL_TOKEN") or "").strip(),
            shell_callback_url=args.shell_callback_url,
            shell_callback_token=(args.shell_callback_token or os.environ.get("ACQ_SHELL_CALLBACK_TOKEN") or "").strip(),
            shared_root=shared_root,
            logger=w_logger,
        )
        return worker_host.serve_forever()

    state_dir = Path(args.state_dir).expanduser()
    if args.server:
        persist_agent_env(state_dir, args.server, local_port=args.local_port, sync_user_env=True)
    elif args.register_only:
        print("请通过 --server 或环境变量 VCAT_SERVER_URL 提供获客空间服务地址", file=sys.stderr)
        return 2

    cli_node_name_provided = any(arg == "--node-name" or arg.startswith("--node-name=") for arg in sys.argv[1:])
    runner = VcatAgentRunner(
        server_url=args.server,
        mcp_url=args.mcp_url,
        mcp_token=args.mcp_token,
        state_dir=state_dir,
        mode="client_local",
        node_name=(args.node_name or "").strip(),
        explicit_node_name=cli_node_name_provided,
        local_port=args.local_port,
        min_interval_sec=max(0.0, float(args.min_interval)),
        poll_wait=args.poll_wait,
        fast_workers=args.fast_workers,
    )
    if args.pair_token:
        runner.register(
            args.pair_token,
            (args.node_name or "").strip() or platform.node() or "local-agent",
            replace_node_id=runner.node_id or None,
        )
    if args.register_only:
        return 0

    return run_agent_forever(
        runner,
        state_dir=state_dir,
        poll_wait=args.poll_wait,
        handle_url=args.handle_url,
    )


if __name__ == "__main__":
    raise SystemExit(main())
