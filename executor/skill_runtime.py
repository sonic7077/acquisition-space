#!/usr/bin/env python3
"""Local Skill Runtime & Plugin Manager for the unified Acquisition Agent (Stage 1).

Provides:
1. Host hardware & browser capability probing (OS, arch, CPU cores, free disk, HW encoders, Chrome/Edge).
2. PluginManager: server-hosted Range download, SHA-256 verification, version-isolated extraction under
   `<state_dir>/plugins/<pack_id>/<version>/`, ref-count tracking, and safe minor-version GC.
3. LocalAssetRegistry: sandboxed local output registry under `<state_dir>/workspace/` for 127.0.0.1 preview.
4. SkillRunner: strictly whitelisted declarative atomic operations (NEVER arbitrary shell execution):
   - image.render_social_cards (built-in Pillow, zero heavy download)
   - image.render_storyboard_frames (built-in Pillow + optional pack-fonts-cjk)
   - media.assemble_video (isolated pack-media-core ffmpeg, HW-encode with libx264 fallback)
   - media.video_polish (isolated pack-media-core ffmpeg + Pillow banner overlay + cover extract)
   - media.probe (isolated pack-media-core ffprobe / ffmpeg inspection)
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import base64
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
import math
import mimetypes
import os
from pathlib import Path
import platform
import random
import re
import secrets
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tarfile
import threading
import time
from typing import Any, Callable
from urllib.parse import unquote, urlparse
import urllib.request

RUNNER_PROTOCOL_VERSION = "v2"

ALLOWED_ATOMIC_OPS = frozenset({
    "image.render_social_cards",
    "image.render_storyboard_frames",
    "render.html_snapshot",
    "render.html_frames",
    "render.timeline_video",
    "render.pixel_video",
    "media.assemble_video",
    "media.video_polish",
    "media.presenter_package",
    "media.extract_audio",
    "media.probe",
    "asr.transcribe",
    "plugin.run_signed",
})

DEFAULT_RUNTIME_POLICY: dict[str, Any] = {
    "policy_version": "default",
    "auto_hot_upgrade": True,
    "idle_upgrade_seconds": 60,
    "client_preprocess_enabled": True,
    "extra_browser_paths": [],
    "extra_font_paths": [],
    "cos_download_timeout_sec": 180.0,
    "cos_download_retries": 3,
    "ffmpeg_threads": 0,
    "cdp_max_chunks": 0,
    "job_timeout_sec": 1800,
    "presenter_enhanced_default": True,
}

_RUNTIME_POLICY_LOCK = threading.Lock()
_RUNTIME_POLICY: dict[str, Any] = dict(DEFAULT_RUNTIME_POLICY)


def get_runtime_policy() -> dict[str, Any]:
    with _RUNTIME_POLICY_LOCK:
        return dict(_RUNTIME_POLICY)


def apply_runtime_policy(policy: dict[str, Any] | None) -> dict[str, Any]:
    """Merge server-pushed database runtime_policy into in-memory client runtime settings."""
    if not isinstance(policy, dict):
        return get_runtime_policy()
    cleaned: dict[str, Any] = dict(DEFAULT_RUNTIME_POLICY)
    for k, default_val in DEFAULT_RUNTIME_POLICY.items():
        if k not in policy:
            continue
        val = policy.get(k)
        if isinstance(default_val, bool):
            cleaned[k] = bool(val)
        elif isinstance(default_val, int):
            try:
                cleaned[k] = max(0, int(val))
            except (TypeError, ValueError):
                cleaned[k] = default_val
        elif isinstance(default_val, float):
            try:
                cleaned[k] = max(5.0, float(val))
            except (TypeError, ValueError):
                cleaned[k] = default_val
        elif isinstance(default_val, list):
            if isinstance(val, list):
                cleaned[k] = [str(x).strip() for x in val if str(x).strip()][:32]
        else:
            cleaned[k] = str(val or default_val).strip() or default_val
    with _RUNTIME_POLICY_LOCK:
        _RUNTIME_POLICY.clear()
        _RUNTIME_POLICY.update(cleaned)
        return dict(_RUNTIME_POLICY)

TIMELINE_VIDEO_ENGINES = ("flat", "markmap", "lanshu")

TIMELINE_CLIENT_PREPROCESS_CAPS = (
    "flat_audio",
    "lanshu_asr",
    "lanshu_audio",
    "markmap_measure",
    "markmap_audio",
)

_TIMELINE_ENGINE_PRESETS: dict[str, dict[str, Any]] = {
    "flat": {
        "ready_expr": "window.__ready === true || Boolean(window.__bootError)",
        "boot_error_expr": "window.__bootError || ''",
        "duration_expr": "Number(window.TOTAL || window.__duration || 0)",
        "seek_template": "(() => {{ window.renderAt({t}); return true; }})()",
        "warmup_frames": 1,
        "post_ready_wait_ms": 0,
        "frame_format": "jpeg",
        "jpeg_quality": 92,
        "crf": 18,
        "preset": "faster",
        "tune": "animation",
        "cover_style": "flat_top_gold",
        "cover_at_ratio": 0.42,
        "cover_crop_height_ratio": 0.85,
    },
    "markmap": {
        "ready_expr": "window.__ready === true",
        "boot_error_expr": "",
        "duration_expr": "Number(window.__duration || 0)",
        "seek_template": "(() => {{ window.__seek({t}); return true; }})()",
        "warmup_frames": 1,
        "post_ready_wait_ms": 300,
        "frame_format": "jpeg",
        "jpeg_quality": 94,
        "crf": 18,
        "preset": "faster",
        "tune": "animation",
        "cover_style": "markmap_top_red",
        "cover_at_ratio": 0.45,
        "cover_crop_height_ratio": 0.86,
    },
    "lanshu": {
        "ready_expr": "Boolean(window.__timelines && window.__timelines.main)",
        "boot_error_expr": "",
        "duration_expr": "Number(window.__timelines && window.__timelines.main ? window.__timelines.main.duration() : 0)",
        "seek_template": "(() => {{ window.__timelines.main.time({t}); return true; }})()",
        "warmup_frames": 1,
        "post_ready_wait_ms": 150,
        "frame_format": "jpeg",
        "jpeg_quality": 92,
        "crf": 22,
        "preset": "faster",
        "tune": "",
        "cover_style": "lanshu_bottom_fade",
        "cover_at_ratio": 0.35,
        "cover_crop_height_ratio": 0.86,
    },
}

_TIMELINE_STATIC_MIME: dict[str, str] = {
    ".html": "text/html; charset=utf-8",
    ".htm": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".ttf": "font/ttf",
    ".otf": "font/otf",
    ".ttc": "font/collection",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".m4a": "audio/mp4",
    ".wav": "audio/wav",
}


def _detect_total_ram_gb() -> float | None:
    try:
        sys_name = platform.system().lower()
        if sys_name == "darwin":
            out = subprocess.check_output(["sysctl", "-n", "hw.memsize"], text=True, timeout=3).strip()
            return round(int(out) / (1024 ** 3), 1)
        if sys_name == "linux" and Path("/proc/meminfo").is_file():
            for line in Path("/proc/meminfo").read_text(encoding="utf-8", errors="ignore").splitlines():
                if line.startswith("MemTotal:"):
                    kb = int(line.split()[1])
                    return round(kb / (1024 ** 2), 1)
        if sys_name.startswith("win"):
            import ctypes

            class _MemStat(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            st = _MemStat()
            st.dwLength = ctypes.sizeof(_MemStat)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
                return round(st.ullTotalPhys / (1024 ** 3), 1)
    except Exception:
        pass
    return None


def _kill_process_tree(proc: subprocess.Popen | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                capture_output=True,
                timeout=8,
                check=False,
                **_subprocess_kwargs(low_priority=False),
            )
        else:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                proc.kill()
    except Exception:
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


class _MinimalCDPClient:
    """Zero-dependency pure-Python RFC 6455 WebSocket client for Chrome DevTools Protocol."""

    def __init__(self, ws_url: str, *, timeout: float = 60.0) -> None:
        parsed = urlparse(ws_url)
        host = parsed.hostname or "127.0.0.1"
        port = int(parsed.port or 80)
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        self._sock = socket.create_connection((host, port), timeout=timeout)
        self._sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self._sock.settimeout(timeout)
        self._buf = bytearray()
        self._req_id = 0

        ws_key = base64.b64encode(secrets.token_bytes(16)).decode("ascii")
        handshake = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {ws_key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n\r\n"
        ).encode("ascii")
        self._sock.sendall(handshake)

        header_end = -1
        while header_end < 0:
            chunk = self._sock.recv(8192)
            if not chunk:
                raise RuntimeError("CDP WebSocket 握手被关闭")
            self._buf.extend(chunk)
            header_end = self._buf.find(b"\r\n\r\n")
            if len(self._buf) > 65536 and header_end < 0:
                raise RuntimeError("CDP WebSocket 握手响应头异常过长")
        raw_header = bytes(self._buf[:header_end]).decode("latin-1", errors="replace")
        del self._buf[: header_end + 4]
        status_line = raw_header.splitlines()[0] if raw_header else ""
        if "101" not in status_line:
            raise RuntimeError(f"CDP WebSocket 握手失败: {status_line[:160]}")

    def close(self) -> None:
        try:
            self._send_frame(0x8, b"")
        except Exception:
            pass
        try:
            self._sock.close()
        except OSError:
            pass

    def _recv_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self._sock.recv(max(65536, n - len(self._buf)))
            if not chunk:
                raise RuntimeError("CDP WebSocket 连接意外断开")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        mask = secrets.token_bytes(4)
        length = len(payload)
        header = bytearray([0x80 | (opcode & 0x0F)])
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask)
        masked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
        self._sock.sendall(bytes(header) + masked)

    def _recv_message(self) -> str:
        fragments: list[bytes] = []
        while True:
            b1, b2 = self._recv_exact(2)
            fin = bool(b1 & 0x80)
            opcode = b1 & 0x0F
            masked = bool(b2 & 0x80)
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._recv_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._recv_exact(8))[0]
            mask_key = self._recv_exact(4) if masked else b""
            data = self._recv_exact(length) if length else b""
            if masked and data:
                data = bytes(b ^ mask_key[i & 3] for i, b in enumerate(data))
            if opcode == 0x8:
                raise RuntimeError("CDP WebSocket 已由浏览器关闭")
            if opcode == 0x9:
                self._send_frame(0xA, data)
                continue
            if opcode == 0xA:
                continue
            fragments.append(data)
            if fin:
                return b"".join(fragments).decode("utf-8", errors="replace")

    def call(self, method: str, params: dict[str, Any] | None = None, *, timeout: float = 60.0) -> dict[str, Any]:
        self._sock.settimeout(timeout)
        self._req_id += 1
        req_id = self._req_id
        msg = json.dumps({"id": req_id, "method": method, "params": params or {}}, separators=(",", ":")).encode("utf-8")
        self._send_frame(0x1, msg)
        deadline = time.monotonic() + timeout
        while True:
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise TimeoutError(f"CDP 调用超时: {method}")
            self._sock.settimeout(max(0.5, rem))
            raw = self._recv_message()
            parsed = json.loads(raw)
            if parsed.get("id") != req_id:
                continue
            if "error" in parsed:
                err = parsed["error"]
                raise RuntimeError(f"CDP 错误 ({method}): {err.get('message') or err}")
            return parsed.get("result") or {}

    def eval_value(
        self,
        expression: str,
        *,
        await_promise: bool = True,
        timeout: float = 30.0,
        return_value: bool = True,
    ) -> Any:
        try:
            res = self.call(
                "Runtime.evaluate",
                {
                    "expression": expression,
                    "returnByValue": bool(return_value),
                    "awaitPromise": await_promise,
                },
                timeout=timeout,
            )
        except RuntimeError as exc:
            if return_value and "Object reference chain is too long" in str(exc):
                res = self.call(
                    "Runtime.evaluate",
                    {
                        "expression": expression,
                        "returnByValue": False,
                        "awaitPromise": await_promise,
                    },
                    timeout=timeout,
                )
            else:
                raise
        exc = res.get("exceptionDetails")
        if exc:
            desc = (exc.get("exception") or {}).get("description") or exc.get("text") or str(exc)
            raise RuntimeError(f"页面 JS 执行异常: {desc[:300]}")
        if not return_value:
            return None
        return (res.get("result") or {}).get("value")


def _start_timeline_http_server(bundle_dir: Path, fonts_dir: Path | None) -> tuple[ThreadingHTTPServer, int, threading.Thread]:
    """Start ephemeral 127.0.0.1 HTTP server exposing bundle root `/` and shared web fonts `/__fonts__/`."""
    bundle_real = bundle_dir.resolve()
    fonts_real = fonts_dir.resolve() if (fonts_dir and fonts_dir.is_dir()) else None

    class _Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:  # noqa: N802
            raw_path = unquote((self.path or "/").split("?", 1)[0])
            if raw_path.startswith("/__fonts__/"):
                if fonts_real is None:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                rel = raw_path[len("/__fonts__/"):].lstrip("/")
                base = fonts_real
            else:
                rel = "index.html" if raw_path in ("", "/") else raw_path.lstrip("/")
                base = bundle_real
            try:
                target = (base / rel).resolve()
            except OSError:
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if not str(target).startswith(str(base)) or not target.is_file():
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            data = target.read_bytes()
            ctype = _TIMELINE_STATIC_MIME.get(target.suffix.lower()) or mimetypes.guess_type(str(target))[0] or "application/octet-stream"
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "public, max-age=3600")
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.daemon_threads = True
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, name=f"timeline-http-{port}", daemon=True)
    thread.start()
    return server, port, thread


def current_platform_key() -> str:
    sys_name = platform.system().lower()
    mach = platform.machine().lower()
    if sys_name == "darwin":
        return "macos_arm64" if mach in ("arm64", "aarch64") else "macos_x64"
    if sys_name.startswith("win"):
        return "windows_x64"
    return "linux_arm64" if mach in ("arm64", "aarch64") else "linux_x64"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_semver(ver: str) -> tuple[int, int, int]:
    nums = [int(x) for x in re.findall(r"\d+", str(ver or ""))]
    while len(nums) < 3:
        nums.append(0)
    return nums[0], nums[1], nums[2]


def _hex_to_rgb(color: str, default: tuple[int, int, int] = (24, 22, 19)) -> tuple[int, int, int]:
    s = str(color or "").strip().lstrip("#")
    if len(s) == 6:
        try:
            return int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)
        except ValueError:
            pass
    return default


def _subprocess_kwargs(*, low_priority: bool = True) -> dict[str, Any]:
    kwargs: dict[str, Any] = {}
    if os.name == "nt":
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        if low_priority:
            flags |= getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0x00004000)
        kwargs["creationflags"] = flags
    elif low_priority and hasattr(os, "nice"):
        def _preexec():
            try:
                os.nice(10)
            except OSError:
                pass
        kwargs["preexec_fn"] = _preexec
    return kwargs


def _probe_system_browsers() -> list[dict[str, Any]]:
    candidates: list[tuple[str, Path]] = []
    sys_name = platform.system().lower()
    if sys_name == "darwin":
        candidates = [
            ("chrome", Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")),
            ("edge", Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge")),
            ("chromium", Path("/Applications/Chromium.app/Contents/MacOS/Chromium")),
        ]
    elif sys_name.startswith("win"):
        for env_key in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
            base = os.environ.get(env_key)
            if not base:
                continue
            candidates.append(("edge", Path(base) / "Microsoft/Edge/Application/msedge.exe"))
            candidates.append(("chrome", Path(base) / "Google/Chrome/Application/chrome.exe"))
    else:
        for name in ("google-chrome", "chromium", "chromium-browser", "microsoft-edge"):
            found = shutil.which(name)
            if found:
                candidates.append((name, Path(found)))

    # Append hot-configured browser paths from database runtime_policy (zero Agent release needed)
    for extra in get_runtime_policy().get("extra_browser_paths") or []:
        try:
            p = Path(str(extra)).expanduser()
            candidates.append(("custom_browser", p))
        except Exception:
            continue

    results: list[dict[str, Any]] = []
    seen: set[str] = set()
    for kind, path in candidates:
        if not path.is_file():
            continue
        real = str(path.resolve())
        if real in seen:
            continue
        seen.add(real)
        major = None
        version_str = ""
        try:
            proc = subprocess.run(
                [real, "--version"],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
                **_subprocess_kwargs(low_priority=False),
            )
            out = (proc.stdout or proc.stderr or "").strip()
            m = re.search(r"(\d+)\.(\d+)\.(\d+)", out)
            if m:
                version_str = m.group(0)
                major = int(m.group(1))
        except Exception:
            pass
        results.append({
            "kind": kind,
            "path": real,
            "version": version_str,
            "major": major,
            "eligible": bool(major is None or major >= 120),
        })
    return results


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(256 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


class PausePreemptedError(RuntimeError):
    """Raised when a running slow job cleanly yields at a chunk boundary for a higher-priority job."""

    def __init__(self, reason: str = "deadline_preempt", checkpoint: dict[str, Any] | None = None) -> None:
        super().__init__(f"任务已安全暂停礼让: {reason}")
        self.reason = reason
        self.checkpoint = dict(checkpoint or {})


HEAVY_VIDEO_OPS = frozenset({
    "render.timeline_video",
    "render.pixel_video",
    "media.assemble_video",
    "media.video_polish",
    "media.presenter_package",
})


class _LocalRenderGate:
    """Process-wide (and cross-profile via optional file lock) hardware concurrency controller.

    - Lightweight image/probe jobs run concurrently up to 2 without interrupting slow video jobs.
    - Heavy video jobs:
      * High-spec host (RAM >= 24GB and CPU >= 10 cores): up to 2 concurrent (slow capped to 1 chunk).
      * Standard host: max 1 heavy video at a time; when a fast heavy video arrives, it signals
        active slow video job(s) to cooperatively yield at chunk boundary, runs fast video at full
        speed, then releases the gate so slow video resumes automatically.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._light_active = 0
        self._heavy_active = 0
        self._fast_heavy_waiting = 0
        self._slow_yield_events: dict[str, threading.Event] = {}

    @staticmethod
    def is_high_spec_host() -> bool:
        cores = os.cpu_count() or 4
        ram = _detect_total_ram_gb()
        return cores >= 10 and (ram is not None and ram >= 24.0)

    def max_heavy_slots(self) -> int:
        return 2 if self.is_high_spec_host() else 1

    def acquire_light(self, cancel_ev: threading.Event | None = None) -> None:
        with self._cond:
            while self._light_active >= 2:
                if cancel_ev and cancel_ev.is_set():
                    raise RuntimeError("任务已被取消")
                self._cond.wait(timeout=0.3)
            self._light_active += 1

    def release_light(self) -> None:
        with self._cond:
            self._light_active = max(0, self._light_active - 1)
            self._cond.notify_all()

    def acquire_heavy(
        self,
        job_id: str,
        *,
        is_fast: bool,
        yield_ev: threading.Event | None = None,
        cancel_ev: threading.Event | None = None,
    ) -> int:
        """Acquire a heavy video render slot. Returns recommended max_chunks cap for this run."""
        with self._cond:
            max_slots = self.max_heavy_slots()
            if is_fast:
                self._fast_heavy_waiting += 1
                if max_slots <= 1:
                    for ev in self._slow_yield_events.values():
                        ev.set()
            try:
                while self._heavy_active >= max_slots or (not is_fast and self._fast_heavy_waiting > 0):
                    if cancel_ev and cancel_ev.is_set():
                        raise RuntimeError("任务已被取消")
                    self._cond.wait(timeout=0.25)
                self._heavy_active += 1
                if not is_fast and yield_ev is not None:
                    self._slow_yield_events[job_id] = yield_ev
                if not is_fast and max_slots > 1 and self._heavy_active > 1:
                    return 1
                return 0
            finally:
                if is_fast:
                    self._fast_heavy_waiting = max(0, self._fast_heavy_waiting - 1)
                    if self._fast_heavy_waiting == 0:
                        for ev in self._slow_yield_events.values():
                            ev.clear()
                    self._cond.notify_all()

    def release_heavy(self, job_id: str) -> None:
        with self._cond:
            self._heavy_active = max(0, self._heavy_active - 1)
            self._slow_yield_events.pop(job_id, None)
            self._cond.notify_all()

    def wait_through_yield(
        self,
        job_id: str,
        yield_ev: threading.Event,
        *,
        cancel_ev: threading.Event | None = None,
        pause_ev: threading.Event | None = None,
        on_yield: Callable[[], None] | None = None,
    ) -> None:
        """Temporarily release the heavy slot while a fast video Demo runs, then re-acquire."""
        if not yield_ev.is_set():
            return
        if on_yield:
            try:
                on_yield()
            except Exception:
                pass
        with self._cond:
            self._heavy_active = max(0, self._heavy_active - 1)
            self._cond.notify_all()
            while self._fast_heavy_waiting > 0 or self._heavy_active >= self.max_heavy_slots():
                if cancel_ev and cancel_ev.is_set():
                    raise RuntimeError("任务已被取消")
                if pause_ev and pause_ev.is_set():
                    raise PausePreemptedError("deadline_preempt")
                self._cond.wait(timeout=0.25)
            yield_ev.clear()
            self._heavy_active += 1


_GLOBAL_RENDER_GATE = _LocalRenderGate()


class PluginManager:
    """Version-isolated plugin pack manager under `<state_dir>/plugins/`."""

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = Path(state_dir).expanduser().resolve()
        self.plugins_dir = self.state_dir / "plugins"
        self.models_dir = self.plugins_dir / "models"
        self.libs_cache_dir = self.plugins_dir / "libs-cache"
        self.downloads_dir = self.plugins_dir / ".downloads"
        self.ledger_path = self.plugins_dir / "installed.json"
        self._lock = threading.RLock()
        self._pack_locks: dict[str, threading.Lock] = {}
        self._pack_locks_guard = threading.Lock()
        self._ref_counts: dict[str, int] = {}
        for d in (self.plugins_dir, self.models_dir, self.libs_cache_dir, self.downloads_dir):
            d.mkdir(parents=True, exist_ok=True)

    def _get_pack_lock(self, pack_id: str) -> threading.Lock:
        with self._pack_locks_guard:
            lk = self._pack_locks.get(pack_id)
            if lk is None:
                lk = threading.Lock()
                self._pack_locks[pack_id] = lk
            return lk

    def _load_ledger(self) -> dict[str, Any]:
        if not self.ledger_path.is_file():
            return {"schema_version": 1, "packs": {}}
        try:
            data = json.loads(self.ledger_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("packs"), dict):
                return data
        except (OSError, ValueError):
            pass
        return {"schema_version": 1, "packs": {}}

    def _save_ledger(self, ledger: dict[str, Any]) -> None:
        ledger["updated_at"] = _now_iso()
        tmp = self.ledger_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.ledger_path)

    def list_installed(self) -> dict[str, Any]:
        """Return `{pack_id: {version, path, sha256, size_bytes, entries, versions}}` for active packs."""
        with self._lock:
            ledger = self._load_ledger()
            summary: dict[str, Any] = {}
            for pack_id, versions in (ledger.get("packs") or {}).items():
                if not isinstance(versions, dict) or not versions:
                    continue
                valid_versions: dict[str, dict[str, Any]] = {}
                for ver, meta in versions.items():
                    if not isinstance(meta, dict):
                        continue
                    pdir = Path(str(meta.get("dir") or (self.plugins_dir / pack_id / ver)))
                    if pdir.is_dir() and (pdir / "manifest.json").is_file():
                        valid_versions[ver] = meta
                if not valid_versions:
                    continue
                latest_ver = sorted(valid_versions.keys(), key=_parse_semver)[-1]
                active = valid_versions[latest_ver]
                summary[pack_id] = {
                    "version": latest_ver,
                    "versions": sorted(valid_versions.keys(), key=_parse_semver),
                    "size_bytes": int(active.get("size_bytes") or 0),
                    "sha256": str(active.get("sha256") or ""),
                    "entries": active.get("entries") or {},
                    "installed_at": active.get("installed_at") or "",
                }
            return summary

    def acquire_ref(self, pack_id: str, version: str) -> None:
        with self._lock:
            key = f"{pack_id}@{version}"
            self._ref_counts[key] = self._ref_counts.get(key, 0) + 1

    def release_ref(self, pack_id: str, version: str) -> None:
        with self._lock:
            key = f"{pack_id}@{version}"
            cur = self._ref_counts.get(key, 0)
            if cur <= 1:
                self._ref_counts.pop(key, None)
            else:
                self._ref_counts[key] = cur - 1

    def resolve_pack_dir(self, pack_id: str, version_spec: str | None = None) -> tuple[str, Path, dict[str, Any]] | None:
        with self._lock:
            ledger = self._load_ledger()
            versions = (ledger.get("packs") or {}).get(pack_id)
            if not isinstance(versions, dict) or not versions:
                return None
            candidates: list[tuple[tuple[int, int, int], str, dict[str, Any]]] = []
            want_caret: tuple[int, int, int] | None = None
            if version_spec and str(version_spec).strip().startswith("^"):
                want_caret = _parse_semver(str(version_spec).strip()[1:])
            for ver, meta in versions.items():
                if not isinstance(meta, dict):
                    continue
                sv = _parse_semver(ver)
                if want_caret is not None and (sv[0] != want_caret[0] or sv < want_caret):
                    continue
                pdir = Path(str(meta.get("dir") or (self.plugins_dir / pack_id / ver)))
                if pdir.is_dir() and (pdir / "manifest.json").is_file():
                    candidates.append((sv, ver, meta))
            if not candidates:
                return None
            candidates.sort(key=lambda x: x[0])
            _, chosen_ver, meta = candidates[-1]
            pdir = Path(str(meta.get("dir") or (self.plugins_dir / pack_id / chosen_ver)))
            meta["last_used_at"] = _now_iso()
            self._save_ledger(ledger)
            return chosen_ver, pdir, meta

    def resolve_entry(self, pack_id: str, entry_name: str, version_spec: str | None = None) -> tuple[str, Path] | None:
        resolved = self.resolve_pack_dir(pack_id, version_spec=version_spec)
        if not resolved:
            return None
        ver, pdir, meta = resolved
        entries = meta.get("entries") or {}
        rel = entries.get(entry_name)
        if not rel:
            return None
        target = (pdir / str(rel)).resolve()
        if not str(target).startswith(str(pdir.resolve())) or not target.is_file():
            return None
        return ver, target

    def isolated_env(self, extra_pack_dirs: list[Path] | None = None) -> dict[str, str]:
        """Construct a clean subprocess environment that never leaks host Python/Node/PATH overrides."""
        keep_keys = ("HOME", "USERPROFILE", "TMPDIR", "TEMP", "TMP", "SYSTEMROOT", "WINDIR", "COMSPEC", "LANG", "LC_ALL")
        env = {k: os.environ[k] for k in keep_keys if k in os.environ}
        bin_dirs: list[str] = []
        for pdir in (extra_pack_dirs or []):
            b = pdir / "bin"
            if b.is_dir():
                bin_dirs.append(str(b.resolve()))
        env["PATH"] = os.pathsep.join(bin_dirs) if bin_dirs else ""
        return env

    def _safe_extract_tar_gz(self, archive: Path, dest_dir: Path) -> dict[str, Any]:
        if dest_dir.exists():
            shutil.rmtree(dest_dir, ignore_errors=True)
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest_real = dest_dir.resolve()
        with tarfile.open(archive, "r:gz") as tar:
            for member in tar.getmembers():
                if member.issym() or member.islnk() or member.isdev():
                    raise ValueError(f"安全校验拒绝：插件包包含不允许的链接或设备项 {member.name}")
                rel = Path(member.name)
                if rel.is_absolute() or ".." in rel.parts:
                    raise ValueError(f"安全校验拒绝：插件包路径越界 {member.name}")
                target = (dest_real / rel).resolve()
                if not str(target).startswith(str(dest_real)):
                    raise ValueError(f"安全校验拒绝：插件包目标越界 {member.name}")
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                elif member.isfile():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    src_fh = tar.extractfile(member)
                    if src_fh is None:
                        continue
                    with src_fh, target.open("wb") as out_fh:
                        shutil.copyfileobj(src_fh, out_fh)
                    if member.mode & 0o111:
                        try:
                            target.chmod(0o755)
                        except OSError:
                            pass
        manifest_path = dest_real / "manifest.json"
        if not manifest_path.is_file():
            raise ValueError("插件包缺少 manifest.json")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(manifest, dict):
            raise ValueError("插件包 manifest.json 格式无效")
        return manifest

    def _extract_with_test_cache(self, archive: Path, dest_dir: Path, sha256_hex: str) -> dict[str, Any]:
        """在测试态复用已通过安全解压校验的只读解包目录（硬链接文件树），避免跨分片重复解压大体积二进制。"""
        raw_cache = str(os.environ.get("ACQUISITION_TEST_PACK_CACHE_DIR") or "").strip()
        if not raw_cache or not sha256_hex:
            return self._safe_extract_tar_gz(archive, dest_dir)
        cache_dir = Path(raw_cache)
        extracted_root = cache_dir / "extracted"
        locks_dir = cache_dir / "locks"
        extracted_root.mkdir(parents=True, exist_ok=True)
        locks_dir.mkdir(parents=True, exist_ok=True)
        cached_dir = extracted_root / sha256_hex.lower()
        ready_flag = cached_dir / ".ready"
        lock_path = locks_dir / f"extract-{sha256_hex.lower()[:24]}.lock"

        def _hardlink_tree(src_root: Path, dst_root: Path) -> None:
            dst_root.mkdir(parents=True, exist_ok=True)
            for item in src_root.rglob("*"):
                if item.name == ".ready":
                    continue
                rel = item.relative_to(src_root)
                out = dst_root / rel
                if item.is_dir():
                    out.mkdir(parents=True, exist_ok=True)
                elif item.is_file():
                    out.parent.mkdir(parents=True, exist_ok=True)
                    try:
                        os.link(item, out)
                    except OSError:
                        shutil.copy2(item, out)

        try:
            import fcntl
        except ImportError:
            fcntl = None

        with lock_path.open("a+") as lock_fh:
            if fcntl is not None:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
            try:
                if ready_flag.is_file() and (cached_dir / "manifest.json").is_file():
                    _hardlink_tree(cached_dir, dest_dir)
                    return json.loads((dest_dir / "manifest.json").read_text(encoding="utf-8"))
                tmp_cached = extracted_root / f".tmp-{sha256_hex.lower()[:16]}-{os.getpid()}-{secrets.token_hex(3)}"
                try:
                    manifest = self._safe_extract_tar_gz(archive, tmp_cached)
                    (tmp_cached / ".ready").write_text("ok", encoding="utf-8")
                    if cached_dir.exists():
                        shutil.rmtree(cached_dir, ignore_errors=True)
                    tmp_cached.replace(cached_dir)
                finally:
                    if tmp_cached.exists():
                        shutil.rmtree(tmp_cached, ignore_errors=True)
                _hardlink_tree(cached_dir, dest_dir)
                return manifest
            finally:
                if fcntl is not None:
                    fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)

    def install_pack(
        self,
        *,
        pack_id: str,
        version: str,
        download_path: str,
        expected_sha256: str,
        download_fn: Callable[[str, dict[str, str]], Any],
        progress_cb: Callable[[int, int, str], None] | None = None,
    ) -> dict[str, Any]:
        """Download a plugin pack from the server with HTTP Range resume, verify SHA-256, and extract isolated."""
        safe_pid = re.sub(r"[^A-Za-z0-9_.-]", "_", str(pack_id or "pack"))[:64]
        locks_dir = self.downloads_dir / ".locks"
        locks_dir.mkdir(parents=True, exist_ok=True)
        lock_file = locks_dir / f"install-{safe_pid}.lock"
        pack_thread_lock = self._get_pack_lock(pack_id)
        try:
            import fcntl as _fcntl
        except ImportError:
            _fcntl = None

        with pack_thread_lock:
            with lock_file.open("a+") as lfh:
                if _fcntl is not None:
                    _fcntl.flock(lfh.fileno(), _fcntl.LOCK_EX)
                try:
                    return self._install_pack_locked(
                        pack_id=pack_id,
                        version=version,
                        download_path=download_path,
                        expected_sha256=expected_sha256,
                        download_fn=download_fn,
                        progress_cb=progress_cb,
                    )
                finally:
                    if _fcntl is not None:
                        _fcntl.flock(lfh.fileno(), _fcntl.LOCK_UN)

    def _install_pack_locked(
        self,
        *,
        pack_id: str,
        version: str,
        download_path: str,
        expected_sha256: str,
        download_fn: Callable[[str, dict[str, str]], Any],
        progress_cb: Callable[[int, int, str], None] | None = None,
    ) -> dict[str, Any]:
        existing = self.resolve_pack_dir(pack_id)
        if existing and existing[0] == version and existing[2].get("sha256") == expected_sha256:
            return {
                "pack_id": pack_id,
                "version": version,
                "already_installed": True,
                "dir": str(existing[1]),
                "entries": existing[2].get("entries") or {},
            }

        part_path = self.downloads_dir / f"{pack_id}-{version}.tar.gz.part"
        final_archive = self.downloads_dir / f"{pack_id}-{version}.tar.gz"
        existing_bytes = part_path.stat().st_size if part_path.is_file() else 0
        headers: dict[str, str] = {}
        if existing_bytes > 0:
            headers["Range"] = f"bytes={existing_bytes}-"

        if progress_cb:
            progress_cb(existing_bytes, 0, f"正在从服务端拉取插件包 {pack_id}@{version}...")

        resp = download_fn(download_path, headers)
        mode = "ab" if (resp.status_code == 206 and existing_bytes > 0) else "wb"
        downloaded = existing_bytes if mode == "ab" else 0
        total_bytes = 0
        cr = resp.headers.get("Content-Range") or ""
        if "/" in cr:
            try:
                total_bytes = int(cr.rsplit("/", 1)[1])
            except ValueError:
                total_bytes = 0
        if not total_bytes:
            try:
                total_bytes = int(resp.headers.get("Content-Length") or "0") + downloaded
            except ValueError:
                total_bytes = 0

        last_cb_ts = time.monotonic()
        with part_path.open(mode) as fh:
            for chunk in resp.iter_bytes(chunk_size=256 * 1024):
                if not chunk:
                    continue
                fh.write(chunk)
                downloaded += len(chunk)
                now_ts = time.monotonic()
                if progress_cb and (now_ts - last_cb_ts >= 0.5):
                    progress_cb(downloaded, total_bytes, f"下载插件包 {pack_id}@{version}")
                    last_cb_ts = now_ts

        part_path.replace(final_archive)
        actual_sha = _sha256_file(final_archive)
        if expected_sha256 and actual_sha.lower() != expected_sha256.lower():
            final_archive.unlink(missing_ok=True)
            raise ValueError(f"插件包 {pack_id}@{version} SHA-256 校验失败，已拒绝安装")

        if progress_cb:
            progress_cb(downloaded, total_bytes or downloaded, f"正在解压隔离安装 {pack_id}@{version}...")

        stage_dir = self.plugins_dir / pack_id / f".stage-{version}-{secrets.token_hex(4)}"
        target_dir = self.plugins_dir / pack_id / version
        try:
            manifest = self._extract_with_test_cache(final_archive, stage_dir, actual_sha)
            with self._lock:
                if target_dir.exists():
                    shutil.rmtree(target_dir, ignore_errors=True)
                stage_dir.replace(target_dir)
                ledger = self._load_ledger()
                packs = ledger.setdefault("packs", {})
                versions = packs.setdefault(pack_id, {})
                dir_size = sum(f.stat().st_size for f in target_dir.rglob("*") if f.is_file())
                versions[version] = {
                    "version": version,
                    "dir": str(target_dir),
                    "sha256": actual_sha,
                    "size_bytes": dir_size,
                    "entries": manifest.get("entries") or {},
                    "platform": manifest.get("platform") or "",
                    "installed_at": _now_iso(),
                    "last_used_at": _now_iso(),
                }
                self._gc_same_major_locked(pack_id, version, versions)
                self._save_ledger(ledger)
        finally:
            final_archive.unlink(missing_ok=True)
            if stage_dir.exists():
                shutil.rmtree(stage_dir, ignore_errors=True)

        return {
            "pack_id": pack_id,
            "version": version,
            "already_installed": False,
            "dir": str(target_dir),
            "sha256": actual_sha,
            "entries": manifest.get("entries") or {},
        }

    def _gc_same_major_locked(self, pack_id: str, keep_version: str, versions: dict[str, Any]) -> None:
        keep_major = _parse_semver(keep_version)[0]
        to_remove: list[str] = []
        for ver in list(versions.keys()):
            if ver == keep_version:
                continue
            if _parse_semver(ver)[0] != keep_major:
                continue
            if self._ref_counts.get(f"{pack_id}@{ver}", 0) > 0:
                continue
            to_remove.append(ver)
        for ver in to_remove:
            meta = versions.pop(ver, None)
            if isinstance(meta, dict) and meta.get("dir"):
                shutil.rmtree(Path(str(meta["dir"])), ignore_errors=True)

    def uninstall_pack(self, pack_id: str, version: str | None = None) -> dict[str, Any]:
        removed: list[str] = []
        with self._lock:
            ledger = self._load_ledger()
            versions = (ledger.get("packs") or {}).get(pack_id)
            if not isinstance(versions, dict):
                return {"pack_id": pack_id, "removed": []}
            targets = [version] if version else list(versions.keys())
            for ver in targets:
                if ver not in versions:
                    continue
                if self._ref_counts.get(f"{pack_id}@{ver}", 0) > 0:
                    continue
                meta = versions.pop(ver, None)
                if isinstance(meta, dict) and meta.get("dir"):
                    shutil.rmtree(Path(str(meta["dir"])), ignore_errors=True)
                removed.append(ver)
            if not versions:
                ledger["packs"].pop(pack_id, None)
            self._save_ledger(ledger)
        return {"pack_id": pack_id, "removed": removed}

    def prune_cache(self, *, max_scratch_age_days: float = 2.0) -> dict[str, Any]:
        scratch_root = self.state_dir / "workspace" / "scratch"
        cutoff = time.time() - max(0, int(max_scratch_age_days)) * 86400
        removed_dirs = 0
        freed_bytes = 0
        if scratch_root.is_dir():
            for child in scratch_root.iterdir():
                try:
                    mtime = child.stat().st_mtime
                    if max_scratch_age_days == 0 or mtime < cutoff:
                        sz = sum(f.stat().st_size for f in child.rglob("*") if f.is_file()) if child.is_dir() else child.stat().st_size
                        if child.is_dir():
                            shutil.rmtree(child, ignore_errors=True)
                        else:
                            child.unlink(missing_ok=True)
                        removed_dirs += 1
                        freed_bytes += sz
                except OSError:
                    continue
        for stale in self.downloads_dir.glob("*.part"):
            try:
                freed_bytes += stale.stat().st_size
                stale.unlink(missing_ok=True)
            except OSError:
                pass
        return {"removed_scratch_items": removed_dirs, "freed_bytes": freed_bytes}


class LocalAssetRegistry:
    """Tracks local workshop outputs under `<state_dir>/workspace/` for 127.0.0.1 Range preview."""

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = Path(state_dir).expanduser().resolve()
        self.workspace_dir = self.state_dir / "workspace"
        self.outputs_dir = self.workspace_dir / "outputs"
        self.scratch_dir = self.workspace_dir / "scratch"
        self.index_path = self.workspace_dir / "assets_index.json"
        self._lock = threading.RLock()
        for d in (self.workspace_dir, self.outputs_dir, self.scratch_dir):
            d.mkdir(parents=True, exist_ok=True)

    def _load(self) -> dict[str, Any]:
        if not self.index_path.is_file():
            return {"assets": {}}
        try:
            data = json.loads(self.index_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("assets"), dict):
                return data
        except (OSError, ValueError):
            pass
        return {"assets": {}}

    def _save(self, data: dict[str, Any]) -> None:
        tmp = self.index_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.index_path)

    def register(
        self,
        file_path: Path,
        *,
        job_id: str,
        modality: str,
        title: str = "",
        width: int | None = None,
        height: int | None = None,
        duration_sec: float | None = None,
    ) -> dict[str, Any]:
        resolved = file_path.resolve()
        ws_real = self.workspace_dir.resolve()
        if not str(resolved).startswith(str(ws_real)) or not resolved.is_file():
            raise ValueError(f"产物路径不在受控工作区内: {file_path}")
        asset_id = f"la_{secrets.token_hex(8)}"
        mime, _ = mimetypes.guess_type(str(resolved))
        mime = mime or ("video/mp4" if modality == "video" else "image/png")
        entry = {
            "local_asset_id": asset_id,
            "job_id": job_id,
            "modality": modality,
            "title": title or resolved.name,
            "filename": resolved.name,
            "local_path": str(resolved),
            "size_bytes": resolved.stat().st_size,
            "sha256": _sha256_file(resolved),
            "mime_type": mime,
            "width": width,
            "height": height,
            "duration_sec": duration_sec,
            "created_at": _now_iso(),
        }
        with self._lock:
            idx = self._load()
            idx["assets"][asset_id] = entry
            # Keep index bounded to latest 500 entries
            if len(idx["assets"]) > 500:
                oldest = sorted(idx["assets"].items(), key=lambda kv: str(kv[1].get("created_at") or ""))[:-500]
                for k, _ in oldest:
                    idx["assets"].pop(k, None)
            self._save(idx)
        return entry

    def resolve(self, asset_id: str) -> tuple[Path, dict[str, Any]] | None:
        with self._lock:
            idx = self._load()
            entry = (idx.get("assets") or {}).get(str(asset_id or "").strip())
            if not isinstance(entry, dict):
                return None
            p = Path(str(entry.get("local_path") or "")).resolve()
            if not str(p).startswith(str(self.workspace_dir.resolve())) or not p.is_file():
                return None
            return p, entry

    def find_by_sha256(
        self,
        sha256: str,
        *,
        expected_size: int | None = None,
    ) -> tuple[Path, dict[str, Any]] | None:
        want = str(sha256 or "").strip().lower()
        if len(want) != 64:
            return None
        ws_real = str(self.workspace_dir.resolve())
        with self._lock:
            idx = self._load()
            entries = sorted(
                (v for v in (idx.get("assets") or {}).values() if isinstance(v, dict)),
                key=lambda item: str(item.get("created_at") or ""),
                reverse=True,
            )
        # First pass: exact sha256 metadata match
        for entry in entries:
            if str(entry.get("sha256") or "").strip().lower() != want:
                continue
            p = Path(str(entry.get("local_path") or "")).resolve()
            if not str(p).startswith(ws_real) or not p.is_file():
                continue
            try:
                if _sha256_file(p) == want:
                    return p, entry
            except OSError:
                continue
        # Second pass: legacy index entries written before sha256 field existed (filter by size first)
        if expected_size and expected_size > 0:
            for entry in entries:
                if entry.get("sha256"):
                    continue
                if int(entry.get("size_bytes") or 0) != int(expected_size):
                    continue
                p = Path(str(entry.get("local_path") or "")).resolve()
                if not str(p).startswith(ws_real) or not p.is_file():
                    continue
                try:
                    if p.stat().st_size == int(expected_size) and _sha256_file(p) == want:
                        return p, entry
                except OSError:
                    continue
        return None


def _find_host_whisper_cli_and_model() -> tuple[Path, Path] | None:
    """Locate an optional host whisper.cpp binary + GGML model when pack-asr-local is not installed."""
    cli_bin: Path | None = None
    for cand in (
        os.environ.get("ACQUISITION_WHISPER_CLI", "").strip(),
        shutil.which("whisper-cli") or "",
        shutil.which("whisper-cpp") or "",
        "/opt/homebrew/bin/whisper-cli",
        "/usr/local/bin/whisper-cli",
    ):
        if cand and Path(cand).expanduser().is_file():
            cli_bin = Path(cand).expanduser().resolve()
            break
    if cli_bin is None:
        return None
    env_model = os.environ.get("ACQUISITION_WHISPER_MODEL", "").strip()
    if env_model and Path(env_model).expanduser().is_file():
        return cli_bin, Path(env_model).expanduser().resolve()
    search_dirs = [
        Path.home() / ".local" / "share" / "acquisition-space" / "whisper",
        Path.home() / ".cache" / "whisper-cpp",
        Path.home() / ".cache" / "whisper",
        Path("/opt/homebrew/share/whisper-cpp"),
        Path("/usr/local/share/whisper-cpp"),
    ]
    for d in search_dirs:
        if not d.is_dir():
            continue
        for name in ("ggml-small.bin", "ggml-base.bin", "ggml-medium.bin", "ggml-tiny.bin", "ggml-small-q5_1.bin", "ggml-base-q5_1.bin"):
            cand = d / name
            if cand.is_file() and cand.stat().st_size > 1_000_000:
                return cli_bin, cand.resolve()
        for cand in sorted(d.glob("ggml-*.bin")):
            if cand.is_file() and cand.stat().st_size > 1_000_000:
                return cli_bin, cand.resolve()
    return None


def _find_cached_faster_whisper_model() -> Path | None:
    """Locate an already-cached local faster-whisper snapshot without any network access."""
    try:
        import importlib.util

        if importlib.util.find_spec("faster_whisper") is None:
            return None
    except Exception:
        return None
    cache_dirs: list[Path] = []
    if os.environ.get("HF_HOME"):
        cache_dirs.append(Path(os.environ["HF_HOME"]).expanduser() / "hub")
    cache_dirs.append(Path.home() / ".local" / "share" / "acquisition-space" / "hf-cache" / "hub")
    cache_dirs.append(Path.home() / ".cache" / "huggingface" / "hub")
    for cache in cache_dirs:
        if not cache.is_dir():
            continue
        for size in ("small", "base", "medium", "tiny"):
            for snap in sorted(cache.glob(f"models--Systran--faster-whisper-{size}/snapshots/*")):
                if (snap / "model.bin").is_file() and (snap / "config.json").is_file():
                    return snap.resolve()
    return None


def _probe_local_asr_ready(plugin_mgr: PluginManager) -> bool:
    if plugin_mgr.resolve_entry("pack-asr-local", "whisper_cli") and plugin_mgr.resolve_entry("pack-asr-local", "model"):
        return True
    if _find_host_whisper_cli_and_model() is not None:
        return True
    if _find_cached_faster_whisper_model() is not None:
        return True
    return False


def detect_host_capabilities(state_dir: Path, plugin_mgr: PluginManager) -> dict[str, Any]:
    disk_free_gb = None
    try:
        usage = shutil.disk_usage(str(state_dir))
        disk_free_gb = round(usage.free / (1024 ** 3), 2)
    except OSError:
        pass
    plat_key = current_platform_key()
    hw_encoders: list[str] = []
    if plat_key.startswith("macos"):
        hw_encoders.append("h264_videotoolbox")
    return {
        "supports_local_workshop": True,
        "supports_signed_plugins": True,
        "supports_runtime_policy": True,
        "runtime_policy_version": str(get_runtime_policy().get("policy_version") or "default"),
        "skill_runner_protocol": RUNNER_PROTOCOL_VERSION,
        "supported_ops": sorted(ALLOWED_ATOMIC_OPS),
        "timeline_video_engines": list(TIMELINE_VIDEO_ENGINES),
        "timeline_client_preprocess": list(TIMELINE_CLIENT_PREPROCESS_CAPS),
        "asr_local_ready": _probe_local_asr_ready(plugin_mgr),
        "platform_key": plat_key,
        "cpu_cores": os.cpu_count() or 2,
        "ram_gb": _detect_total_ram_gb(),
        "disk_free_gb": disk_free_gb,
        "hw_encoders": hw_encoders,
        "system_browsers": _probe_system_browsers(),
        "installed_packs": plugin_mgr.list_installed(),
        "workspace_outputs_dir": str((state_dir / "workspace" / "outputs").resolve()),
    }


def _normalize_presenter_callouts(
    raw_callouts: list[Any],
    *,
    actual_duration_sec: float,
    planned_duration_sec: float | None = None,
    max_items: int = 5,
) -> list[dict[str, Any]]:
    """Normalize keypoint callouts to fit strictly inside `actual_duration_sec`.

    When upstream callouts were computed against an estimated duration longer than the
    probed media duration (e.g. `len(body)/4.2` vs real audio length), proportionally
    rescale timestamps before clamping so ending summary cards remain visible instead of
    collapsing into invalid `start_sec >= end_sec` windows.
    """
    dur = float(actual_duration_sec or 0.0)
    if not math.isfinite(dur) or dur < 0.8 or not isinstance(raw_callouts, list):
        return []

    parsed: list[dict[str, Any]] = []
    for idx, c in enumerate(raw_callouts[:max_items]):
        if not isinstance(c, dict):
            continue
        lbl = str(c.get("label") or c.get("text") or "").strip()[:24]
        if not lbl:
            continue
        try:
            raw_t0 = float(c.get("start_sec") if c.get("start_sec") is not None else idx * 2.5)
        except (TypeError, ValueError):
            raw_t0 = idx * 2.5
        try:
            raw_t1 = float(c.get("end_sec") if c.get("end_sec") is not None else (raw_t0 + 2.5))
        except (TypeError, ValueError):
            raw_t1 = raw_t0 + 2.5
        if not math.isfinite(raw_t0):
            raw_t0 = idx * 2.5
        raw_t0 = max(0.0, raw_t0)
        if not math.isfinite(raw_t1) or raw_t1 <= raw_t0:
            raw_t1 = raw_t0 + 2.4
        parsed.append({
            "id": str(c.get("id") or f"kp_{idx + 1}"),
            "tag": str(c.get("tag") or "核心要点").strip()[:10],
            "label": lbl,
            "t0": raw_t0,
            "t1": raw_t1,
        })

    if not parsed:
        return []

    safe_end_limit = max(0.5, dur - 0.15) if dur >= 1.5 else max(0.4, dur - 0.05)
    max_end = max(item["t1"] for item in parsed)
    ref_dur = max_end
    if planned_duration_sec is not None:
        try:
            p_val = float(planned_duration_sec)
            if math.isfinite(p_val) and p_val > 0.5:
                ref_dur = max(p_val, max_end)
        except (TypeError, ValueError):
            pass

    scale = 1.0
    if max_end > safe_end_limit and ref_dur > 0.0:
        scale = safe_end_limit / ref_dur

    min_card_dur = min(1.2, max(0.4, safe_end_limit * 0.25))
    min_gap = 0.15
    normalized: list[dict[str, Any]] = []
    prev_end = 0.0

    for item in parsed:
        scaled_t0 = item["t0"] * scale
        scaled_t1 = item["t1"] * scale
        desired_dur = max(min_card_dur, scaled_t1 - scaled_t0)

        floor_t0 = max(0.1, prev_end + min_gap) if prev_end > 0.0 else 0.1
        t0 = max(floor_t0, scaled_t0)
        if t0 + min_card_dur > safe_end_limit:
            t0 = max(floor_t0, safe_end_limit - min_card_dur)
        t1 = min(safe_end_limit, t0 + desired_dur)

        t0_r = round(t0, 2)
        t1_r = round(t1, 2)
        if t1_r <= t0_r or (t1_r - t0_r) < 0.3 or t1_r > dur:
            continue
        normalized.append({
            "id": item["id"],
            "tag": item["tag"],
            "label": item["label"],
            "start_sec": t0_r,
            "end_sec": t1_r,
        })
        prev_end = t1_r

    return normalized


def _load_cjk_font(size: int, plugin_mgr: PluginManager):
    from PIL import ImageFont

    # 1. Prefer isolated pack-fonts-cjk first
    resolved = plugin_mgr.resolve_entry("pack-fonts-cjk", "default_cjk")
    if resolved:
        try:
            return ImageFont.truetype(str(resolved[1]), size=size)
        except OSError:
            pass
    # 1.5 Check hot-configured font paths from database runtime_policy
    for extra_font in get_runtime_policy().get("extra_font_paths") or []:
        try:
            fp = Path(str(extra_font)).expanduser()
            if fp.is_file():
                return ImageFont.truetype(str(fp), size=size)
        except OSError:
            continue
    # 2. Fallback to standard OS CJK fonts (allows zero-download Pillow mode to work immediately)
    for cand in (
        "/System/Library/Fonts/PingFang.ttc",
        "/System/Library/Fonts/Hiragino Sans GB.ttc",
        "/System/Library/Fonts/STHeiti Medium.ttc",
        "/Library/Fonts/Arial Unicode.ttf",
        "C:/Windows/Fonts/msyh.ttc",
        "C:/Windows/Fonts/simhei.ttf",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    ):
        if Path(cand).is_file():
            try:
                return ImageFont.truetype(cand, size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def _wrap_text(draw, text: str, font, max_width: int, max_lines: int = 12) -> list[str]:
    lines: list[str] = []
    for raw_para in str(text or "").split("\n"):
        para = raw_para.strip()
        if not para:
            continue
        cur = ""
        for ch in para:
            cand = cur + ch
            w = draw.textlength(cand, font=font) if hasattr(draw, "textlength") else font.getlength(cand)
            if cur and w > max_width:
                lines.append(cur)
                cur = ch
                if len(lines) >= max_lines:
                    return lines
            else:
                cur = cand
        if cur:
            lines.append(cur)
            if len(lines) >= max_lines:
                return lines
    return lines or [""]


_LANSHU_UNIT_RE = re.compile(r"[A-Za-z]+|\d+(?:\.\d+)?|[^\s]")
_MARKMAP_MEASURE_JS = r"""(() => {
  const mv = document.querySelector('markmap-view');
  const sr = mv && mv.shadowRoot;
  if (!sr) throw new Error('missing markmap-view shadowRoot');
  const svg = sr.querySelector('svg');
  const topG = svg && svg.querySelector(':scope > g');
  if (!topG) throw new Error('missing markmap svg group');
  topG.setAttribute('transform', 'translate(0,0) scale(1)');
  const all = [...topG.querySelectorAll('g[data-node-id]')];
  const nodes = all.filter(n => !(n.getAttribute('data-key') || '').startsWith('edge:'));
  const rectOf = el => {
    const b = el.getBoundingClientRect();
    return { x: +b.x.toFixed(2), y: +b.y.toFixed(2), w: +b.width.toFixed(2), h: +b.height.toFixed(2) };
  };
  const glyphsOf = el => {
    const out = [];
    const w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    let tn;
    while ((tn = w.nextNode())) {
      const s = tn.textContent || '';
      for (let k = 0; k < s.length; k++) {
        const r = document.createRange();
        r.setStart(tn, k);
        r.setEnd(tn, k + 1);
        const b = r.getBoundingClientRect();
        out.push([s[k], +b.x.toFixed(1), +b.y.toFixed(1), +b.width.toFixed(1), +b.height.toFixed(1)]);
      }
    }
    return out;
  };
  const out = nodes.map(n => {
    const textEl = n.querySelector('text');
    const rects = [...n.querySelectorAll(':scope > rect')];
    const trAttr = n.getAttribute('transform') || '';
    const tr = trAttr.match(/matrix\(1 0 0 1 ([\d.-]+) ([\d.-]+)\)/);
    const glyphs = textEl ? glyphsOf(textEl) : [];
    const joined = glyphs.map(g => g[0]).join('');
    const txt = textEl ? (textEl.textContent || '') : '';
    if (joined !== txt) {
      throw new Error('glyph text mismatch: ' + JSON.stringify(joined) + ' vs ' + JSON.stringify(txt));
    }
    return {
      id: n.getAttribute('data-node-id'),
      text: txt,
      anchor: tr ? { x: parseFloat(tr[1]), y: parseFloat(tr[2]) } : null,
      textRect: textEl ? rectOf(textEl) : { x: 0, y: 0, w: 0, h: 0 },
      cardRect: rects.length ? rectOf(rects[0]) : (textEl ? rectOf(textEl) : { x: 0, y: 0, w: 0, h: 0 }),
      toggleRect: rects.length > 1 ? rectOf(rects[1]) : null,
      cardStyle: rects.length ? (rects[0].getAttribute('style') || '') : '',
      font: textEl && textEl.querySelector('tspan') ? (textEl.querySelector('tspan').style.fontSize || null) : null,
      glyphs,
    };
  });
  return { nodes: out };
})()"""


def _lanshu_words_at(text: str, start: float, end: float) -> list[list[Any]]:
    units = _LANSHU_UNIT_RE.findall(str(text or ""))
    if not units:
        return []
    weights = [
        0.28 if not unit[0].isalnum() else min(4.0, max(1.0, len(unit) * 0.65))
        for unit in units
    ]
    total = sum(weights) or 1.0
    words: list[list[Any]] = []
    elapsed = 0.0
    for unit, weight in zip(units, weights):
        words.append([unit, round(start + (end - start) * elapsed / total, 4)])
        elapsed += weight
    return words


def _lanshu_align_line_words(text: str, start: float, end: float, whisper_words: list[list[Any]] | None) -> list[list[Any]]:
    """Map word timestamps onto text units inside [start, end], falling back to weighted interpolation."""
    if not whisper_words:
        return _lanshu_words_at(text, start, end)
    in_win = [w for w in whisper_words if start - 0.18 <= float(w[0]) < end + 0.12]
    if len(in_win) < 2:
        return _lanshu_words_at(text, start, end)
    units = _LANSHU_UNIT_RE.findall(str(text or ""))
    if not units:
        return _lanshu_words_at(text, start, end)
    char_times: list[float] = []
    for w_start, w_end, w_text in in_win:
        clean = re.sub(r"\s+", "", str(w_text or ""))
        if not clean:
            continue
        ws = max(start, min(end - 0.01, float(w_start)))
        we = max(ws, min(end, float(w_end)))
        for idx, _ in enumerate(clean):
            char_times.append(ws + (we - ws) * (idx / max(1, len(clean))))
    if len(char_times) < max(2, len(units) // 3):
        return _lanshu_words_at(text, start, end)
    mapped: list[list[Any]] = []
    n_chars = len(char_times)
    n_units = len(units)
    for idx, unit in enumerate(units):
        pos = min(n_chars - 1, int(idx * n_chars / max(1, n_units)))
        t = max(start, min(end - 0.005, char_times[pos]))
        if mapped and t < mapped[-1][1]:
            t = mapped[-1][1]
        mapped.append([unit, round(t, 4)])
    return mapped


def _parse_whisper_ts_str(raw: str) -> float | None:
    m = re.match(r"^\s*(\d+):(\d+):(\d+)[,.](\d+)\s*$", str(raw or ""))
    if not m:
        return None
    hh, mm, ss, ms = int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4).ljust(3, "0")[:3])
    return hh * 3600.0 + mm * 60.0 + ss + ms / 1000.0


def _parse_whisper_cpp_json(data: dict[str, Any]) -> list[list[Any]]:
    """Parse whisper.cpp `-ojf` (full token timestamps) or `-oj` JSON into `[[start_s, end_s, text], ...]`."""
    out: list[list[Any]] = []
    items = data.get("transcription") or []
    if not isinstance(items, list):
        return out
    special_re = re.compile(r"^\[_[A-Z0-9_]+_?\]$|^\[.*\]$")
    for seg in items:
        if not isinstance(seg, dict):
            continue
        tokens = seg.get("tokens")
        if isinstance(tokens, list) and tokens:
            for tok in tokens:
                if not isinstance(tok, dict):
                    continue
                txt = str(tok.get("text") or "").strip()
                if not txt or special_re.match(txt):
                    continue
                offs = tok.get("offsets") if isinstance(tok.get("offsets"), dict) else {}
                ts = tok.get("timestamps") if isinstance(tok.get("timestamps"), dict) else {}
                st = (float(offs["from"]) / 1000.0) if isinstance(offs.get("from"), (int, float)) else _parse_whisper_ts_str(ts.get("from"))
                ed = (float(offs["to"]) / 1000.0) if isinstance(offs.get("to"), (int, float)) else _parse_whisper_ts_str(ts.get("to"))
                if st is None:
                    continue
                if ed is None or ed <= st:
                    ed = st + 0.08
                out.append([round(st, 4), round(ed, 4), txt])
            continue
        txt = str(seg.get("text") or "").strip()
        if not txt:
            continue
        offs = seg.get("offsets") if isinstance(seg.get("offsets"), dict) else {}
        ts = seg.get("timestamps") if isinstance(seg.get("timestamps"), dict) else {}
        st = (float(offs["from"]) / 1000.0) if isinstance(offs.get("from"), (int, float)) else _parse_whisper_ts_str(ts.get("from"))
        ed = (float(offs["to"]) / 1000.0) if isinstance(offs.get("to"), (int, float)) else _parse_whisper_ts_str(ts.get("to"))
        if st is None:
            continue
        if ed is None or ed <= st:
            ed = st + 0.25
        units = _LANSHU_UNIT_RE.findall(txt)
        if len(units) <= 1:
            out.append([round(st, 4), round(ed, 4), txt])
        else:
            step = (ed - st) / len(units)
            for idx, u in enumerate(units):
                out.append([round(st + idx * step, 4), round(st + (idx + 1) * step, 4), u])
    out.sort(key=lambda item: (float(item[0]), float(item[1])))
    return out


def _synthesize_lanshu_sound_bed(path: Path, story: dict[str, Any], options: dict[str, Any], style: str = "editorial") -> Path:
    """Pure-Python stdlib port of `scripts/lanshu_runtime.py:sound_bed` (zero numpy)."""
    rate = 22050
    duration = max(0.5, float(story.get("duration") or 5.0))
    total_samples = max(1, math.ceil(rate * duration))
    buf = [0.0] * total_samples

    if options.get("music", True):
        chords = {
            "signal": ((130.81, 196.0, 246.94), (110.0, 164.81, 220.0), (146.83, 220.0, 261.63), (98.0, 146.83, 196.0)),
            "comic": ((174.61, 220.0, 261.63), (196.0, 246.94, 293.66), (164.81, 196.0, 246.94), (146.83, 196.0, 220.0)),
        }.get(style, ((130.81, 164.81, 196.0), (110.0, 130.81, 164.81), (146.83, 174.61, 220.0), (98.0, 123.47, 146.83)))
        bar_sec = 2.8
        tau = math.tau
        sin = math.sin
        exp = math.exp
        n_chords = len(chords)
        for idx in range(total_samples):
            t = idx / rate
            chord = chords[int(t // bar_sec) % n_chords]
            phase = t % bar_sec
            env = min(1.0, phase / 0.32, (bar_sec - phase) / 0.45, t / 0.2, (duration - t) / 0.5)
            pad = (
                0.55 * sin(tau * chord[0] * t)
                + 0.30 * sin(tau * chord[1] * t)
                + 0.22 * sin(tau * chord[2] * t)
            )
            pluck = exp(-7.5 * phase) * 0.45 * sin(tau * (chord[2] * 2.0) * t)
            buf[idx] += 210.0 * env * (pad + pluck)

    rng = random.Random(42)

    def add_tone(at_sec: float, freq: float, dur_sec: float, amp: float, *, sweep: float = 1.0, noise: float = 0.0) -> None:
        start_i = max(0, min(total_samples - 1, round(rate * at_sec)))
        n = min(round(rate * dur_sec), total_samples - start_i)
        denom = max(0.01, dur_sec)
        decay = max(0.02, dur_sec * 0.32)
        for off in range(n):
            t = off / rate
            env = min(1.0, t / 0.008) * math.exp(-t / decay)
            f_now = freq * (1.0 + (sweep - 1.0) * (t / denom))
            sig = math.sin(math.tau * f_now * t)
            if noise > 0:
                sig = (1.0 - noise) * sig + noise * (rng.random() * 2.0 - 1.0)
            buf[start_i + off] += amp * env * sig

    for ch in (story.get("chapters") or [])[1:]:
        at = float(ch.get("start", 0.0))
        if style in ("notebook", "paper", "drafting"):
            add_tone(at, 920.0, 0.14, 520.0, sweep=0.65, noise=0.65)
        elif style == "casefile":
            add_tone(at, 130.0, 0.14, 1150.0, sweep=0.55, noise=0.25)
        else:
            add_tone(at, 523.25, 0.22, 680.0, sweep=1.12)

    tone_map = {
        "hero": 392.0, "compare": 466.0, "bars": 523.0, "number": 587.0,
        "formula": 494.0, "steps": 523.0, "receipt": 440.0, "warning": 246.0,
        "chalk": 620.0, "journey": 554.0, "dialogue": 440.0, "summary": 659.0,
    }
    for line in story.get("lines") or []:
        visual = line.get("visual") or {}
        layout = visual.get("layout") or visual.get("kind") or "chalk"
        cue_at = visual.get("cue_at")
        if not isinstance(cue_at, (int, float)) or not math.isfinite(cue_at):
            cue_at = line.get("start", 0.0)
        at = max(float(line.get("start", 0.0)), min(float(cue_at), float(line.get("end", 0.0))))
        hz = tone_map.get(layout, 440.0)
        if style == "chalkboard":
            add_tone(at, 1180.0, 0.08, 620.0, sweep=0.8, noise=0.55)
            add_tone(at + 0.07, 940.0, 0.07, 460.0, sweep=0.9, noise=0.6)
        elif style == "casefile":
            add_tone(at, 1450.0, 0.045, 720.0, noise=0.5)
            if layout in ("warning", "compare", "summary"):
                add_tone(at + 0.05, 115.0, 0.14, 1250.0, sweep=0.5, noise=0.2)
        elif style == "notebook":
            add_tone(at, 860.0, 0.11, 520.0, sweep=1.1, noise=0.45)
        elif style == "comic":
            add_tone(at, hz * 1.15, 0.15, 980.0, sweep=1.35 if layout != "warning" else 0.65)
        elif style in ("signal", "reasoning"):
            add_tone(at, hz * 1.25, 0.12, 740.0, sweep=1.08)
        else:
            add_tone(at, hz, 0.16, 780.0, sweep=1.04)

    return _write_pcm16_mono_wav(path, buf, rate)


def _write_pcm16_mono_wav(path: Path, buf: list[float], sample_rate: int) -> Path:
    """Write a standard 16-bit PCM mono WAV file using only `struct` (works on old frozen binaries without `wave`/`array`)."""
    rate = max(1, int(sample_rate))
    total = len(buf)
    data_size = total * 2
    riff_size = 36 + data_size
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        riff_size,
        b"WAVE",
        b"fmt ",
        16,
        1,          # PCM
        1,          # mono
        rate,
        rate * 2,   # byte rate
        2,          # block align
        16,         # bits per sample
        b"data",
        data_size,
    )
    chunk_size = 65536
    with path.open("wb") as fh:
        fh.write(header)
        for offset in range(0, total, chunk_size):
            slice_ints = [max(-32767, min(32767, round(v))) for v in buf[offset : offset + chunk_size]]
            fh.write(struct.pack(f"<{len(slice_ints)}h", *slice_ints))
    return path


def _read_wav_duration_sec(audio_path: Path) -> float:
    """Read WAV duration in seconds with pure-struct RIFF fallback when stdlib `wave` is absent."""
    try:
        import wave as _wave

        with _wave.open(str(audio_path), "rb") as wf:
            if wf.getframerate() > 0:
                return round(wf.getnframes() / wf.getframerate(), 2)
    except Exception:
        pass
    try:
        with audio_path.open("rb") as fh:
            head = fh.read(12)
            if len(head) < 12 or head[:4] != b"RIFF" or head[8:12] != b"WAVE":
                return 0.0
            byte_rate = 0
            data_bytes = 0
            while True:
                chunk_hdr = fh.read(8)
                if len(chunk_hdr) < 8:
                    break
                cid, csize = struct.unpack("<4sI", chunk_hdr)
                if cid == b"fmt " and csize >= 16:
                    fmt = fh.read(csize)
                    if len(fmt) >= 12:
                        _, _, _, byte_rate = struct.unpack("<HHII", fmt[:12])
                elif cid == b"data":
                    data_bytes = csize
                    break
                else:
                    fh.seek(csize + (csize & 1), os.SEEK_CUR)
            if byte_rate > 0 and data_bytes > 0:
                return round(data_bytes / byte_rate, 2)
    except Exception:
        pass
    return 0.0


def _synthesize_markmap_audio_bed(
    out_wav: Path,
    timeline: dict[str, Any],
    duration: float,
    *,
    use_sfx: bool,
    use_bgm: bool,
    sfx_gain: float = 1.0,
    bgm_gain: float = 1.0,
) -> Path | None:
    """Zero-numpy pure-Python optional SFX + warm pad synthesizer for Markmap when explicitly enabled."""
    if not use_sfx and not use_bgm:
        return None
    rate = 24000
    total_samples = max(1, math.ceil(rate * max(0.5, duration)))
    buf = [0.0] * total_samples
    rng = random.Random(2026)

    if use_bgm:
        chords = (
            (130.81, 164.81, 196.0),
            (110.0, 130.81, 164.81),
            (146.83, 174.61, 220.0),
            (98.0, 123.47, 146.83),
        )
        bar_sec = 2.92
        amp_bgm = 260.0 * max(0.0, float(bgm_gain))
        for idx in range(total_samples):
            t = idx / rate
            chord = chords[int(t // bar_sec) % len(chords)]
            phase = t % bar_sec
            env = min(1.0, phase / 0.3, (bar_sec - phase) / 0.4, t / 0.25, (duration - t) / 0.6)
            pad = (
                0.55 * math.sin(math.tau * chord[0] * t)
                + 0.30 * math.sin(math.tau * chord[1] * t)
                + 0.20 * math.sin(math.tau * chord[2] * t)
            )
            buf[idx] += amp_bgm * env * pad

    if use_sfx:
        amp_sfx = 950.0 * max(0.0, float(sfx_gain))
        for st in timeline.get("strokes") or []:
            if not isinstance(st, dict):
                continue
            t0 = float(st.get("t0") or 0.0)
            t1 = float(st.get("t1") or (t0 + 0.45))
            dur = max(0.08, min(1.6, t1 - t0))
            kind = str(st.get("kind") or "")
            start_i = max(0, min(total_samples - 1, round(rate * t0)))
            n = min(round(rate * dur), total_samples - start_i)
            if kind == "sticky":
                n_pop = min(round(rate * 0.095), total_samples - start_i)
                for off in range(n_pop):
                    t = off / rate
                    freq = 215.0 * math.exp(-t * 24.0) + 92.0
                    env = min(1.0, t / 0.004) * math.exp(-t * 36.0)
                    buf[start_i + off] += amp_sfx * 1.4 * env * math.sin(math.tau * freq * t)
            else:
                freq_base = 1120.0 if kind == "highlight" else 1850.0
                for off in range(n):
                    t = off / rate
                    env = min(1.0, t / 0.015, max(0.0, (dur - t) / 0.03))
                    grain = 0.72 + 0.28 * abs(math.sin(math.tau * 11.0 * t))
                    sig = 0.55 * (rng.random() * 2.0 - 1.0) + 0.45 * math.sin(math.tau * freq_base * t)
                    buf[start_i + off] += amp_sfx * 0.55 * env * grain * sig

    return _write_pcm16_mono_wav(out_wav, buf, rate)


def _mm_strip_inline_md(text: str) -> str:
    s = str(text or "").strip()
    s = re.sub(r"`([^`]+)`", r"\1", s)
    s = re.sub(r"\*\*([^*]+)\*\*", r"\1", s)
    s = re.sub(r"\*([^*]+)\*", r"\1", s)
    s = re.sub(r"__([^_]+)__", r"\1", s)
    return re.sub(r"\s+", " ", s).strip()


def _parse_markmap_outline_md(md_text: str) -> list[dict[str, Any]]:
    """Exact pure-Python port of `measure.mjs` outline tree parser."""
    lines = str(md_text or "").splitlines()
    has_fm = any(ln.strip() == "---" for ln in lines[:6])
    in_fm = False
    fm_done = not has_fm
    outline: list[dict[str, Any]] = []
    last_heading_depth = 0
    for raw in lines:
        if not fm_done and raw.strip() == "---":
            in_fm = not in_fm
            if not in_fm:
                fm_done = True
            continue
        if in_fm or not fm_done:
            continue
        m_h = re.match(r"^(#{1,6})\s+(.*)$", raw)
        if m_h:
            last_heading_depth = len(m_h.group(1)) - 1
            outline.append({"raw": m_h.group(2).strip(), "depth": last_heading_depth})
            continue
        m_l = re.match(r"^(\s*)[-*]\s+(.*)$", raw)
        if m_l:
            indent = len(m_l.group(1).replace("\t", "  ")) // 2
            outline.append({"raw": m_l.group(2).strip(), "depth": last_heading_depth + 1 + indent})
    stack: list[dict[str, Any]] = []
    for i, item in enumerate(outline):
        item["i"] = i
        while stack and stack[-1]["depth"] >= item["depth"]:
            stack.pop()
        item["parent"] = stack[-1]["i"] if stack else -1
        stack.append(item)
    return outline


def _mm_pick_kw(node_text: str) -> str | None:
    txt = str(node_text or "").strip()
    if len(txt) <= 4:
        return None
    m_num = re.search(r"\d+(?:\.\d+)?\s*(?:万|亿|元|块|天|年|岁|倍|%|成|层|步|项|种|条)", txt)
    if m_num and 2 <= len(m_num.group(0)) <= 7:
        return m_num.group(0)
    m_q = re.search(r'[“"「]([^”"」]{2,6})[”"」]', txt)
    if m_q:
        return m_q.group(1)
    for sep in ("：", ":", "≠", "="):
        if sep in txt:
            tail = txt.split(sep, 1)[1].strip()
            if 2 <= len(tail) <= 6:
                return tail
    clean_chunks = [c for c in re.split(r"[，,。！？!?\s：:、/（）()\"“”]+", txt) if 2 <= len(c) <= 6]
    if clean_chunks:
        return clean_chunks[-1]
    return txt[:4]


def _mm_subtree_indices(nodes: list[dict[str, Any]], root_idx: int) -> list[int]:
    out: list[int] = []
    stack = [root_idx]
    seen: set[int] = set()
    while stack:
        cur = stack.pop(0)
        if cur in seen or not (0 <= cur < len(nodes)):
            continue
        seen.add(cur)
        out.append(cur)
        for ch in nodes[cur].get("children") or []:
            stack.append(int(ch))
    return sorted(out)


def _mm_anchor_seconds(at: dict[str, Any], timing: dict[str, Any]) -> float:
    if "t" in at and at["t"] is not None:
        return float(at["t"])
    if "endMinus" in at and at["endMinus"] is not None:
        return max(0.0, float(timing.get("total") or 6.0) - float(at["endMinus"]))
    sents = timing.get("sentences") or []
    if not sents:
        return 0.0
    s_idx = max(0, min(len(sents) - 1, int(at.get("s") or 0)))
    clauses = sents[s_idx].get("clauses") or []
    if not clauses:
        return float(sents[s_idx].get("start") or 0.0)
    c_idx = max(0, min(len(clauses) - 1, int(at.get("c") or 0)))
    cl = clauses[c_idx]
    frac = float(at.get("frac") or 0.0)
    off = float(at.get("off") or 0.0)
    return max(0.0, float(cl.get("start") or 0.0) + frac * (float(cl.get("end") or 0.0) - float(cl.get("start") or 0.0)) + off)


def _mm_estimate_stroke_dur(stroke: dict[str, Any]) -> float:
    if stroke.get("dur") is not None:
        return float(stroke["dur"])
    kind = stroke.get("kind", "")
    txt = str(stroke.get("text") or "")
    if kind == "sticky":
        return 0.16 + max(0.5, min(1.8, 0.18 + 0.28 * len(txt)))
    if kind == "brace":
        return 0.95 + (max(0.4, min(1.4, 0.18 + 0.28 * len(txt))) if txt else 0.0)
    if kind == "label":
        return max(0.6, min(1.6, 0.25 + 0.28 * len(txt)))
    if kind == "circle":
        return 0.95 if stroke.get("kw") else 1.25
    if kind in ("underline", "strike", "arrow"):
        return 0.85
    if kind == "highlight":
        return 0.6
    if kind in ("mark", "num"):
        return 0.65
    return 0.9


def _mm_flatten_timing_clauses(timing: dict[str, Any]) -> list[dict[str, Any]]:
    clauses: list[dict[str, Any]] = []
    for s_idx, sent in enumerate(timing.get("sentences") or []):
        raw_cls = sent.get("clauses") or []
        if not raw_cls and sent.get("text"):
            raw_cls = [{
                "text": sent.get("text") or "",
                "start": float(sent.get("start") or 0.0),
                "end": float(sent.get("end") or 0.5),
            }]
        for c_idx, cl in enumerate(raw_cls):
            txt = str(cl.get("text") or "").strip()
            st = float(cl.get("start") or 0.0)
            ed = float(cl.get("end") or (st + 0.4))
            if ed <= st:
                ed = st + 0.25
            clauses.append({"s": s_idx, "c": c_idx, "start": st, "end": ed, "dur": ed - st, "text": txt})
    clauses.sort(key=lambda x: (x["start"], x["end"]))
    return clauses


def _mm_cjk_ngrams(text: str) -> tuple[set[str], set[str], set[str]]:
    clean = re.sub(r"[\s，,。！？!?;；：:、/（）()\"“”'‘’\-—·•\[\]【】《》]+", "", str(text or "")).lower()
    nums = set(re.findall(r"\d+(?:\.\d+)?", clean))
    chars = set(clean)
    bigrams = {clean[i : i + 2] for i in range(len(clean) - 1)} if len(clean) >= 2 else set()
    return chars, bigrams, nums


def _mm_text_overlap_score(clause_text: str, target_text: str) -> float:
    if not clause_text or not target_text:
        return 0.0
    c_ch, c_bi, c_num = _mm_cjk_ngrams(clause_text)
    t_ch, t_bi, t_num = _mm_cjk_ngrams(target_text)
    if not c_ch or not t_ch:
        return 0.0
    score = 0.0
    if c_num and t_num:
        score += 4.0 * len(c_num & t_num)
    if c_bi and t_bi:
        score += 2.6 * len(c_bi & t_bi)
    score += 0.35 * len(c_ch & t_ch)
    return score / max(1.0, math.sqrt(len(t_ch) / 8.0))


def _mm_align_groups_to_clauses(
    group_texts: list[str],
    group_weights: list[float],
    clauses: list[dict[str, Any]],
    window_start: float,
    window_end: float,
) -> list[tuple[float, float, list[dict[str, Any]]]]:
    k = len(group_texts)
    if k == 0:
        return []
    win_span = max(0.8, window_end - window_start)
    win_clauses = [cl for cl in clauses if cl["end"] > window_start + 0.05 and cl["start"] < window_end - 0.05]
    m = len(win_clauses)
    if m < k:
        w_sum = sum(max(1.0, w) for w in group_weights) or float(k)
        out: list[tuple[float, float, list[dict[str, Any]]]] = []
        cur = window_start
        for i in range(k):
            seg = win_span * (max(1.0, group_weights[i]) / w_sum)
            nxt = window_end if i == k - 1 else min(window_end, cur + seg)
            seg_cls = [cl for cl in win_clauses if cl["start"] >= cur - 0.05 and cl["start"] < nxt]
            out.append((cur, nxt, seg_cls))
            cur = nxt
        return out

    w_sum = sum(max(1.0, w) for w in group_weights) or float(k)
    expected_centers: list[float] = []
    acc = 0.0
    for w in group_weights:
        ww = max(1.0, w)
        expected_centers.append((acc + ww * 0.5) / w_sum)
        acc += ww
    scores: list[list[float]] = []
    for g in range(k):
        row = []
        for j, cl in enumerate(win_clauses):
            pos_frac = (j + 0.5) / m
            prior = max(0.0, 1.0 - abs(pos_frac - expected_centers[g]) * 1.4) * 0.9
            row.append(_mm_text_overlap_score(cl["text"], group_texts[g]) + prior)
        scores.append(row)

    neg_inf = -1e18
    dp = [[neg_inf] * (m + 1) for _ in range(k + 1)]
    parent = [[0] * (m + 1) for _ in range(k + 1)]
    dp[0][0] = 0.0
    prefix = [[0.0] * (m + 1) for _ in range(k)]
    for g in range(k):
        for j in range(m):
            prefix[g][j + 1] = prefix[g][j] + scores[g][j]
    for g in range(1, k + 1):
        for end_j in range(g, m - (k - g) + 1):
            best_val = neg_inf
            best_prev = g - 1
            for start_j in range(g - 1, end_j):
                val = dp[g - 1][start_j] + (prefix[g - 1][end_j] - prefix[g - 1][start_j])
                if val > best_val:
                    best_val = val
                    best_prev = start_j
            dp[g][end_j] = best_val
            parent[g][end_j] = best_prev
    bounds: list[tuple[int, int]] = []
    cur_end = m
    for g in range(k, 0, -1):
        st_j = parent[g][cur_end]
        bounds.append((st_j, cur_end))
        cur_end = st_j
    bounds.reverse()

    aligned: list[tuple[float, float, list[dict[str, Any]]]] = []
    for g, (a, b) in enumerate(bounds):
        seg_cls = win_clauses[a:b]
        t_start = window_start if g == 0 else max(window_start, seg_cls[0]["start"] - 0.18)
        t_end = window_end if g == k - 1 else min(window_end, win_clauses[b]["start"] - 0.18 if b < m else window_end)
        if t_end <= t_start + 0.6:
            t_end = min(window_end, t_start + 0.6)
        aligned.append((t_start, t_end, seg_cls))
    return aligned


def _mm_short_semantic_tag(text: str, *, fallback: str = "重点", max_len: int = 6) -> str:
    s = _mm_strip_inline_md(text)
    s = re.sub(r"^[一二三四五六七八九十\d]+[、.．:：\s]+", "", s).strip()
    if not s:
        return fallback
    for sep in ("：", ":", "，", ",", "；", ";", "、", "—", " "):
        if sep in s:
            parts = [p.strip() for p in s.split(sep) if 2 <= len(p.strip()) <= max_len]
            if parts:
                return parts[0][:max_len]
    if 2 <= len(s) <= max_len:
        return s
    return s[:max_len]


def _mm_pick_contextual_sticky(node_text: str, clause_text: str, is_last_chapter: bool) -> str:
    for src in (node_text, clause_text):
        m_num = re.search(r"\d+(?:\.\d+)?\s*(?:万|亿|元|块|天|年|岁|倍|%|成|层|步|项|种)", str(src or ""))
        if m_num:
            phrase = _mm_short_semantic_tag(str(src), fallback=m_num.group(0), max_len=6)
            if len(phrase) >= 2:
                return phrase
    tag = _mm_short_semantic_tag(node_text, fallback="", max_len=6)
    if len(tag) >= 2:
        return tag
    return _mm_short_semantic_tag(clause_text, fallback="核心结论" if is_last_chapter else "记住这句", max_len=6)


def _mm_downgrade_to_internal_stroke(
    st: dict[str, Any],
    nodes: list[dict[str, Any]],
    *,
    prefer: str = "underline",
) -> dict[str, Any]:
    """Downgrade an outer/floating annotation stroke to a card-internal highlight or underline."""
    n_nodes = len(nodes)
    targets = st.get("targets") if isinstance(st.get("targets"), list) else []
    nid = int(targets[0]) if targets else int(st.get("to") or st.get("from") or 0)
    nid = max(0, min(n_nodes - 1, nid)) if n_nodes > 0 else 0
    ntxt = str(nodes[nid].get("text") or "") if 0 <= nid < n_nodes else ""
    kw = _mm_pick_kw(ntxt)
    out: dict[str, Any] = {
        "kind": prefer if prefer in ("highlight", "underline") else "underline",
        "targets": [nid],
        "at": dict(st.get("at") or {"t": 0.5}),
        "seed": int(st.get("seed") or 101),
        "_t0": float(st.get("_t0", 0.5)),
    }
    if kw and kw in ntxt:
        out["kw"] = kw
    return out


def _mm_sanitize_and_solve_storyboard(
    raw_sb: dict[str, Any],
    layout: dict[str, Any],
    timing: dict[str, Any],
    *,
    owner_persona: dict[str, Any] | None = None,
    large_captions: bool = False,
    markmap_style: str = "clean",
    badge_enabled: bool | None = None,
) -> dict[str, Any]:
    nodes = layout.get("nodes") or []
    n_nodes = len(nodes)
    total = float(timing.get("total") or 6.0)

    raw_shots = raw_sb.get("shots") if isinstance(raw_sb.get("shots"), list) else []
    shots: list[dict[str, Any]] = []
    for idx, sh in enumerate(raw_shots):
        if not isinstance(sh, dict):
            continue
        fit = sh.get("fit")
        if fit != "all":
            if not isinstance(fit, list):
                continue
            valid_fit = sorted({int(x) for x in fit if isinstance(x, int) and 0 <= x < n_nodes})
            if not valid_fit:
                continue
            fit = valid_fit
        at = sh.get("at") if isinstance(sh.get("at"), dict) else {"t": 0.0}
        t_val = 0.0 if idx == 0 else _mm_anchor_seconds(at, timing)
        dur = 0.0 if idx == 0 else max(0.45, min(1.4, float(sh.get("dur") or 0.95)))
        shots.append({"at": {"t": round(t_val, 3)}, "fit": fit, "dur": round(dur, 2), "_t": t_val})

    if not shots:
        shots = [{"at": {"t": 0.0}, "fit": "all", "dur": 0.0, "_t": 0.0}]
    else:
        shots[0]["at"] = {"t": 0.0}
        shots[0]["dur"] = 0.0
        shots[0]["_t"] = 0.0
    dedup_shots = [shots[0]]
    for sh in sorted(shots[1:], key=lambda x: x["_t"]):
        if sh["_t"] >= dedup_shots[-1]["_t"] + 1.15 and sh["_t"] < total - 0.35:
            dedup_shots.append(sh)
    if total >= 4.5 and dedup_shots[-1]["fit"] != "all":
        end_t = max(dedup_shots[-1]["_t"] + 1.1, total - 1.35)
        if end_t < total - 0.25:
            dedup_shots.append({"at": {"t": round(end_t, 3)}, "fit": "all", "dur": 1.05, "_t": end_t})
    shots = dedup_shots

    valid_kinds = {"circle", "underline", "highlight", "mark", "num", "label", "brace", "arrow", "strike", "sticky"}
    kw_kinds = {"circle", "underline", "highlight", "strike"}
    raw_strokes = raw_sb.get("strokes") if isinstance(raw_sb.get("strokes"), list) else []
    cleaned_strokes: list[dict[str, Any]] = []
    for idx, st in enumerate(raw_strokes):
        if not isinstance(st, dict):
            continue
        kind = str(st.get("kind") or "").strip()
        if kind not in valid_kinds:
            continue
        item = dict(st)
        if kind == "arrow":
            fr, to = item.get("from"), item.get("to")
            if not (isinstance(fr, int) and isinstance(to, int) and 0 < fr < n_nodes and 0 < to < n_nodes and fr != to):
                continue
            item.pop("targets", None)
            item.pop("kw", None)
        else:
            targets = item.get("targets")
            if not isinstance(targets, list):
                continue
            valid_t = [int(x) for x in targets if isinstance(x, int) and 0 <= x < n_nodes]
            if not valid_t:
                continue
            item["targets"] = valid_t if kind == "brace" else [valid_t[0]]
            if kind in kw_kinds and item.get("kw"):
                kw_str = str(item["kw"]).strip()
                node_txt = str(nodes[item["targets"][0]].get("text") or "")
                if len(item["targets"]) == 1 and kw_str and kw_str in node_txt:
                    item["kw"] = kw_str
                else:
                    item.pop("kw", None)
            else:
                item.pop("kw", None)
        if kind == "mark":
            if item.get("shape") not in ("cross", "check", "star"):
                item["shape"] = "check"
        elif kind == "num":
            item["digit"] = str(item.get("digit") or "1")[:2]
        elif kind in ("label", "sticky"):
            txt = _mm_strip_inline_md(item.get("text") or "")[:14]
            if not txt:
                continue
            item["text"] = txt
        elif kind == "brace" and item.get("text"):
            item["text"] = _mm_strip_inline_md(item.get("text") or "")[:8]

        at = item.get("at") if isinstance(item.get("at"), dict) else {"t": 0.5}
        t0 = _mm_anchor_seconds(at, timing)
        item["at"] = {"t": round(t0, 3)}
        item["seed"] = int(item.get("seed") or (101 + idx * 7))
        item["_t0"] = t0
        cleaned_strokes.append(item)

    # Clean Whiteboard style enforcement (parity with scripts/markmap_runtime.py:
    # 100% card-internal highlight/underline/circle/strike, zero floating sticky/label/brace clutter)
    if str(markmap_style or "").strip().lower() == "clean":
        outer_kinds = {"sticky", "label", "brace", "num", "mark"}
        max_circles = max(2, int(round(total / 14.0)))
        circles_kept = 0
        clean_strokes: list[dict[str, Any]] = []
        for idx_c, st in enumerate(cleaned_strokes):
            kind = st["kind"]
            if kind in outer_kinds or kind == "arrow":
                pref = "highlight" if (idx_c % 2 == 0) else "underline"
                if kind == "arrow":
                    nid = int(st.get("to") or st.get("from") or 0)
                    st = {**st, "targets": [nid]}
                clean_strokes.append(_mm_downgrade_to_internal_stroke(st, nodes, prefer=pref))
            elif kind == "circle":
                if circles_kept < max_circles:
                    circles_kept += 1
                    clean_strokes.append(st)
                else:
                    clean_strokes.append(_mm_downgrade_to_internal_stroke(st, nodes, prefer="underline"))
            else:
                if kind in ("highlight", "underline") and not st.get("kw") and st.get("targets"):
                    nid = int(st["targets"][0])
                    ntxt = str(nodes[nid].get("text") or "") if 0 <= nid < n_nodes else ""
                    kw_auto = _mm_pick_kw(ntxt)
                    if kw_auto and kw_auto in ntxt:
                        st = {**st, "kw": kw_auto}
                clean_strokes.append(st)
        cleaned_strokes = clean_strokes

    cleaned_strokes.sort(key=lambda x: x["_t0"])
    final_strokes: list[dict[str, Any]] = []
    prev_end = 0.0
    for st in cleaned_strokes:
        t0 = max(st["_t0"], prev_end + 0.08)
        shot_idx = 0
        for si, sh in enumerate(shots):
            if sh["_t"] <= t0:
                shot_idx = si
        next_shot_t = shots[shot_idx + 1]["_t"] if shot_idx + 1 < len(shots) else (total + 0.85)
        avail = next_shot_t - t0 - 0.12
        est_dur = _mm_estimate_stroke_dur(st)
        if avail < 0.38:
            continue
        safe_dur = round(min(est_dur, max(0.32, avail - 0.05)), 2)
        st["at"] = {"t": round(t0, 3)}
        st["dur"] = safe_dur
        prev_end = t0 + safe_dur
        st.pop("_t0", None)
        final_strokes.append(st)

    badge: dict[str, Any] | bool = False
    should_show_badge = (badge_enabled is not False)
    if should_show_badge and isinstance(owner_persona, dict):
        p_name = str(owner_persona.get("name") or "").strip()
        p_role = str(owner_persona.get("industry") or owner_persona.get("role") or "").strip()
        p_org = str(owner_persona.get("org") or "").strip()
        p_lic = str(owner_persona.get("license_no") or "").strip()
        if p_name or p_lic:
            badge = {
                "enabled": True,
                "name": p_name[:12],
                "role": p_role[:16],
                "org": p_org[:28],
                "license_no": p_lic[:36],
                "pos": "bottom-left",
                "left": 40,
                "bottom": 34,
            }

    sub_size = 48 if large_captions else 42
    return {
        "subtitles": {"enabled": True, "size": sub_size, "bottom": 34},
        "badge": badge,
        "audio": {"bgm": False, "sfx": False},
        "shots": [{k: v for k, v in sh.items() if not k.startswith("_")} for sh in shots],
        "strokes": final_strokes,
    }


def _build_markmap_storyboard_from_layout(
    layout: dict[str, Any],
    timing: dict[str, Any],
    *,
    ai_plan: dict[str, Any] | None = None,
    owner_persona: dict[str, Any] | None = None,
    large_captions: bool = False,
    markmap_style: str = "clean",
    badge_enabled: bool | None = None,
) -> dict[str, Any]:
    """Standalone client-side port of `scripts/markmap_runtime.py:build_storyboard_from_layout`."""
    nodes = layout.get("nodes") or []
    total = float(timing.get("total") or 6.0)
    if ai_plan and isinstance(ai_plan.get("shots"), list) and ai_plan["shots"]:
        return _mm_sanitize_and_solve_storyboard(
            ai_plan,
            layout,
            timing,
            owner_persona=owner_persona,
            large_captions=large_captions,
            markmap_style=markmap_style,
            badge_enabled=badge_enabled,
        )

    chapters = [n["i"] for n in nodes if n.get("depth") == 1]
    if not chapters and len(nodes) > 1:
        chapters = [1]

    shots: list[dict[str, Any]] = [{"at": {"t": 0.0}, "fit": "all", "dur": 0.0}]
    strokes: list[dict[str, Any]] = []
    if not chapters:
        return _mm_sanitize_and_solve_storyboard(
            {"shots": shots, "strokes": strokes},
            layout,
            timing,
            owner_persona=owner_persona,
            large_captions=large_captions,
            markmap_style=markmap_style,
            badge_enabled=badge_enabled,
        )

    clauses = _mm_flatten_timing_clauses(timing)
    if clauses and total >= 8.0:
        first_end = clauses[0]["end"]
        intro_hold = min(2.4, max(0.85, min(first_end, total * 0.10)))
        outro_hold = min(2.0, max(1.15, total * 0.06))
    else:
        intro_hold = min(1.3, max(0.65, total * 0.12))
        outro_hold = min(1.5, max(0.95, total * 0.14))
    body_start = intro_hold
    body_end = max(body_start + 1.5, total - outro_hold)

    if nodes:
        root_kw = _mm_pick_kw(nodes[0].get("text", ""))
        strokes.append({
            "kind": "highlight",
            "targets": [0],
            **({"kw": root_kw} if root_kw else {}),
            "at": {"t": round(min(0.22, intro_hold * 0.25), 3)},
            "dur": round(min(0.72, max(0.4, intro_hold - 0.35)), 2),
        })

    ch_subtrees = [_mm_subtree_indices(nodes, cid) for cid in chapters]
    ch_texts = [" ".join(str(nodes[i].get("text") or "") for i in sub) for sub in ch_subtrees]
    ch_weights = [float(max(1, len([i for i in sub if not (nodes[i].get("children") or [])]))) for sub in ch_subtrees]
    aligned_chapters = _mm_align_groups_to_clauses(ch_texts, ch_weights, clauses, body_start, body_end)

    neg_re = re.compile(r"不赔|拒保|免责|坑|误区|错|别|不要|警惕|风险|无效|套路|亏|踩雷|白花|盲目")
    strike_re = re.compile(r"误区|以为|错|别|不要|盲目|随便|白花|以为能|全赔|合并买")
    pos_re = re.compile(r"正确|建议|推荐|达标|必看|首选|稳|提升|翻倍|省钱|保障|保证续保|分开|独立|划算")
    star_re = re.compile(r"核心|关键|重点|结论|总结|原则|前提|第一|底线|本质|最重要")
    cause_re = re.compile(r"所以|因此|导致|结果|决定|对应|从而|意味着|换句话说|等于")

    total_spoken_chars = sum(len(cl["text"]) for cl in clauses) or 1
    avg_cps = total_spoken_chars / max(1.0, total)
    pace_scale = max(0.72, min(1.15, 4.6 / max(2.5, avg_cps)))

    circle_budget = max(2, int(round(total / 10.5)))
    circles_used = 0
    sticky_budget = max(2, min(5, len(chapters)))
    stickies_used = 0
    brace_budget = max(1, min(4, len(chapters)))
    braces_used = 0
    arrow_budget = max(1, min(4, len(chapters)))
    arrows_used = 0
    label_budget = max(2, min(5, len(chapters)))
    labels_used = 0
    last_kind = "highlight"
    numbered_nodes: set[int] = set()
    numbered_digits_by_parent: dict[int, set[int]] = {}
    mid_pan_after = (len(chapters) // 2 - 1) if (total >= 24.0 and len(chapters) >= 4) else -1

    def _schedule_strokes_for_segment(
        seg_fit: list[int],
        seg_start: float,
        seg_end: float,
        seg_clauses: list[dict[str, Any]],
        *,
        ch_idx: int,
        c_pos: int,
        is_last_ch: bool,
    ) -> None:
        nonlocal circles_used, stickies_used, braces_used, arrows_used, labels_used, last_kind
        seg_dur = seg_end - seg_start
        if seg_dur < 1.1:
            return
        candidates = [i for i in seg_fit if i != 0]
        leaves = [i for i in candidates if i != ch_idx and not (nodes[i].get("children") or [])]
        mid_nodes = [i for i in candidates if i != ch_idx and (nodes[i].get("children") or [])]
        pool = leaves or mid_nodes or [ch_idx]

        min_gap = max(1.45, min(2.35, 1.95 * pace_scale))
        anchor_slots: list[tuple[float, float, str]] = []
        cursor_t = seg_start + 0.55
        if seg_clauses:
            for cl in seg_clauses:
                st_t = max(cursor_t, cl["start"] + 0.06)
                if st_t > seg_end - 0.55:
                    break
                if anchor_slots and st_t - anchor_slots[-1][0] < min_gap:
                    continue
                cl_span = max(0.55, min(cl["dur"], seg_end - st_t - 0.15))
                anchor_slots.append((st_t, cl_span, cl["text"]))
                cursor_t = st_t + min_gap
        if not anchor_slots and seg_dur >= 1.4:
            est_n = max(1, min(len(pool) + 1, int(seg_dur // max(2.2, min_gap + 0.4))))
            step = (seg_dur - 0.75) / max(1, est_n)
            for k_i in range(est_n):
                at_t = seg_start + 0.52 + k_i * step
                if at_t < seg_end - 0.5:
                    anchor_slots.append((at_t, min(1.4, step * 0.7), ""))

        visited_nodes: list[int] = []
        siblings_by_parent: dict[int, list[int]] = {}
        for nid in pool:
            par = int(nodes[nid].get("parent", -1))
            if par not in siblings_by_parent:
                if 0 <= par < len(nodes):
                    raw_children = [
                        int(cid) for cid in (nodes[par].get("children") or [])
                        if 0 <= int(cid) < len(nodes) and not (nodes[int(cid)].get("children") or [])
                    ]
                    if raw_children:
                        siblings_by_parent[par] = raw_children
                        continue
                siblings_by_parent[par] = []
            if nid not in siblings_by_parent[par]:
                siblings_by_parent[par].append(nid)

        for slot_i, (at_t, cl_span, cl_txt) in enumerate(anchor_slots):
            best_nid = pool[slot_i % len(pool)]
            best_sc = -1.0
            for idx_in_pool, cand_nid in enumerate(pool):
                ntxt = str(nodes[cand_nid].get("text") or "")
                sc = _mm_text_overlap_score(cl_txt, ntxt) if cl_txt else 0.0
                if cand_nid not in visited_nodes:
                    sc += 1.2
                expected_idx = (slot_i / max(1, len(anchor_slots))) * max(1, len(pool) - 1)
                sc += max(0.0, 0.45 - 0.12 * abs(idx_in_pool - expected_idx))
                if sc > best_sc:
                    best_sc = sc
                    best_nid = cand_nid

            prev_nid = visited_nodes[-1] if visited_nodes else None
            visited_nodes.append(best_nid)
            ntxt = str(nodes[best_nid].get("text") or "")
            combined_txt = f"{ntxt} {cl_txt}"
            kw = _mm_pick_kw(ntxt)
            par_id = int(nodes[best_nid].get("parent", -1))
            sibs = siblings_by_parent.get(par_id, [])

            stroke: dict[str, Any] | None = None
            used_digits = numbered_digits_by_parent.get(par_id, set())
            if (
                len(sibs) >= 3
                and best_nid in sibs[:3]
                and best_nid not in numbered_nodes
                and (sibs.index(best_nid) + 1) not in used_digits
                and (slot_i > 0 or c_pos % 2 == 1)
                and last_kind != "num"
            ):
                digit = sibs.index(best_nid) + 1
                numbered_nodes.add(best_nid)
                numbered_digits_by_parent.setdefault(par_id, set()).add(digit)
                stroke = {"kind": "num", "targets": [best_nid], "digit": str(digit), "at": {"t": round(at_t, 3)}}
            elif strike_re.search(combined_txt) and last_kind != "strike":
                stroke = {"kind": "strike", "targets": [best_nid], **({"kw": kw} if kw else {}), "at": {"t": round(at_t, 3)}}
            elif neg_re.search(combined_txt) and last_kind != "mark_cross":
                stroke = {"kind": "mark", "shape": "cross", "targets": [best_nid], "at": {"t": round(at_t, 3)}}
            elif (
                arrows_used < arrow_budget
                and prev_nid is not None
                and prev_nid != best_nid
                and prev_nid > 0
                and best_nid > 0
                and last_kind != "arrow"
                and (cause_re.search(cl_txt) or (slot_i == len(anchor_slots) - 1 and len(pool) >= 2))
            ):
                arrows_used += 1
                stroke = {"kind": "arrow", "from": prev_nid, "to": best_nid, "at": {"t": round(at_t, 3)}}
            elif (
                braces_used < brace_budget
                and len(sibs) >= 2
                and slot_i >= 1
                and slot_i == len(anchor_slots) - 1
                and last_kind != "brace"
            ):
                braces_used += 1
                par_txt = str(nodes[par_id].get("text") or "") if 0 <= par_id < len(nodes) else ""
                brace_lbl = _mm_short_semantic_tag(par_txt, fallback=_mm_short_semantic_tag(ntxt, fallback="同组要点", max_len=5), max_len=5)
                stroke = {
                    "kind": "brace",
                    "targets": sorted(sibs[:min(3, len(sibs))]),
                    "side": "right",
                    "text": brace_lbl,
                    "size": 19,
                    "at": {"t": round(at_t, 3)},
                }
            elif circles_used < circle_budget and re.search(r"\d", ntxt) and last_kind != "circle":
                circles_used += 1
                stroke = {"kind": "circle", "targets": [best_nid], **({"kw": kw} if kw else {}), "at": {"t": round(at_t, 3)}}
            elif star_re.search(combined_txt) and last_kind != "mark_star":
                stroke = {"kind": "mark", "shape": "star", "targets": [best_nid], "at": {"t": round(at_t, 3)}}
            elif pos_re.search(combined_txt) and last_kind != "mark_check":
                stroke = {"kind": "mark", "shape": "check", "targets": [best_nid], "at": {"t": round(at_t, 3)}}
            elif stickies_used < sticky_budget and (slot_i == len(anchor_slots) - 1 or is_last_ch) and last_kind != "sticky":
                stickies_used += 1
                sticky_txt = _mm_pick_contextual_sticky(ntxt, cl_txt, is_last_ch)
                stroke = {
                    "kind": "sticky",
                    "targets": [best_nid],
                    "text": sticky_txt,
                    "place": "right",
                    "size": 20,
                    "at": {"t": round(at_t, 3)},
                }
            elif labels_used < label_budget and slot_i % 3 == 2 and last_kind != "label":
                labels_used += 1
                lbl_txt = _mm_short_semantic_tag(cl_txt or ntxt, fallback="关键点", max_len=5)
                stroke = {
                    "kind": "label",
                    "targets": [best_nid],
                    "text": lbl_txt,
                    "place": "right",
                    "size": 19,
                    "at": {"t": round(at_t, 3)},
                }
            else:
                palette_cycle = [
                    "underline",
                    "highlight",
                    "circle" if circles_used < circle_budget else "mark_star",
                    "mark_check",
                    "label" if labels_used < label_budget else "underline",
                ]
                chosen = next((k for k in palette_cycle if k != last_kind), "underline")
                if chosen == "circle":
                    circles_used += 1
                    stroke = {"kind": "circle", "targets": [best_nid], **({"kw": kw} if kw else {}), "at": {"t": round(at_t, 3)}}
                elif chosen == "highlight":
                    stroke = {"kind": "highlight", "targets": [best_nid], **({"kw": kw} if kw else {}), "at": {"t": round(at_t, 3)}}
                elif chosen == "mark_star":
                    stroke = {"kind": "mark", "shape": "star", "targets": [best_nid], "at": {"t": round(at_t, 3)}}
                elif chosen == "mark_check":
                    stroke = {"kind": "mark", "shape": "check", "targets": [best_nid], "at": {"t": round(at_t, 3)}}
                elif chosen == "label":
                    labels_used += 1
                    stroke = {
                        "kind": "label",
                        "targets": [best_nid],
                        "text": _mm_short_semantic_tag(ntxt, fallback="划重点", max_len=5),
                        "place": "right",
                        "size": 19,
                        "at": {"t": round(at_t, 3)},
                    }
                else:
                    stroke = {"kind": "underline", "targets": [best_nid], **({"kw": kw} if kw else {}), "at": {"t": round(at_t, 3)}}

            if stroke:
                est = _mm_estimate_stroke_dur(stroke) * pace_scale
                clause_cap = max(0.38, min(1.35, cl_span * 0.78))
                stroke["dur"] = round(max(0.34, min(est, clause_cap)), 2)
                strokes.append(stroke)
                last_kind = f"mark_{stroke['shape']}" if stroke["kind"] == "mark" else stroke["kind"]

    for c_pos, ch_idx in enumerate(chapters):
        sub_ids = ch_subtrees[c_pos]
        ch_start, ch_end, ch_clauses = aligned_chapters[c_pos]
        ch_dur = ch_end - ch_start
        is_last_ch = c_pos == len(chapters) - 1

        sub_groups = [
            int(gid)
            for gid in (nodes[ch_idx].get("children") or [])
            if 0 <= int(gid) < len(nodes) and len(_mm_subtree_indices(nodes, int(gid))) >= 2
        ]
        if ch_dur >= 9.5 and len(sub_groups) >= 2:
            ov_dur = min(2.6, max(1.6, ch_dur * 0.20))
            ov_end = ch_start + ov_dur
            shots.append({"at": {"t": round(ch_start, 3)}, "fit": sub_ids, "dur": round(0.82 * pace_scale, 2)})
            ch_kw = _mm_pick_kw(str(nodes[ch_idx].get("text") or ""))
            strokes.append({
                "kind": "underline",
                "targets": [ch_idx],
                **({"kw": ch_kw} if ch_kw else {}),
                "at": {"t": round(ch_start + 0.45, 3)},
                "dur": round(min(0.75, max(0.4, ov_dur - 0.65)), 2),
            })
            last_kind = "underline"
            sg_subtrees = [_mm_subtree_indices(nodes, gid) for gid in sub_groups]
            sg_texts = [" ".join(str(nodes[i].get("text") or "") for i in sg) for sg in sg_subtrees]
            sg_weights = [float(max(1, len(sg))) for sg in sg_subtrees]
            aligned_sg = _mm_align_groups_to_clauses(sg_texts, sg_weights, ch_clauses, ov_end, ch_end)
            for sg_idx, (sg_start, sg_end, sg_cls) in enumerate(aligned_sg):
                fit_ids = sorted({ch_idx, *sg_subtrees[sg_idx]})
                shots.append({"at": {"t": round(sg_start, 3)}, "fit": fit_ids, "dur": round(0.78 * pace_scale, 2)})
                _schedule_strokes_for_segment(
                    fit_ids,
                    sg_start,
                    sg_end,
                    sg_cls,
                    ch_idx=ch_idx,
                    c_pos=c_pos,
                    is_last_ch=is_last_ch and sg_idx == len(aligned_sg) - 1,
                )
        else:
            shots.append({"at": {"t": round(ch_start, 3)}, "fit": sub_ids, "dur": round((0.78 if total < 12 else 0.88) * pace_scale, 2)})
            _schedule_strokes_for_segment(
                sub_ids, ch_start, ch_end, ch_clauses, ch_idx=ch_idx, c_pos=c_pos, is_last_ch=is_last_ch
            )

        if c_pos == mid_pan_after and c_pos + 1 < len(chapters):
            next_ch_start = aligned_chapters[c_pos + 1][0]
            recap_t = max(ch_end - 1.5, ch_start + 1.5)
            if next_ch_start - recap_t >= 1.25:
                shots.append({"at": {"t": round(recap_t, 3)}, "fit": "all", "dur": 0.88})

    shots.append({"at": {"t": round(max(0.5, total - outro_hold), 3)}, "fit": "all", "dur": 1.0})
    return _mm_sanitize_and_solve_storyboard(
        {"shots": shots, "strokes": strokes},
        layout,
        timing,
        owner_persona=owner_persona,
        large_captions=large_captions,
        markmap_style=markmap_style,
        badge_enabled=badge_enabled,
    )


def _assemble_markmap_player_html(
    mindmap_html: str,
    layout: dict[str, Any],
    timeline: dict[str, Any],
    player_core_js: str,
    font_css: str,
    browser_render_js: str = "",
) -> str:
    """Pure-Python equivalent of `scripts/markmap_upstream/scripts/build_player.mjs`."""
    html = str(mindmap_html or "")
    if font_css and "</head>" in html:
        html = html.replace("</head>", f'<style id="mm-local-fonts">{font_css}</style>\n</head>', 1)
    safe_layout = json.dumps(layout, ensure_ascii=False).replace("</script", "<\\/script")
    safe_timeline = json.dumps(timeline, ensure_ascii=False).replace("</script", "<\\/script")
    safe_font_css = json.dumps(font_css, ensure_ascii=False).replace("</script", "<\\/script")
    safe_core = str(player_core_js).replace("</script", "<\\/script")
    browser_boot = ""
    if browser_render_js and 'data-client-markdown-render="1"' in html:
        safe_br = str(browser_render_js).replace("</script", "<\\/script")
        browser_boot = f"\n<script>{safe_br}</script>\n<script>if(window.__bootClientMarkmap)window.__bootClientMarkmap();</script>"
    inject = (
        browser_boot
        + f'\n<script id="layout-data" type="application/json">{safe_layout}</script>'
        f'\n<script id="timeline-data" type="application/json">{safe_timeline}</script>'
        "\n<script>\n"
        "window.__LAYOUT__ = JSON.parse(document.getElementById('layout-data').textContent);\n"
        "window.__TIMELINE__ = JSON.parse(document.getElementById('timeline-data').textContent);\n"
        f"window.__MARKMAP_FONT_CSS__ = {safe_font_css};\n"
        "</script>\n"
        f"<script>{safe_core}</script>\n"
    )
    if "</body>" not in html:
        raise RuntimeError("思维导图 mindmap.html 缺少 </body> 标签")
    return html.replace("</body>", inject + "</body>", 1)


class SkillRunner:
    """Executes strongly-typed cloud-compiled Execution Plans inside the local sandbox."""

    def __init__(self, state_dir: Path, plugin_mgr: PluginManager, assets: LocalAssetRegistry) -> None:
        self.state_dir = Path(state_dir).expanduser().resolve()
        self.plugin_mgr = plugin_mgr
        self.assets = assets
        self._cancel_lock = threading.Lock()
        self._cancel_events: dict[str, threading.Event] = {}
        self._pause_events: dict[str, threading.Event] = {}
        self._pause_reasons: dict[str, str] = {}

    def cancel_job(self, job_id: str) -> bool:
        with self._cancel_lock:
            ev = self._cancel_events.get(job_id)
            if ev is not None:
                ev.set()
                return True
        return False

    def pause_job(self, job_id: str, *, reason: str = "deadline_preempt") -> bool:
        """Signal an in-flight slow job to cleanly pause at its next chunk boundary and save checkpoint."""
        with self._cancel_lock:
            ev = self._pause_events.get(job_id)
            if ev is not None:
                self._pause_reasons[job_id] = str(reason or "deadline_preempt")
                ev.set()
                return True
        return False

    def _load_checkpoint(self, scratch_dir: Path) -> dict[str, Any]:
        cp_path = scratch_dir / "checkpoint.json"
        if not cp_path.is_file():
            return {}
        try:
            data = json.loads(cp_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save_checkpoint(self, scratch_dir: Path, data: dict[str, Any]) -> None:
        cp_path = scratch_dir / "checkpoint.json"
        tmp_path = scratch_dir / "checkpoint.json.tmp"
        payload = {**data, "updated_at": _now_iso()}
        try:
            tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp_path.replace(cp_path)
        except OSError:
            pass

    def quality_check_outputs(
        self,
        outputs: list[dict[str, Any]],
        *,
        expected_duration_sec: float | None = None,
        expect_audio: bool = True,
    ) -> dict[str, Any]:
        """Automated quality gate on locally rendered outputs (non-empty, duration tolerance, audio stream)."""
        issues: list[str] = []
        if not outputs:
            return {"ok": False, "issues": ["产物列表为空"]}
        for item in outputs:
            lp = Path(str(item.get("local_path") or ""))
            if not lp.is_file() or lp.stat().st_size <= 0:
                issues.append(f"文件缺失或为空: {lp.name or item.get('filename')}")
                continue
            if item.get("modality") == "video":
                probe = self._op_media_probe({"input_file": str(lp)})
                dur = probe.get("duration_sec")
                if dur is not None and expected_duration_sec and expected_duration_sec > 1.0:
                    if abs(float(dur) - float(expected_duration_sec)) > max(2.5, float(expected_duration_sec) * 0.15):
                        issues.append(f"视频时长偏差过大（实测 {dur}s vs 预期 {expected_duration_sec:.1f}s）")
                if expect_audio and probe.get("has_audio") is False:
                    issues.append("成片缺少有效音轨")
        return {"ok": len(issues) == 0, "issues": issues}

    def _check_cancelled(self, cancel_ev: threading.Event) -> None:
        if cancel_ev.is_set():
            raise RuntimeError("任务已被管理员取消")

    def _resolve_step_ref(self, val: Any, step_outputs: dict[str, dict[str, Any]]) -> Any:
        if isinstance(val, str) and val.startswith("@step:"):
            expr = val[len("@step:"):]
            if "." in expr:
                sid, key = expr.split(".", 1)
                return (step_outputs.get(sid) or {}).get(key)
        return val

    def run_plan(
        self,
        *,
        job_id: str,
        plan: dict[str, Any],
        ensure_packs: list[dict[str, Any]],
        download_pack_fn: Callable[[str, dict[str, str]], Any],
        progress_cb: Callable[[str, int, str], None],
        resume_from_job_id: str | None = None,
        queue_lane: str = "slow",
        ignore_local_checkpoint: bool = False,
    ) -> dict[str, Any]:
        started = time.monotonic()
        cancel_ev = threading.Event()
        pause_ev = threading.Event()
        yield_ev = threading.Event()
        with self._cancel_lock:
            self._cancel_events[job_id] = cancel_ev
            self._pause_events[job_id] = pause_ev
            self._pause_reasons.pop(job_id, None)

        acquired_refs: list[tuple[str, str]] = []
        installed_delta: list[dict[str, Any]] = []
        # ASCII-only scratch dir avoids Windows Chinese path issues in FFmpeg
        safe_id = re.sub(r"[^A-Za-z0-9_-]", "", job_id)[:32] or secrets.token_hex(6)
        scratch_dir = self.assets.scratch_dir / safe_id
        output_dir = self.assets.outputs_dir / safe_id
        if resume_from_job_id and not ignore_local_checkpoint:
            safe_resume = re.sub(r"[^A-Za-z0-9_-]", "", str(resume_from_job_id))[:32]
            prev_scratch = self.assets.scratch_dir / safe_resume
            if safe_resume and safe_resume != safe_id and prev_scratch.is_dir():
                scratch_dir = prev_scratch
        scratch_dir.mkdir(parents=True, exist_ok=True)
        output_dir.mkdir(parents=True, exist_ok=True)

        checkpoint = {} if ignore_local_checkpoint else self._load_checkpoint(scratch_dir)
        reused_steps: list[str] = []
        reused_chunks_total = 0
        steps_list = plan.get("steps") or []
        has_heavy_video = any(
            isinstance(s, dict) and str(s.get("op") or "").strip() in HEAVY_VIDEO_OPS
            for s in steps_list
        )
        is_fast_lane = str(queue_lane or "").strip().lower() in ("fast", "skill_fast")
        gate_mode = "heavy" if has_heavy_video else "light"
        gate_acquired = False
        heavy_chunk_cap = 0
        completed_cleanly = False
        paused_cleanly = False

        try:
            # Disk space guard (< 0.5 GB refuse heavy media run)
            try:
                free_gb = shutil.disk_usage(str(self.state_dir)).free / (1024 ** 3)
                if free_gb < 0.5:
                    raise RuntimeError(f"本机可用磁盘空间不足（仅剩 {free_gb:.2f} GB），请先清理缓存")
            except OSError:
                pass

            if gate_mode == "heavy":
                heavy_chunk_cap = _GLOBAL_RENDER_GATE.acquire_heavy(
                    job_id,
                    is_fast=is_fast_lane,
                    yield_ev=None if is_fast_lane else yield_ev,
                    cancel_ev=cancel_ev,
                )
            else:
                _GLOBAL_RENDER_GATE.acquire_light(cancel_ev=cancel_ev)
            gate_acquired = True

            # Stage 1: Lazy-load any missing required/optional packs
            if ensure_packs:
                total_p = len(ensure_packs)
                for idx, pspec in enumerate(ensure_packs, start=1):
                    self._check_cancelled(cancel_ev)
                    pid = str(pspec["pack_id"])
                    pver = str(pspec["version"])
                    is_req = bool(pspec.get("required", True))
                    base_pct = 8 + int((idx - 1) * 28 / max(1, total_p))
                    progress_cb("installing_packs", base_pct, f"按需拉取插件包 ({idx}/{total_p}): {pid}@{pver}")
                    try:
                        res = self.plugin_mgr.install_pack(
                            pack_id=pid,
                            version=pver,
                            download_path=str(pspec["download_path"]),
                            expected_sha256=str(pspec.get("sha256") or pspec.get("expected_sha256") or ""),
                            download_fn=download_pack_fn,
                            progress_cb=lambda dl, tot, msg, bp=base_pct: progress_cb(
                                "installing_packs",
                                min(38, bp + (int(dl * 20 / tot) if tot else 5)),
                                msg,
                            ),
                        )
                        if not res.get("already_installed"):
                            installed_delta.append({"pack_id": pid, "version": pver})
                    except Exception as exc:
                        if is_req:
                            raise RuntimeError(f"必需插件包 {pid}@{pver} 安装失败: {exc}") from exc

            # Acquire ref counts on required packs so GC never removes them mid-run
            pack_reqs = plan.get("pack_requirements") or {}
            for pid, vspec in pack_reqs.items():
                resolved = self.plugin_mgr.resolve_pack_dir(pid, version_spec=str(vspec))
                if not resolved:
                    raise RuntimeError(f"缺少必需插件包 {pid} ({vspec})，请先安装后再运行")
                self.plugin_mgr.acquire_ref(pid, resolved[0])
                acquired_refs.append((pid, resolved[0]))
            if "pack-web-render" in pack_reqs:
                bs_resolved = self.plugin_mgr.resolve_pack_dir("pack-browser-shell")
                if bs_resolved:
                    self.plugin_mgr.acquire_ref("pack-browser-shell", bs_resolved[0])
                    acquired_refs.append(("pack-browser-shell", bs_resolved[0]))

            steps = plan.get("steps") or []
            if not isinstance(steps, list) or not steps:
                raise ValueError("Execution Plan 缺少步骤")

            step_outputs: dict[str, dict[str, Any]] = {}
            registered_outputs: list[dict[str, Any]] = []
            saved_steps_cp = dict(checkpoint.get("completed_steps") or {}) if isinstance(checkpoint.get("completed_steps"), dict) else {}

            for s_idx, step in enumerate(steps):
                self._check_cancelled(cancel_ev)
                if pause_ev.is_set():
                    p_reason = self._pause_reasons.get(job_id, "deadline_preempt")
                    checkpoint["completed_steps"] = saved_steps_cp
                    checkpoint["paused_reason"] = p_reason
                    self._save_checkpoint(scratch_dir, checkpoint)
                    raise PausePreemptedError(p_reason, checkpoint)

                sid = str(step.get("step_id") or f"step_{s_idx + 1}")
                op = str(step.get("op") or "").strip()
                if op not in ALLOWED_ATOMIC_OPS:
                    raise ValueError(f"拒绝执行未授权原子操作: {op}")
                params = {
                    k: self._resolve_step_ref(v, step_outputs)
                    for k, v in (step.get("params") or {}).items()
                }

                # Reuse previously completed step from local checkpoint when output files remain intact
                prev_step = saved_steps_cp.get(sid)
                if isinstance(prev_step, dict) and prev_step.get("op") == op and isinstance(prev_step.get("output"), dict):
                    prev_out = prev_step["output"]
                    prev_regs = prev_out.get("registered_outputs") or []
                    files_ok = True
                    for reg in prev_regs:
                        lp = str(reg.get("local_path") or "")
                        if lp and not Path(lp).is_file():
                            files_ok = False
                            break
                    if prev_out.get("video_path") and not Path(str(prev_out["video_path"])).is_file():
                        files_ok = False
                    if files_ok:
                        step_outputs[sid] = prev_out
                        registered_outputs.extend(prev_regs)
                        reused_steps.append(sid)
                        continue

                pct = 40 + int(s_idx * 55 / max(1, len(steps)))
                progress_cb("rendering", pct, f"本机执行步骤 ({s_idx + 1}/{len(steps)}): {op}")

                if op == "image.render_social_cards":
                    out = self._op_render_social_cards(job_id, params, output_dir)
                    step_outputs[sid] = out
                    registered_outputs.extend(out.get("registered_outputs") or [])
                elif op == "image.render_storyboard_frames":
                    out = self._op_render_storyboard_frames(params, scratch_dir)
                    step_outputs[sid] = out
                elif op == "render.html_snapshot":
                    out = self._op_render_html_snapshot(job_id, params, scratch_dir, output_dir, cancel_ev)
                    step_outputs[sid] = out
                    registered_outputs.extend(out.get("registered_outputs") or [])
                elif op == "render.html_frames":
                    out = self._op_render_html_frames(params, scratch_dir, cancel_ev)
                    step_outputs[sid] = out
                elif op == "render.timeline_video":
                    out = self._op_render_timeline_video(
                        job_id,
                        params,
                        scratch_dir,
                        output_dir,
                        cancel_ev,
                        progress_cb=progress_cb,
                        pause_ev=pause_ev,
                        yield_ev=None if is_fast_lane else yield_ev,
                        chunk_cap=heavy_chunk_cap,
                        ignore_checkpoint=ignore_local_checkpoint,
                    )
                    reused_chunks_total += int(out.get("reused_chunks") or 0)
                    step_outputs[sid] = out
                    registered_outputs.extend(out.get("registered_outputs") or [])
                elif op == "render.pixel_video":
                    out = self._op_render_pixel_video(
                        job_id, params, scratch_dir, output_dir, cancel_ev, progress_cb=progress_cb
                    )
                    step_outputs[sid] = out
                    registered_outputs.extend(out.get("registered_outputs") or [])
                elif op == "media.assemble_video":
                    out = self._op_assemble_video(job_id, params, scratch_dir, output_dir, cancel_ev)
                    step_outputs[sid] = out
                    registered_outputs.extend(out.get("registered_outputs") or [])
                elif op == "media.video_polish":
                    out = self._op_video_polish(job_id, params, scratch_dir, output_dir, cancel_ev)
                    step_outputs[sid] = out
                    registered_outputs.extend(out.get("registered_outputs") or [])
                elif op == "media.presenter_package":
                    out = self._op_presenter_package(
                        job_id, params, scratch_dir, output_dir, cancel_ev, progress_cb=progress_cb
                    )
                    step_outputs[sid] = out
                    registered_outputs.extend(out.get("registered_outputs") or [])
                elif op == "media.extract_audio":
                    out = self._op_extract_audio(params, scratch_dir, cancel_ev)
                    step_outputs[sid] = out
                elif op == "asr.transcribe":
                    out = self._op_asr_transcribe(job_id, params, output_dir, cancel_ev)
                    step_outputs[sid] = out
                    registered_outputs.extend(out.get("registered_outputs") or [])
                elif op == "plugin.run_signed":
                    out = self._op_plugin_run_signed(
                        job_id,
                        params,
                        scratch_dir,
                        output_dir,
                        cancel_ev,
                        step_id=sid,
                        progress_cb=progress_cb,
                    )
                    step_outputs[sid] = out
                    registered_outputs.extend(out.get("registered_outputs") or [])
                elif op == "media.probe":
                    out = self._op_media_probe(params)
                    step_outputs[sid] = out
                    # Enrich video output duration/dimensions if this probed the final video
                    probed_file = str(params.get("input_file") or "")
                    for reg in registered_outputs:
                        if reg.get("local_path") == probed_file and reg.get("modality") == "video":
                            if out.get("duration_sec") is not None:
                                reg["duration_sec"] = out["duration_sec"]
                            if out.get("width"):
                                reg["width"] = out["width"]
                            if out.get("height"):
                                reg["height"] = out["height"]

                saved_steps_cp[sid] = {"op": op, "output": step_outputs.get(sid)}
                checkpoint["completed_steps"] = saved_steps_cp
                self._save_checkpoint(scratch_dir, checkpoint)

            elapsed = round(time.monotonic() - started, 2)
            timeline_metrics: dict[str, Any] = {}
            for sout in step_outputs.values():
                if isinstance(sout, dict) and sout.get("packaging_metrics"):
                    timeline_metrics["packaging_metrics"] = sout["packaging_metrics"]
                if isinstance(sout, dict) and sout.get("frame_count") and sout.get("engine"):
                    timeline_metrics = {
                        "engine": sout.get("engine"),
                        "frame_count": sout.get("frame_count"),
                        "fps": sout.get("fps"),
                        "chunks": sout.get("chunks"),
                        "reused_chunks": int(sout.get("reused_chunks") or 0),
                        "gpu_accelerated": sout.get("gpu_accelerated"),
                        "browser_kind": sout.get("browser_kind"),
                        "render_elapsed_sec": sout.get("render_elapsed_sec"),
                        "avg_fps": sout.get("avg_fps"),
                        "client_preprocessed": bool(sout.get("client_preprocessed", False)),
                        "audio_mixed_on_client": bool(sout.get("audio_mixed_on_client", False)),
                        "word_alignment": sout.get("word_alignment"),
                        "preprocess_elapsed_sec": sout.get("preprocess_elapsed_sec"),
                    }
                    break
            completed_cleanly = True
            progress_cb("completed", 100, f"本机执行完成（耗时 {elapsed}s）")
            return {
                "job_id": job_id,
                "outputs": registered_outputs,
                "installed_packs": installed_delta,
                "metrics": {
                    "elapsed_sec": elapsed,
                    "step_count": len(steps),
                    "reused_steps": reused_steps,
                    "reused_chunks": reused_chunks_total,
                    "platform_key": current_platform_key(),
                    **timeline_metrics,
                },
                "summary": f"本机执行完成，共生成 {len(registered_outputs)} 个本地成品（耗时 {elapsed}s）",
            }
        except PausePreemptedError as pexc:
            paused_cleanly = True
            elapsed = round(time.monotonic() - started, 2)
            progress_cb("paused_preempted", int(pexc.checkpoint.get("percent") or 50), "已礼让紧急发布任务，断点已保存，稍后自动续跑")
            return {
                "job_id": job_id,
                "status": "PAUSED_PREEMPTED",
                "paused_preempted": True,
                "pause_reason": pexc.reason,
                "checkpoint": pexc.checkpoint,
                "scratch_job_id": scratch_dir.name,
                "outputs": [],
                "installed_packs": installed_delta,
                "metrics": {
                    "elapsed_sec": elapsed,
                    "reused_steps": reused_steps,
                    "reused_chunks": reused_chunks_total,
                },
                "summary": "已安全礼让紧急发布任务，已完成分片已保存，稍后自动断点续跑",
            }
        except Exception as exc:
            if not cancel_ev.is_set():
                checkpoint["failed_at"] = _now_iso()
                checkpoint["last_error"] = str(exc)[:300]
                self._save_checkpoint(scratch_dir, checkpoint)
            raise
        finally:
            if gate_acquired:
                if gate_mode == "heavy":
                    _GLOBAL_RENDER_GATE.release_heavy(job_id)
                else:
                    _GLOBAL_RENDER_GATE.release_light()
            for pid, pver in acquired_refs:
                self.plugin_mgr.release_ref(pid, pver)
            with self._cancel_lock:
                self._cancel_events.pop(job_id, None)
                self._pause_events.pop(job_id, None)
                self._pause_reasons.pop(job_id, None)
            # Clean scratch directory ONLY on clean completion or explicit user cancellation;
            # retain on failure or deadline preemption (auto-pruned by 48h TTL) for checkpoint resume.
            if completed_cleanly or (cancel_ev.is_set() and not paused_cleanly):
                shutil.rmtree(scratch_dir, ignore_errors=True)

    def _save_card_image(
        self,
        img,
        output_dir: Path,
        stem: str,
        *,
        target_size: tuple[int, int] | None,
        image_format: str,
        jpeg_quality: int,
        max_file_mb: float | None,
    ) -> tuple[Path, int, int]:
        from PIL import Image

        out_img = img
        if target_size and target_size != img.size:
            out_img = img.resize(target_size, Image.Resampling.LANCZOS)
        fmt = str(image_format or "png").lower()
        if fmt not in ("png", "jpeg", "webp"):
            fmt = "png"
        ext = ".jpg" if fmt == "jpeg" else (".webp" if fmt == "webp" else ".png")
        out_file = output_dir / f"{stem}{ext}"
        qual = max(50, min(98, int(jpeg_quality or 90)))
        max_bytes = int(float(max_file_mb) * 1024 * 1024) if max_file_mb else None

        if fmt == "png":
            out_img.save(out_file, format="PNG", optimize=True)
            if max_bytes and out_file.stat().st_size > max_bytes:
                # Fall back to high-quality JPEG if PNG exceeds platform size cap
                out_file.unlink(missing_ok=True)
                out_file = output_dir / f"{stem}.jpg"
                fmt = "jpeg"
        if fmt in ("jpeg", "webp"):
            pil_fmt = "JPEG" if fmt == "jpeg" else "WEBP"
            cur_q = qual
            while True:
                out_img.convert("RGB").save(out_file, format=pil_fmt, quality=cur_q, optimize=True)
                if not max_bytes or out_file.stat().st_size <= max_bytes or cur_q <= 52:
                    break
                cur_q = max(52, cur_q - 8)
        return out_file, out_img.width, out_img.height

    def _op_render_social_cards(self, job_id: str, params: dict[str, Any], output_dir: Path) -> dict[str, Any]:
        from PIL import Image, ImageDraw, ImageOps

        deck_format = str(params.get("deck_format") or "xhs_3x4")
        theme = params.get("theme") or {}
        bg_rgb = _hex_to_rgb(theme.get("bg"), (246, 242, 234))
        surface_rgb = _hex_to_rgb(theme.get("surface"), (255, 253, 248))
        ink_rgb = _hex_to_rgb(theme.get("ink"), (24, 22, 19))
        muted_rgb = _hex_to_rgb(theme.get("muted"), (102, 95, 86))
        accent_rgb = _hex_to_rgb(theme.get("accent"), (200, 68, 44))
        line_rgb = _hex_to_rgb(theme.get("line"), (218, 211, 199))
        cards = params.get("cards") or []
        hero_path = Path(str(params.get("hero_image") or "")) if params.get("hero_image") else None
        font_scale = max(0.8, min(1.35, float(params.get("font_scale") or 1.0)))
        image_format = str(params.get("image_format") or "png").lower()
        jpeg_quality = int(params.get("jpeg_quality") or 92)
        max_file_mb = params.get("max_file_mb")
        render_tier = str(params.get("render_tier") or "final")
        req_w = int(params.get("width") or 0)
        req_h = int(params.get("height") or 0)

        registered: list[dict[str, Any]] = []

        if deck_format == "wechat_cover_pair":
            is_demo = render_tier == "demo"
            main_target = (req_w, req_h) if (req_w and req_h) else ((450, 192) if is_demo else (900, 383))
            sq_target = (250, 250) if is_demo else (500, 500)
            specs = [
                ("wechat-cover-main", 1800, 766, main_target, "公众号主封面 (2.35:1)"),
                ("wechat-cover-square", 1080, 1080, sq_target, "公众号次条方图 (1:1)"),
            ]
            first = cards[0] if cards else {"eyebrow": "精选文章", "heading": "本机工坊封面", "bullets": []}
            for stem, w, h, tgt, label in specs:
                img = Image.new("RGB", (w, h), bg_rgb)
                draw = ImageDraw.Draw(img)
                pad = int(min(w, h) * 0.08)
                draw.rounded_rectangle([pad, pad, w - pad, h - pad], radius=28, fill=surface_rgb, outline=line_rgb, width=3)
                draw.rectangle([pad + 44, pad + 56, pad + 56, pad + 170], fill=accent_rgb)
                f_eye = _load_cjk_font(34, self.plugin_mgr)
                f_head = _load_cjk_font(66 if w >= 1400 else 58, self.plugin_mgr)
                f_sub = _load_cjk_font(34, self.plugin_mgr)
                text_w = (w - 2 * pad - 140) if not (hero_path and hero_path.is_file() and w >= 1400) else int(w * 0.52)
                draw.text((pad + 78, pad + 54), str(first.get("eyebrow") or "精选专栏"), font=f_eye, fill=accent_rgb)
                y = pad + 120
                for ln in _wrap_text(draw, str(first.get("heading") or ""), f_head, text_w, max_lines=3):
                    draw.text((pad + 78, y), ln, font=f_head, fill=ink_rgb)
                    y += int(f_head.size * 1.32) if hasattr(f_head, "size") else 74
                sub_text = " · ".join(str(b) for b in (first.get("bullets") or [])[:2])
                if sub_text:
                    y += 18
                    for ln in _wrap_text(draw, sub_text, f_sub, text_w, max_lines=2):
                        draw.text((pad + 78, y), ln, font=f_sub, fill=muted_rgb)
                        y += 48
                if hero_path and hero_path.is_file() and w >= 1400:
                    try:
                        with Image.open(hero_path) as hi:
                            fitted = ImageOps.fit(hi.convert("RGB"), (int(w * 0.3), h - 2 * pad - 88))
                            img.paste(fitted, (w - pad - fitted.width - 44, pad + 44))
                    except Exception:
                        pass
                out_file, fw, fh = self._save_card_image(
                    img,
                    output_dir,
                    stem,
                    target_size=tgt,
                    image_format=image_format,
                    jpeg_quality=jpeg_quality,
                    max_file_mb=max_file_mb,
                )
                registered.append(self.assets.register(out_file, job_id=job_id, modality="image", title=label, width=fw, height=fh))
            return {"registered_outputs": registered}

        w, h = (1080, 1080) if deck_format == "square_1x1" else (1080, 1440)
        target_size = (req_w, req_h) if (req_w >= 240 and req_h >= 240) else None
        archetype = str(params.get("layout_archetype") or "editorial_framed")
        for idx, card in enumerate(cards, start=1):
            img = Image.new("RGB", (w, h), bg_rgb)
            draw = ImageDraw.Draw(img)
            pad = 84 if archetype == "minimal_card" else (48 if archetype == "bold_poster" else 64)
            radius = 16 if archetype == "minimal_card" else (20 if archetype == "bold_poster" else 32)
            outline_w = 5 if archetype == "bold_poster" else (1 if archetype == "minimal_card" else 3)
            outline_col = accent_rgb if archetype == "bold_poster" else line_rgb
            draw.rounded_rectangle([pad, pad, w - pad, h - pad], radius=radius, fill=surface_rgb, outline=outline_col, width=outline_w)

            f_tag = _load_cjk_font(int(28 * font_scale), self.plugin_mgr)
            f_head = _load_cjk_font(int((60 if card.get("kind") == "cover" else 48) * font_scale), self.plugin_mgr)
            f_body = _load_cjk_font(int(36 * font_scale), self.plugin_mgr)
            f_foot = _load_cjk_font(int(26 * font_scale), self.plugin_mgr)

            inner_w = w - 2 * pad - 112
            page_badge = f"{idx:02d}/{len(cards):02d}"

            if archetype == "split_header":
                # Colored immersive top banner matching split-header reference layouts
                hdr_h = 330 if card.get("kind") == "cover" else 280
                draw.rounded_rectangle([pad, pad, w - pad, pad + hdr_h], radius=radius, fill=accent_rgb)
                draw.rectangle([pad, pad + hdr_h - radius, w - pad, pad + hdr_h], fill=accent_rgb)
                draw.text((pad + 56, pad + 52), str(card.get("eyebrow") or f"第 {idx} 页")[:12], font=f_tag, fill=(255, 255, 255))
                draw.text((w - pad - 150, pad + 52), page_badge, font=f_tag, fill=(240, 244, 255))
                hy = pad + 112
                for ln in _wrap_text(draw, str(card.get("heading") or ""), f_head, inner_w, max_lines=2):
                    draw.text((pad + 56, hy), ln, font=f_head, fill=(255, 255, 255))
                    hy += 72
                y = pad + hdr_h + 44
            else:
                # Top accent bar & eyebrow
                draw.rounded_rectangle([pad + 56, pad + 64, pad + 260, pad + 114], radius=24, fill=accent_rgb)
                draw.text((pad + 80, pad + 72), str(card.get("eyebrow") or f"第 {idx} 页")[:12], font=f_tag, fill=(255, 255, 255))
                draw.text((w - pad - 150, pad + 74), page_badge, font=f_tag, fill=muted_rgb)

                y = pad + 160
                if archetype == "bold_poster":
                    draw.rectangle([pad + 56, y, pad + 70, y + 128], fill=accent_rgb)
                    head_x = pad + 90
                    head_w = inner_w - 34
                else:
                    head_x = pad + 56
                    head_w = inner_w
                for ln in _wrap_text(draw, str(card.get("heading") or ""), f_head, head_w, max_lines=3):
                    draw.text((head_x, y), ln, font=f_head, fill=ink_rgb)
                    y += 78 if card.get("kind") == "cover" else 64
                y += 18
                draw.line([pad + 56, y, w - pad - 56, y], fill=line_rgb, width=2)
                y += 38

            if idx == 1 and hero_path and hero_path.is_file():
                try:
                    with Image.open(hero_path) as hi:
                        box_h = min(420, int(h * 0.30))
                        fitted = ImageOps.fit(hi.convert("RGB"), (inner_w, box_h))
                        img.paste(fitted, (pad + 56, y))
                        y += box_h + 36
                except Exception:
                    pass

            for b_idx, bullet in enumerate(card.get("bullets") or [], start=1):
                if y > h - pad - 170:
                    break
                draw.ellipse([pad + 58, y + 14, pad + 72, y + 28], fill=accent_rgb)
                wrapped = _wrap_text(draw, str(bullet), f_body, inner_w - 40, max_lines=4)
                for wln in wrapped:
                    if y > h - pad - 140:
                        break
                    draw.text((pad + 92, y), wln, font=f_body, fill=ink_rgb)
                    y += 52
                y += 20

            draw.line([pad + 56, h - pad - 104, w - pad - 56, h - pad - 104], fill=line_rgb, width=2)
            draw.text((pad + 56, h - pad - 82), str(card.get("footer") or "获客空间 · 本机工坊"), font=f_foot, fill=muted_rgb)

            out_file, fw, fh = self._save_card_image(
                img,
                output_dir,
                f"card-{idx:02d}",
                target_size=target_size,
                image_format=image_format,
                jpeg_quality=jpeg_quality,
                max_file_mb=max_file_mb,
            )
            registered.append(
                self.assets.register(
                    out_file,
                    job_id=job_id,
                    modality="image",
                    title=f"图文卡片 第 {idx} 页",
                    width=fw,
                    height=fh,
                )
            )
        return {"registered_outputs": registered}

    def _op_render_storyboard_frames(self, params: dict[str, Any], scratch_dir: Path) -> dict[str, Any]:
        from PIL import Image, ImageDraw, ImageOps

        w = int(params.get("width") or 720)
        h = int(params.get("height") or 1280)
        theme = params.get("theme") or {}
        bg_rgb = _hex_to_rgb(theme.get("bg"), (12, 15, 41))
        panel_rgb = _hex_to_rgb(theme.get("panel"), (30, 25, 48))
        ink_rgb = _hex_to_rgb(theme.get("ink"), (255, 255, 255))
        accent_rgb = _hex_to_rgb(theme.get("accent"), (255, 174, 63))
        sec_rgb = _hex_to_rgb(theme.get("secondary"), (56, 189, 248))
        slides = params.get("slides") or []
        hero_path = Path(str(params.get("hero_image") or "")) if params.get("hero_image") else None
        font_scale = max(0.8, min(1.35, float(params.get("font_scale") or 1.0)))
        safe_area = str(params.get("safe_area") or "none")
        # Scale all typography & spacing smoothly across 480p demo, 720p, 1080p, and 2K
        res_scale = min(w, h) / 720.0
        eff_scale = font_scale * res_scale
        bottom_safe_extra = int(h * 0.12) if (safe_area == "douyin" and h > w) else (
            int(h * 0.08) if (safe_area in ("xiaohongshu", "channels") and h > w) else 0
        )

        frames_dir = scratch_dir / "frames"
        frames_dir.mkdir(parents=True, exist_ok=True)
        manifest_items: list[dict[str, Any]] = []

        for idx, slide in enumerate(slides, start=1):
            img = Image.new("RGB", (w, h), bg_rgb)
            draw = ImageDraw.Draw(img)
            pad = int(min(w, h) * 0.06)

            # Top progress bar
            bar_w = w - 2 * pad
            bar_h = max(6, int(10 * res_scale))
            draw.rounded_rectangle([pad, pad, pad + bar_w, pad + bar_h], radius=max(3, bar_h // 2), fill=panel_rgb)
            fill_w = max(24, int(bar_w * idx / max(1, len(slides))))
            draw.rounded_rectangle([pad, pad, pad + fill_w, pad + bar_h], radius=max(3, bar_h // 2), fill=accent_rgb)

            # Main content card (respecting platform bottom safe area)
            top_y = pad + int(36 * res_scale)
            cap_box_h = int(126 * res_scale)
            bot_y = h - pad - bottom_safe_extra - cap_box_h - int(24 * res_scale)
            card_r = max(14, int(24 * res_scale))
            draw.rounded_rectangle([pad, top_y, w - pad, bot_y], radius=card_r, fill=panel_rgb, outline=accent_rgb, width=max(2, int(3 * res_scale)))

            f_tag = _load_cjk_font(max(14, int(26 * eff_scale)), self.plugin_mgr)
            f_head = _load_cjk_font(max(22, int((46 if w <= h else 50) * eff_scale)), self.plugin_mgr)
            f_body = _load_cjk_font(max(16, int((30 if w <= h else 32) * eff_scale)), self.plugin_mgr)
            f_cap = _load_cjk_font(max(16, int(30 * eff_scale)), self.plugin_mgr)

            in_pad = int(36 * res_scale)
            draw.rounded_rectangle([pad + in_pad, top_y + in_pad, pad + in_pad + int(204 * res_scale), top_y + in_pad + int(46 * res_scale)], radius=int(18 * res_scale), fill=sec_rgb)
            draw.text((pad + in_pad + int(18 * res_scale), top_y + in_pad + int(8 * res_scale)), str(slide.get("tag") or f"分镜 {idx}")[:10], font=f_tag, fill=(10, 14, 24))

            inner_w = w - 2 * pad - 2 * in_pad
            y = top_y + int(114 * res_scale)
            for ln in _wrap_text(draw, str(slide.get("heading") or ""), f_head, inner_w, max_lines=3):
                draw.text((pad + in_pad, y), ln, font=f_head, fill=accent_rgb)
                y += int(62 * eff_scale)
            y += int(16 * res_scale)

            if idx == 1 and hero_path and hero_path.is_file():
                try:
                    with Image.open(hero_path) as hi:
                        img_h = min(int(300 * res_scale), int((bot_y - y) * 0.48))
                        if img_h >= int(100 * res_scale):
                            fitted = ImageOps.fit(hi.convert("RGB"), (inner_w, img_h))
                            img.paste(fitted, (pad + in_pad, y))
                            y += img_h + int(24 * res_scale)
                except Exception:
                    pass

            for line in slide.get("lines") or []:
                if y > bot_y - int(70 * res_scale):
                    break
                for wln in _wrap_text(draw, f"• {line}", f_body, inner_w, max_lines=3):
                    if y > bot_y - int(48 * res_scale):
                        break
                    draw.text((pad + in_pad, y), wln, font=f_body, fill=ink_rgb)
                    y += int(44 * eff_scale)
                y += int(14 * res_scale)

            # Bottom subtitle bar (positioned above Douyin/XHS safe area!)
            cap_y = bot_y + int(20 * res_scale)
            cap_bottom = h - pad - bottom_safe_extra
            draw.rounded_rectangle([pad, cap_y, w - pad, cap_bottom], radius=int(16 * res_scale), fill=panel_rgb, outline=sec_rgb, width=max(1, int(2 * res_scale)))
            cap_lines = _wrap_text(draw, str(slide.get("caption") or slide.get("heading") or ""), f_cap, w - 2 * pad - int(40 * res_scale), max_lines=2)
            cy = cap_y + int(22 * res_scale)
            for cln in cap_lines:
                draw.text((pad + int(20 * res_scale), cy), cln, font=f_cap, fill=ink_rgb)
                cy += int(42 * eff_scale)

            frame_file = frames_dir / f"slide-{idx:03d}.png"
            img.save(frame_file, format="PNG")
            manifest_items.append({
                "path": str(frame_file),
                "duration_sec": float(slide.get("duration_sec") or 3.0),
            })

        manifest_file = scratch_dir / "frames_manifest.json"
        manifest_file.write_text(json.dumps(manifest_items, ensure_ascii=False), encoding="utf-8")
        return {"frames_manifest": str(manifest_file), "frame_count": len(manifest_items)}

    def _run_ffmpeg(
        self,
        args: list[str],
        *,
        ffmpeg_bin: Path,
        pack_dir: Path,
        cancel_ev: threading.Event,
        timeout: int = 240,
    ) -> subprocess.CompletedProcess[str]:
        env = self.plugin_mgr.isolated_env([pack_dir])
        cmd = [str(ffmpeg_bin), *args]
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
            env=env,
            **_subprocess_kwargs(low_priority=True),
        )
        deadline = time.monotonic() + timeout
        while proc.poll() is None:
            if cancel_ev.is_set():
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                raise RuntimeError("视频编码任务已被取消")
            if time.monotonic() > deadline:
                proc.kill()
                raise RuntimeError("本机 FFmpeg 编码超时")
            time.sleep(0.25)
        out, err = proc.communicate()
        return subprocess.CompletedProcess(cmd, proc.returncode, out, err)

    def _op_assemble_video(
        self,
        job_id: str,
        params: dict[str, Any],
        scratch_dir: Path,
        output_dir: Path,
        cancel_ev: threading.Event,
    ) -> dict[str, Any]:
        resolved = self.plugin_mgr.resolve_entry("pack-media-core", "ffmpeg")
        if not resolved:
            raise RuntimeError("隔离插件包 pack-media-core 未安装或缺少 ffmpeg")
        _, ffmpeg_bin = resolved
        pack_dir = ffmpeg_bin.parents[1]

        manifest_path = Path(str(params.get("frames_manifest") or ""))
        if not manifest_path.is_file():
            raise RuntimeError("分镜帧清单缺失")
        items = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not items:
            raise RuntimeError("分镜帧清单为空")

        fast_ffmpeg = os.environ.get("ACQUISITION_TEST_FAST_FFMPEG") == "1"
        concat_file = scratch_dir / "concat.txt"
        lines: list[str] = []
        total_dur = 0.0
        enc_total_dur = 0.0
        for item in items:
            fpath = Path(str(item["path"])).as_posix().replace("'", "'\\''")
            dur = max(0.5, float(item.get("duration_sec") or 3.0))
            enc_dur = min(dur, 0.35) if fast_ffmpeg else dur
            total_dur += dur
            enc_total_dur += enc_dur
            lines.append(f"file '{fpath}'")
            lines.append(f"duration {enc_dur:.3f}")
        # FFmpeg concat demuxer requires repeating the final file entry
        last_path = Path(str(items[-1]["path"])).as_posix().replace("'", "'\\''")
        lines.append(f"file '{last_path}'")
        concat_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

        fps = int(params.get("fps") or 24)
        enc_fps = min(fps, 6) if fast_ffmpeg else fps
        w = int(params.get("width") or 720)
        h = int(params.get("height") or 1280)
        crf = str(max(15, min(35, int(params.get("crf") or 20))))
        ff_preset = str(params.get("ffmpeg_preset") or "veryfast")
        if ff_preset not in ("ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow"):
            ff_preset = "veryfast"
        if fast_ffmpeg:
            ff_preset = "ultrafast"
        render_tier = str(params.get("render_tier") or "final")
        target_br = int(params.get("target_bitrate_kbps") or (650 if render_tier == "demo" else 4500))
        max_file_mb = params.get("max_file_mb")
        if max_file_mb and total_dur > 0:
            ceil_kbps = max(250, int((float(max_file_mb) * 8192.0 * 0.88) / total_dur) - 96)
            target_br = min(target_br, ceil_kbps)
        threads = "2" if fast_ffmpeg else str(max(2, int((os.cpu_count() or 4) * 0.6)))
        scale_flags = "fast_bilinear" if fast_ffmpeg else "lanczos"
        out_mp4 = output_dir / ("demo-preview.mp4" if render_tier == "demo" else "video.mp4")

        encoders = []
        if (not fast_ffmpeg) and params.get("prefer_hw_encode") and render_tier != "demo" and current_platform_key().startswith("macos"):
            encoders.append(["-c:v", "h264_videotoolbox", "-b:v", f"{target_br}k"])
        x264_flags = ["-c:v", "libx264", "-preset", ff_preset, "-crf", crf, "-maxrate", f"{target_br}k", "-bufsize", f"{target_br * 2}k"]
        encoders.append(x264_flags)

        audio_flags = ["-c:a", "aac", "-ac", "1", "-b:a", "32k"] if render_tier == "demo" else ["-c:a", "aac", "-b:a", "96k"]
        last_err = ""
        encoded_ok = False
        for enc_flags in encoders:
            ff_args = [
                "-y", "-hide_banner", "-loglevel", "error",
                "-f", "concat", "-safe", "0", "-i", str(concat_file),
                "-f", "lavfi", "-i", f"anullsrc=r=44100:cl={'mono' if render_tier == 'demo' else 'stereo'}:d={enc_total_dur:.3f}",
                "-threads", threads,
                "-vf", f"fps={enc_fps},scale={w}:{h}:flags={scale_flags},format=yuv420p",
                *enc_flags,
                "-pix_fmt", "yuv420p",
                "-colorspace", "bt709",
                *audio_flags,
                "-shortest", "-movflags", "+faststart",
                str(out_mp4),
            ]
            res = self._run_ffmpeg(ff_args, ffmpeg_bin=ffmpeg_bin, pack_dir=pack_dir, cancel_ev=cancel_ev)
            if res.returncode == 0 and out_mp4.is_file() and out_mp4.stat().st_size > 0:
                encoded_ok = True
                break
            last_err = (res.stderr or "")[-400:]
        if not encoded_ok:
            raise RuntimeError(f"本机 FFmpeg 视频合成失败: {last_err}")

        registered: list[dict[str, Any]] = [
            self.assets.register(
                out_mp4,
                job_id=job_id,
                modality="video",
                title="本机合成视频成片",
                width=w,
                height=h,
                duration_sec=round(total_dur, 2),
            )
        ]

        if params.get("extract_cover", True):
            cover_path = output_dir / "cover.png"
            shutil.copyfile(Path(str(items[0]["path"])), cover_path)
            registered.append(
                self.assets.register(
                    cover_path,
                    job_id=job_id,
                    modality="image",
                    title="视频封面",
                    width=w,
                    height=h,
                )
            )
        return {"video_path": str(out_mp4), "registered_outputs": registered}

    def _op_video_polish(
        self,
        job_id: str,
        params: dict[str, Any],
        scratch_dir: Path,
        output_dir: Path,
        cancel_ev: threading.Event,
    ) -> dict[str, Any]:
        from PIL import Image, ImageDraw

        resolved = self.plugin_mgr.resolve_entry("pack-media-core", "ffmpeg")
        if not resolved:
            raise RuntimeError("隔离插件包 pack-media-core 未安装或缺少 ffmpeg")
        _, ffmpeg_bin = resolved
        pack_dir = ffmpeg_bin.parents[1]

        in_file = Path(str(params.get("input_file") or ""))
        if not in_file.is_file():
            raise RuntimeError(f"待加工视频文件不存在: {in_file}")

        fast_ffmpeg = os.environ.get("ACQUISITION_TEST_FAST_FFMPEG") == "1"
        w = int(params.get("width") or 720)
        h = int(params.get("height") or 1280)
        fps = int(params.get("fps") or 24)
        enc_fps = min(fps, 6) if fast_ffmpeg else fps
        crf = str(max(15, min(35, int(params.get("crf") or 20))))
        ff_preset = str(params.get("ffmpeg_preset") or "veryfast")
        if ff_preset not in ("ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow"):
            ff_preset = "veryfast"
        if fast_ffmpeg:
            ff_preset = "ultrafast"
        render_tier = str(params.get("render_tier") or "final")
        target_br = int(params.get("target_bitrate_kbps") or (650 if render_tier == "demo" else 4500))
        banner_title = str(params.get("banner_title") or "").strip()
        accent_rgb = _hex_to_rgb(params.get("accent_color"), (255, 174, 63))
        threads = "2" if fast_ffmpeg else str(max(2, int((os.cpu_count() or 4) * 0.6)))
        out_mp4 = output_dir / ("polished-demo.mp4" if render_tier == "demo" else "polished.mp4")

        # Render transparent title banner with Pillow (scaled cleanly to target width)
        banner_png = scratch_dir / "banner.png"
        b_scale = w / 720.0
        banner_h = max(72, int(128 * b_scale))
        banner = Image.new("RGBA", (w, banner_h), (12, 16, 28, 210))
        bdraw = ImageDraw.Draw(banner)
        bdraw.rectangle([0, banner_h - max(4, int(6 * b_scale)), w, banner_h], fill=(*accent_rgb, 255))
        if banner_title:
            f_title = _load_cjk_font(max(18, int(38 * b_scale)), self.plugin_mgr)
            lines = _wrap_text(bdraw, banner_title, f_title, w - int(72 * b_scale), max_lines=2)
            ty = int((20 if len(lines) > 1 else 40) * b_scale)
            for ln in lines:
                bdraw.text((int(36 * b_scale), ty), ln, font=f_title, fill=(255, 255, 255, 255))
                ty += int(46 * b_scale)
        banner.save(banner_png, format="PNG")

        filter_complex = (
            f"[0:v]fps={enc_fps},scale={w}:{h}:force_original_aspect_ratio=decrease,"
            f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=#0B1020,setsar=1[base];"
            f"[base][1:v]overlay=0:0,format=yuv420p[v]"
        )
        ff_args = [
            "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(in_file),
            "-i", str(banner_png),
            "-threads", threads,
            "-filter_complex", filter_complex,
            "-map", "[v]", "-map", "0:a?",
            "-c:v", "libx264", "-preset", ff_preset, "-crf", crf,
            "-maxrate", f"{target_br}k", "-bufsize", f"{target_br * 2}k",
            "-pix_fmt", "yuv420p", "-colorspace", "bt709",
            "-c:a", "aac", "-b:a", "96k",
            "-movflags", "+faststart",
            str(out_mp4),
        ]
        res = self._run_ffmpeg(ff_args, ffmpeg_bin=ffmpeg_bin, pack_dir=pack_dir, cancel_ev=cancel_ev)
        if res.returncode != 0 or not out_mp4.is_file():
            raise RuntimeError(f"本机 FFmpeg 视频二次加工失败: {(res.stderr or '')[-400:]}")

        registered: list[dict[str, Any]] = [
            self.assets.register(
                out_mp4,
                job_id=job_id,
                modality="video",
                title=f"{banner_title or '视频二次加工'}（成片）",
                width=w,
                height=h,
            )
        ]

        if params.get("extract_cover", True):
            cover_png = output_dir / "cover.png"
            cov_res = self._run_ffmpeg(
                ["-y", "-hide_banner", "-loglevel", "error", "-i", str(out_mp4), "-frames:v", "1", str(cover_png)],
                ffmpeg_bin=ffmpeg_bin,
                pack_dir=pack_dir,
                cancel_ev=cancel_ev,
                timeout=30,
            )
            if cov_res.returncode == 0 and cover_png.is_file():
                registered.append(
                    self.assets.register(
                        cover_png,
                        job_id=job_id,
                        modality="image",
                        title="抽取视频封面",
                        width=w,
                        height=h,
                    )
                )
        return {"video_path": str(out_mp4), "registered_outputs": registered}

    def _op_media_probe(self, params: dict[str, Any]) -> dict[str, Any]:
        target = Path(str(params.get("input_file") or ""))
        if not target.is_file():
            raise RuntimeError(f"媒体探测目标不存在: {target}")
        resolved = self.plugin_mgr.resolve_entry("pack-media-core", "ffprobe")
        if resolved:
            _, ffprobe_bin = resolved
            pack_dir = ffprobe_bin.parents[1]
            proc = subprocess.run(
                [
                    str(ffprobe_bin), "-v", "error", "-print_format", "json",
                    "-show_format", "-show_streams", str(target),
                ],
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
                env=self.plugin_mgr.isolated_env([pack_dir]),
                **_subprocess_kwargs(low_priority=False),
            )
            if proc.returncode == 0 and proc.stdout.strip():
                try:
                    data = json.loads(proc.stdout)
                    v_stream = next((s for s in (data.get("streams") or []) if s.get("codec_type") == "video"), {})
                    fmt = data.get("format") or {}
                    dur = fmt.get("duration") or v_stream.get("duration")
                    return {
                        "ok": True,
                        "size_bytes": target.stat().st_size,
                        "width": int(v_stream["width"]) if v_stream.get("width") else None,
                        "height": int(v_stream["height"]) if v_stream.get("height") else None,
                        "codec": v_stream.get("codec_name") or "",
                        "duration_sec": round(float(dur), 2) if dur else None,
                    }
                except Exception:
                    pass

        # Fallback: parse `ffmpeg -hide_banner -i <target>` stderr when pack-media-core bundles static ffmpeg without ffprobe
        ff_resolved = self.plugin_mgr.resolve_entry("pack-media-core", "ffmpeg")
        if ff_resolved:
            _, ffmpeg_bin = ff_resolved
            ff_env = self.plugin_mgr.isolated_env([ffmpeg_bin.parents[1]])
        else:
            sys_ff = shutil.which("ffmpeg")
            ffmpeg_bin = Path(sys_ff) if sys_ff else None
            ff_env = None
        if ffmpeg_bin is not None:
            try:
                proc = subprocess.run(
                    [str(ffmpeg_bin), "-hide_banner", "-i", str(target)],
                    capture_output=True,
                    text=True,
                    errors="replace",
                    timeout=20,
                    check=False,
                    env=ff_env,
                    **_subprocess_kwargs(low_priority=False),
                )
                stderr = proc.stderr or ""
                width = None
                height = None
                codec = ""
                duration_sec = None
                m_dur = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", stderr)
                if m_dur:
                    duration_sec = round(
                        int(m_dur.group(1)) * 3600 + int(m_dur.group(2)) * 60 + float(m_dur.group(3)),
                        2,
                    )
                m_vid = re.search(r"Video:\s*([A-Za-z0-9_.-]+).*?,\s*(\d{2,5})x(\d{2,5})(?:\s|,|\[)", stderr)
                if m_vid:
                    codec = m_vid.group(1).lower()
                    width = int(m_vid.group(2))
                    height = int(m_vid.group(3))
                if width or height or codec or duration_sec is not None:
                    return {
                        "ok": True,
                        "size_bytes": target.stat().st_size,
                        "width": width,
                        "height": height,
                        "codec": codec,
                        "duration_sec": duration_sec,
                    }
            except Exception:
                pass
        return {"ok": True, "size_bytes": target.stat().st_size}

    def _select_eligible_browser(self, min_major: int = 120) -> str | None:
        browsers = _probe_system_browsers()
        eligible = [b for b in browsers if b.get("eligible") and (b.get("major") is None or int(b["major"]) >= min_major)]
        if not eligible:
            return None
        eligible.sort(key=lambda b: int(b.get("major") or 0), reverse=True)
        return str(eligible[0]["path"])

    def _select_render_browser(self, min_major: int = 120) -> tuple[str, bool] | None:
        """Select host Chrome/Edge (>=min_major) first; fall back to isolated portable chrome-headless-shell pack."""
        host_bin = self._select_eligible_browser(min_major=min_major)
        if host_bin:
            return host_bin, False
        portable = self.plugin_mgr.resolve_entry("pack-browser-shell", "browser_bin")
        if portable:
            return str(portable[1]), True
        return None

    def _render_html_to_png(
        self,
        *,
        html_content: str,
        width: int,
        height: int,
        out_png: Path,
        scratch_dir: Path,
        cancel_ev: threading.Event,
    ) -> str:
        """Render one-shot HTML into PNG via host Chrome/Edge or portable chrome-headless-shell, then shred temp HTML."""
        self._check_cancelled(cancel_ev)
        tmp_html = scratch_dir / f"render-{secrets.token_hex(6)}.html"
        profile_dir = scratch_dir / f"chrome-profile-{secrets.token_hex(4)}"
        tmp_html.write_text(str(html_content or ""), encoding="utf-8")
        try:
            selected = self._select_render_browser(min_major=120)
            if selected:
                browser_bin, is_portable_shell = selected
                profile_dir.mkdir(parents=True, exist_ok=True)
                headless_flag = "--headless" if is_portable_shell else "--headless=new"
                cmd = [
                    browser_bin,
                    headless_flag,
                    "--disable-gpu",
                    "--no-sandbox",
                    "--hide-scrollbars",
                    "--no-first-run",
                    "--disable-extensions",
                    "--disable-background-networking",
                    "--force-device-scale-factor=1",
                    f"--window-size={width},{height}",
                    f"--user-data-dir={profile_dir}",
                    f"--screenshot={out_png}",
                    tmp_html.resolve().as_uri(),
                ]
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    errors="replace",
                    timeout=45,
                    check=False,
                    **_subprocess_kwargs(low_priority=True),
                )
                if proc.returncode == 0 and out_png.is_file() and out_png.stat().st_size > 512:
                    # Ensure exact target pixel dimensions (headless screenshot may include tiny viewport padding)
                    from PIL import Image

                    with Image.open(out_png) as im:
                        if im.size != (width, height):
                            im.convert("RGB").crop((0, 0, min(im.width, width), min(im.height, height))).resize(
                                (width, height)
                            ).save(out_png, format="PNG")
                    return "portable_headless_shell" if is_portable_shell else "headless_chrome"

            # Deterministic fallback if host has no Chrome/Edge (e.g., minimal CI container)
            from PIL import Image, ImageDraw

            plain = re.sub(r"<style[^>]*>.*?</style>", "", str(html_content or ""), flags=re.S | re.I)
            plain = re.sub(r"<[^>]+>", "\n", plain)
            lines = [ln.strip() for ln in plain.splitlines() if ln.strip()][:8]
            img = Image.new("RGB", (width, height), (246, 242, 234))
            draw = ImageDraw.Draw(img)
            f_head = _load_cjk_font(48, self.plugin_mgr)
            f_body = _load_cjk_font(32, self.plugin_mgr)
            y = 90
            for i, ln in enumerate(lines):
                f = f_head if i == 0 else f_body
                for wln in _wrap_text(draw, ln, f, width - 160, max_lines=3):
                    draw.text((80, y), wln, font=f, fill=(24, 22, 19))
                    y += 62 if i == 0 else 48
            img.save(out_png, format="PNG")
            return "pillow_fallback"
        finally:
            # Best-effort anti-extraction: overwrite & remove temporary HTML immediately after render
            try:
                if tmp_html.is_file():
                    tmp_html.write_text("", encoding="utf-8")
                    tmp_html.unlink(missing_ok=True)
            except OSError:
                pass
            shutil.rmtree(profile_dir, ignore_errors=True)

    def _op_render_html_snapshot(
        self,
        job_id: str,
        params: dict[str, Any],
        scratch_dir: Path,
        output_dir: Path,
        cancel_ev: threading.Event,
    ) -> dict[str, Any]:
        w = int(params.get("width") or 1080)
        h = int(params.get("height") or 1440)
        out_name = re.sub(r"[^A-Za-z0-9._-]", "", str(params.get("output_name") or "snapshot.png")) or "snapshot.png"
        if not out_name.lower().endswith(".png"):
            out_name += ".png"
        out_png = output_dir / out_name
        engine = self._render_html_to_png(
            html_content=str(params.get("html") or ""),
            width=w,
            height=h,
            out_png=out_png,
            scratch_dir=scratch_dir,
            cancel_ev=cancel_ev,
        )
        reg = self.assets.register(
            out_png,
            job_id=job_id,
            modality="image",
            title=str(params.get("title") or out_name),
            width=w,
            height=h,
        )
        return {"engine": engine, "image_path": str(out_png), "registered_outputs": [reg]}

    def _op_render_html_frames(
        self,
        params: dict[str, Any],
        scratch_dir: Path,
        cancel_ev: threading.Event,
    ) -> dict[str, Any]:
        w = int(params.get("width") or 1280)
        h = int(params.get("height") or 720)
        slides = params.get("slides") or []
        frames_dir = scratch_dir / "html_frames"
        frames_dir.mkdir(parents=True, exist_ok=True)
        manifest_items: list[dict[str, Any]] = []
        engines: list[str] = []
        for idx, slide in enumerate(slides, start=1):
            out_png = frames_dir / f"html-slide-{idx:03d}.png"
            eng = self._render_html_to_png(
                html_content=str(slide.get("html") or ""),
                width=w,
                height=h,
                out_png=out_png,
                scratch_dir=scratch_dir,
                cancel_ev=cancel_ev,
            )
            engines.append(eng)
            manifest_items.append({
                "path": str(out_png),
                "duration_sec": float(slide.get("duration_sec") or 2.5),
            })
        manifest_file = scratch_dir / "html_frames_manifest.json"
        manifest_file.write_text(json.dumps(manifest_items, ensure_ascii=False), encoding="utf-8")
        return {"frames_manifest": str(manifest_file), "frame_count": len(manifest_items), "engines": list(set(engines))}

    def _op_extract_audio(
        self,
        params: dict[str, Any],
        scratch_dir: Path,
        cancel_ev: threading.Event,
    ) -> dict[str, Any]:
        resolved = self.plugin_mgr.resolve_entry("pack-media-core", "ffmpeg")
        if not resolved:
            raise RuntimeError("隔离插件包 pack-media-core 未安装或缺少 ffmpeg")
        _, ffmpeg_bin = resolved
        pack_dir = ffmpeg_bin.parents[1]
        in_file = Path(str(params.get("input_file") or ""))
        if not in_file.is_file():
            raise RuntimeError(f"待抽音轨文件不存在: {in_file}")
        sr = int(params.get("sample_rate") or 16000)
        out_wav = scratch_dir / "extracted_audio.wav"
        res = self._run_ffmpeg(
            ["-y", "-hide_banner", "-loglevel", "error", "-i", str(in_file), "-vn", "-ac", "1", "-ar", str(sr), "-c:a", "pcm_s16le", str(out_wav)],
            ffmpeg_bin=ffmpeg_bin,
            pack_dir=pack_dir,
            cancel_ev=cancel_ev,
            timeout=120,
        )
        if res.returncode != 0 or not out_wav.is_file():
            raise RuntimeError(f"本机抽音轨失败: {(res.stderr or '')[-300:]}")
        return {"audio_path": str(out_wav), "size_bytes": out_wav.stat().st_size, "sample_rate": sr}

    def _op_asr_transcribe(
        self,
        job_id: str,
        params: dict[str, Any],
        output_dir: Path,
        cancel_ev: threading.Event,
    ) -> dict[str, Any]:
        audio_path = Path(str(params.get("audio_file") or params.get("input_file") or ""))
        if not audio_path.is_file():
            raise RuntimeError(f"待转写音频文件不存在: {audio_path}")
        duration_sec = _read_wav_duration_sec(audio_path)

        transcript_text = ""
        asr_engine = "audio_extracted_no_local_asr_pack"
        resolved = self.plugin_mgr.resolve_entry("pack-asr-local", "whisper_cli")
        model_entry = self.plugin_mgr.resolve_entry("pack-asr-local", "model")
        if resolved and model_entry:
            _, cli_bin = resolved
            _, model_path = model_entry
            pack_dir = cli_bin.parents[1]
            self._check_cancelled(cancel_ev)
            proc = subprocess.run(
                [str(cli_bin), "-m", str(model_path), "-l", str(params.get("language") or "zh"), "-nt", "-f", str(audio_path)],
                capture_output=True,
                text=True,
                errors="replace",
                timeout=300,
                check=False,
                env=self.plugin_mgr.isolated_env([pack_dir]),
                **_subprocess_kwargs(low_priority=True),
            )
            if proc.returncode == 0 and proc.stdout.strip():
                transcript_text = proc.stdout.strip()
                asr_engine = "whisper.cpp"

        if not transcript_text:
            transcript_text = (
                f"【本机音频抽取已完成】音频时长 {duration_sec} 秒（16kHz 单声道 WAV，零原视频上传）。\n"
                "当前节点未安装 pack-asr-local（whisper.cpp 离线模型包），已保留纯净音轨供后续转写。"
            )

        out_txt = output_dir / "transcript.txt"
        out_txt.write_text(transcript_text, encoding="utf-8")
        reg = self.assets.register(out_txt, job_id=job_id, modality="text", title="本机抽取逐字稿")
        reg["text"] = transcript_text
        reg["duration_sec"] = duration_sec
        return {"text": transcript_text, "engine": asr_engine, "duration_sec": duration_sec, "registered_outputs": [reg]}

    def _resolve_ffmpeg_for_timeline(self) -> tuple[Path, list[Path]]:
        resolved = self.plugin_mgr.resolve_entry("pack-media-core", "ffmpeg")
        if resolved:
            _, ffmpeg_bin = resolved
            return ffmpeg_bin, [ffmpeg_bin.parents[1]]
        sys_ff = shutil.which("ffmpeg")
        if sys_ff:
            return Path(sys_ff).resolve(), []
        try:
            import imageio_ffmpeg

            bundled = Path(imageio_ffmpeg.get_ffmpeg_exe()).resolve()
            if bundled.is_file():
                return bundled, []
        except Exception:
            pass
        raise RuntimeError("隔离插件包 pack-media-core 未安装且系统缺少 ffmpeg")

    def _safe_extract_bundle(self, archive: Path, dest_dir: Path) -> None:
        if dest_dir.exists():
            shutil.rmtree(dest_dir, ignore_errors=True)
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest_real = dest_dir.resolve()
        with tarfile.open(archive, "r:*") as tar:
            for member in tar.getmembers():
                if member.issym() or member.islnk() or member.isdev():
                    raise ValueError(f"安全校验拒绝：舞台包包含不允许的链接或设备项 {member.name}")
                rel = Path(member.name)
                if rel.is_absolute() or ".." in rel.parts:
                    raise ValueError(f"安全校验拒绝：舞台包路径越界 {member.name}")
                target = (dest_real / rel).resolve()
                if not str(target).startswith(str(dest_real)):
                    raise ValueError(f"安全校验拒绝：舞台包目标越界 {member.name}")
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                elif member.isfile():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    src_fh = tar.extractfile(member)
                    if src_fh is None:
                        continue
                    with src_fh, target.open("wb") as out_fh:
                        shutil.copyfileobj(src_fh, out_fh)

    def _launch_cdp_browser(
        self,
        *,
        browser_bin: str,
        is_portable_shell: bool,
        width: int,
        height: int,
        profile_dir: Path,
        use_gpu: bool,
        cancel_ev: threading.Event,
    ) -> tuple[subprocess.Popen, _MinimalCDPClient]:
        profile_dir.mkdir(parents=True, exist_ok=True)
        headless_flag = "--headless" if is_portable_shell else "--headless=new"
        cmd = [
            browser_bin,
            headless_flag,
            "--remote-debugging-port=0",
            "--remote-allow-origins=*",
            f"--user-data-dir={profile_dir}",
            f"--window-size={width},{height}",
            "--force-device-scale-factor=1",
            "--hide-scrollbars",
            "--mute-audio",
            "--no-first-run",
            "--disable-extensions",
            "--disable-background-networking",
            "--disable-background-timer-throttling",
            "--disable-renderer-backgrounding",
            "--disable-dev-shm-usage",
            "--font-render-hinting=none",
            "--no-sandbox",
            "--disable-setuid-sandbox",
        ]
        if not use_gpu:
            cmd.extend(["--disable-gpu", "--enable-unsafe-swiftshader"])

        popen_kwargs = _subprocess_kwargs(low_priority=True)
        if os.name == "nt":
            popen_kwargs["creationflags"] = popen_kwargs.get("creationflags", 0) | getattr(
                subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200
            )
        else:
            popen_kwargs["start_new_session"] = True
            popen_kwargs.pop("preexec_fn", None)

        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
            **popen_kwargs,
        )

        port_holder: dict[str, Any] = {"port": None, "stderr_tail": []}

        def _read_stderr() -> None:
            assert proc.stderr is not None
            for line in proc.stderr:
                port_holder["stderr_tail"].append(line.strip())
                if len(port_holder["stderr_tail"]) > 25:
                    port_holder["stderr_tail"].pop(0)
                if port_holder["port"] is None:
                    m = re.search(r"ws://(?:127\.0\.0\.1|localhost):(\d+)/", line)
                    if m:
                        port_holder["port"] = int(m.group(1))

        t_err = threading.Thread(target=_read_stderr, name="cdp-stderr-pump", daemon=True)
        t_err.start()

        active_port_file = profile_dir / "DevToolsActivePort"
        deadline = time.monotonic() + 25.0
        cdp_port: int | None = None
        while time.monotonic() < deadline:
            if cancel_ev.is_set():
                _kill_process_tree(proc)
                raise RuntimeError("视频渲染任务已被取消")
            if proc.poll() is not None:
                tail = " | ".join(port_holder["stderr_tail"][-6:])
                raise RuntimeError(f"无头浏览器启动失败 (code={proc.returncode}): {tail[-300:]}")
            if port_holder["port"]:
                cdp_port = int(port_holder["port"])
                break
            if active_port_file.is_file():
                try:
                    lines = active_port_file.read_text(encoding="utf-8", errors="ignore").splitlines()
                    if lines and lines[0].strip().isdigit():
                        cdp_port = int(lines[0].strip())
                        break
                except OSError:
                    pass
            time.sleep(0.08)

        if not cdp_port:
            tail = " | ".join(port_holder["stderr_tail"][-6:])
            _kill_process_tree(proc)
            raise RuntimeError(f"无头浏览器 CDP 端口探测超时: {tail[-300:]}")

        ws_url = ""
        list_deadline = time.monotonic() + 12.0
        while time.monotonic() < list_deadline and not ws_url:
            if cancel_ev.is_set():
                _kill_process_tree(proc)
                raise RuntimeError("视频渲染任务已被取消")
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{cdp_port}/json/list", timeout=3) as resp:
                    targets = json.loads(resp.read().decode("utf-8", errors="replace"))
                    if isinstance(targets, list):
                        for t in targets:
                            if isinstance(t, dict) and t.get("type") == "page" and t.get("webSocketDebuggerUrl"):
                                ws_url = str(t["webSocketDebuggerUrl"])
                                break
            except Exception:
                pass
            if not ws_url:
                for method in ("PUT", "GET"):
                    try:
                        req = urllib.request.Request(f"http://127.0.0.1:{cdp_port}/json/new?about:blank", method=method)
                        with urllib.request.urlopen(req, timeout=3) as resp:
                            t = json.loads(resp.read().decode("utf-8", errors="replace"))
                            if isinstance(t, dict) and t.get("webSocketDebuggerUrl"):
                                ws_url = str(t["webSocketDebuggerUrl"])
                                break
                    except Exception:
                        continue
            if not ws_url:
                time.sleep(0.12)

        if not ws_url:
            _kill_process_tree(proc)
            raise RuntimeError("无法获取无头浏览器页面 CDP WebSocket 地址")

        try:
            cdp = _MinimalCDPClient(ws_url, timeout=60.0)
        except Exception:
            _kill_process_tree(proc)
            raise
        return proc, cdp

    def _is_frame_pure_black(self, frame_bytes: bytes) -> bool:
        try:
            from PIL import Image, ImageStat

            with Image.open(BytesIO(frame_bytes)) as im:
                stat = ImageStat.Stat(im.convert("RGB"))
                return max(stat.extrema[0][1], stat.extrema[1][1], stat.extrema[2][1]) <= 2
        except Exception:
            return False

    def _render_timeline_covers(
        self,
        *,
        job_id: str,
        video_path: Path,
        duration: float,
        cover_cfg: dict[str, Any],
        engine_preset: dict[str, Any],
        ffmpeg_bin: Path,
        ffmpeg_pack_dirs: list[Path],
        output_dir: Path,
    ) -> list[dict[str, Any]]:
        from PIL import Image, ImageDraw, ImageOps

        ratios = [r for r in (cover_cfg.get("ratios") or ["portrait", "landscape"]) if r in ("portrait", "landscape")]
        if not ratios:
            return []
        at_sec_raw = cover_cfg.get("at_sec")
        if isinstance(at_sec_raw, (int, float)) and at_sec_raw >= 0:
            at = max(0.2, min(max(0.2, duration - 0.3), float(at_sec_raw)))
        else:
            at_ratio = float(cover_cfg.get("at_ratio") or engine_preset["cover_at_ratio"])
            at = max(0.3, min(max(0.3, duration - 0.5), duration * at_ratio))
        crop_ratio = max(0.5, min(1.0, float(cover_cfg.get("crop_height_ratio") or engine_preset["cover_crop_height_ratio"])))
        env = self.plugin_mgr.isolated_env(ffmpeg_pack_dirs) if ffmpeg_pack_dirs else None
        proc = subprocess.run(
            [
                str(ffmpeg_bin), "-v", "error", "-nostdin", "-ss", f"{at:.2f}",
                "-i", str(video_path), "-frames:v", "1",
                "-vf", f"crop=iw:ih*{crop_ratio:.3f}:0:0",
                "-c:v", "png", "-f", "image2pipe", "pipe:1",
            ],
            capture_output=True,
            timeout=35,
            check=False,
            env=env,
            **_subprocess_kwargs(low_priority=True),
        )
        if proc.returncode != 0 or len(proc.stdout) < 512:
            return []
        source = Image.open(BytesIO(proc.stdout)).convert("RGB")
        clean_title = " ".join(str(cover_cfg.get("title") or "").split())[:72]
        style = str(cover_cfg.get("style") or engine_preset["cover_style"])

        registered: list[dict[str, Any]] = []
        dims_map = {"portrait": (900, 1200, "3:4 竖版封面"), "landscape": (1200, 900, "4:3 横版封面")}
        for kind in ratios:
            w, h, label = dims_map[kind]
            if style == "lanshu_bottom_fade":
                canvas = ImageOps.fit(source, (w, h), centering=(0.57, 0.38))
                sz = round(w * 0.072)
                font = _load_cjk_font(sz, self.plugin_mgr)
                margin = round(w * 0.07)
                draw_tmp = ImageDraw.Draw(canvas)
                rows = _wrap_text(draw_tmp, clean_title, font, w - 2 * margin, max_lines=3)
                lh = round(sz * 1.23)
                block = lh * len(rows) + margin * 2
                shade = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
                odraw = ImageDraw.Draw(shade)
                for y_line in range(max(0, h - block), h):
                    frac = (y_line - (h - block)) / max(1, block)
                    odraw.line((0, y_line, w, y_line), fill=(13, 22, 32, round(min(0.94, frac * 1.45) * 255)))
                cover = Image.alpha_composite(canvas.convert("RGBA"), shade)
                draw = ImageDraw.Draw(cover)
                y = h - margin - lh * len(rows)
                for ln in rows:
                    draw.text((margin, y), ln, font=font, fill="white", stroke_width=2, stroke_fill="#14202c")
                    y += lh
                final_img = cover.convert("RGB")
            else:
                centering = (0.5, 0.45) if style == "markmap_top_red" else (0.5, 0.48)
                canvas = ImageOps.fit(source, (w, h), centering=centering)
                sz = round(w * 0.068)
                font = _load_cjk_font(sz, self.plugin_mgr)
                margin = round(w * 0.07)
                draw_tmp = ImageDraw.Draw(canvas)
                rows = _wrap_text(draw_tmp, clean_title, font, w - 2 * margin, max_lines=3)
                band_h = max(round(h * 0.24), len(rows) * round(sz * 1.32) + round(sz * 0.9))
                overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
                odraw = ImageDraw.Draw(overlay)
                bg_rgba = (24, 28, 40, 220) if style == "markmap_top_red" else (18, 22, 34, 222)
                accent_rgba = (224, 65, 58, 255) if style == "markmap_top_red" else (240, 194, 92, 255)
                odraw.rectangle((0, 0, w, band_h), fill=bg_rgba)
                odraw.rectangle((0, band_h - 6, w, band_h), fill=accent_rgba)
                final_img = Image.alpha_composite(canvas.convert("RGBA"), overlay).convert("RGB")
                draw = ImageDraw.Draw(final_img)
                y = round((band_h - len(rows) * sz * 1.28) / 2)
                for ln in rows:
                    draw.text((margin, y), ln, font=font, fill=(255, 255, 255))
                    y += round(sz * 1.28)

            out_png = output_dir / f"cover-{kind}.png"
            final_img.save(out_png, format="PNG")
            reg = self.assets.register(out_png, job_id=job_id, modality="image", title=label, width=w, height=h)
            reg["role"] = kind
            registered.append(reg)
        return registered

    def _render_flat_sfx_client(
        self,
        scratch_dir: Path,
        actions: list[dict[str, Any]],
        duration: float,
        cancel_ev: threading.Event,
    ) -> Path | None:
        """Synthesize Flat Vector SFX WAV locally using `pack-audio-assets` pure-Python `render_sfx.py`."""
        renderer_path: Path | None = None
        pack_dirs: list[Path] = []
        resolved = self.plugin_mgr.resolve_entry("pack-audio-assets", "flat_sfx_renderer")
        if resolved:
            _, renderer_path = resolved
            pack_dirs = [renderer_path.parents[1]]
        else:
            repo_cand = Path(__file__).resolve().parent.parent / "scripts" / "flat_upstream" / "sfx" / "render_sfx.py"
            if repo_cand.is_file():
                renderer_path = repo_cand
        if renderer_path is None or not renderer_path.is_file():
            return None

        normalized: list[dict[str, Any]] = []
        for a in actions or []:
            if not isinstance(a, dict):
                continue
            at_sec = float(a.get("at_sec") if "at_sec" in a else a.get("t", -1))
            if not (0.0 <= at_sec <= max(0.1, duration - 0.05)):
                continue
            act_name = str(a.get("action") or "soft_click")
            entry: dict[str, Any] = {"action": act_name, "at_sec": round(at_sec, 3)}
            if act_name == "whoosh":
                entry["direction"] = a.get("direction") if a.get("direction") in ("ltr", "rtl") else "ltr"
                entry["duration_sec"] = float(a.get("duration_sec") or 0.45)
            normalized.append(entry)
        if not normalized:
            return None

        actions_path = scratch_dir / "client_flat_actions.json"
        sfx_wav = scratch_dir / "client_flat_sfx.wav"
        actions_path.write_text(
            json.dumps({"duration_sec": round(float(duration), 3), "actions": normalized}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        self._check_cancelled(cancel_ev)
        env = self.plugin_mgr.isolated_env(pack_dirs) if pack_dirs else None
        try:
            res = subprocess.run(
                [sys.executable, str(renderer_path), str(actions_path), "--out", str(sfx_wav)],
                cwd=str(renderer_path.parent),
                capture_output=True,
                text=True,
                errors="replace",
                timeout=90,
                check=False,
                env=env,
                **_subprocess_kwargs(low_priority=True),
            )
            if res.returncode == 0 and sfx_wav.is_file() and sfx_wav.stat().st_size > 1024:
                return sfx_wav
        except Exception:
            pass
        return None

    def _mix_flat_audio_client(
        self,
        *,
        voice_audio: Path,
        sfx_wav: Path | None,
        bgm_file: Path | None,
        duration: float,
        out_m4a: Path,
        ffmpeg_bin: Path,
        ffmpeg_pack_dirs: list[Path],
        cancel_ev: threading.Event,
        enable_bgm: bool,
    ) -> Path:
        """Run 3-track broadcast mix (voice + ducked BGM + ducked SFX + alimiter) locally on client."""
        dur = max(0.5, float(duration))
        pack_dir = ffmpeg_pack_dirs[0] if ffmpeg_pack_dirs else ffmpeg_bin.parent
        tmp_m4a = out_m4a.with_suffix(".m4a.tmp")
        has_bgm = bool(enable_bgm and bgm_file and bgm_file.is_file())
        has_sfx = bool(sfx_wav and sfx_wav.is_file())

        if not has_bgm:
            if has_sfx:
                fc = (
                    "[0:a]aformat=channel_layouts=mono,pan=stereo|c0=c0|c1=c0,asplit=2[v_sc][v_mix];"
                    "[1:a]volume=0.6[s0];"
                    "[s0][v_sc]sidechaincompress=threshold=0.03:ratio=5:attack=12:release=280[s_duck];"
                    "[v_mix][s_duck]amix=inputs=2:normalize=0:duration=first,alimiter=limit=0.891:level=disabled[aout]"
                )
                args = [
                    "-y", "-v", "error", "-i", str(voice_audio), "-i", str(sfx_wav),
                    "-filter_complex", fc, "-map", "[aout]",
                ]
            else:
                args = [
                    "-y", "-v", "error", "-i", str(voice_audio),
                    "-af", "aformat=channel_layouts=mono,pan=stereo|c0=c0|c1=c0,alimiter=limit=0.891:level=disabled",
                ]
        else:
            fade_in = min(1.5, dur * 0.15)
            fade_out = min(4.0, dur * 0.25)
            fade_st = max(0.0, dur - fade_out)
            if dur <= 140.0:
                bgm_chain = f"[1:a]atrim=0:{dur + 0.3:.3f},asetpts=PTS-STARTPTS"
            elif dur <= 282.0:
                bgm_chain = (
                    "[1:a]atrim=0:142,asplit=2[b1][b2];"
                    "[b1][b2]acrossfade=d=1.5:c1=tri:c2=tri,"
                    f"atrim=0:{dur + 0.3:.3f},asetpts=PTS-STARTPTS"
                )
            elif dur <= 422.5:
                bgm_chain = (
                    "[1:a]atrim=0:142,asplit=3[b1][b2][b3];"
                    "[b1][b2]acrossfade=d=1.5:c1=tri:c2=tri[b12];"
                    "[b12][b3]acrossfade=d=1.5:c1=tri:c2=tri,"
                    f"atrim=0:{dur + 0.3:.3f},asetpts=PTS-STARTPTS"
                )
            else:
                bgm_chain = (
                    "[1:a]atrim=0:142,asplit=4[b1][b2][b3][b4];"
                    "[b1][b2]acrossfade=d=1.5:c1=tri:c2=tri[b12];"
                    "[b12][b3]acrossfade=d=1.5:c1=tri:c2=tri[b123];"
                    "[b123][b4]acrossfade=d=1.5:c1=tri:c2=tri,"
                    f"atrim=0:{dur + 0.3:.3f},asetpts=PTS-STARTPTS"
                )
            bgm_chain += f",afade=t=in:st=0:d={fade_in:.2f},afade=t=out:st={fade_st:.2f}:d={fade_out:.2f},volume=-9dB[bgm_raw];"
            if has_sfx:
                fc = (
                    "[0:a]aformat=channel_layouts=mono,pan=stereo|c0=c0|c1=c0,asplit=3[v_bgm][v_sfx][v_mix];"
                    + bgm_chain
                    + "[bgm_raw][v_bgm]sidechaincompress=threshold=0.03:ratio=5:attack=20:release=420[bgm_duck];"
                    + "[2:a]volume=0.6[sfx_raw];"
                    + "[sfx_raw][v_sfx]sidechaincompress=threshold=0.03:ratio=5:attack=12:release=280[sfx_duck];"
                    + "[v_mix][bgm_duck][sfx_duck]amix=inputs=3:normalize=0:duration=first,alimiter=limit=0.891:level=disabled[aout]"
                )
                args = [
                    "-y", "-v", "error", "-i", str(voice_audio), "-i", str(bgm_file), "-i", str(sfx_wav),
                    "-filter_complex", fc, "-map", "[aout]",
                ]
            else:
                fc = (
                    "[0:a]aformat=channel_layouts=mono,pan=stereo|c0=c0|c1=c0,asplit=2[v_bgm][v_mix];"
                    + bgm_chain
                    + "[bgm_raw][v_bgm]sidechaincompress=threshold=0.03:ratio=5:attack=20:release=420[bgm_duck];"
                    + "[v_mix][bgm_duck]amix=inputs=2:normalize=0:duration=first,alimiter=limit=0.891:level=disabled[aout]"
                )
                args = [
                    "-y", "-v", "error", "-i", str(voice_audio), "-i", str(bgm_file),
                    "-filter_complex", fc, "-map", "[aout]",
                ]

        args.extend([
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            "-t", f"{dur:.3f}", "-movflags", "+faststart", "-f", "ipod", str(tmp_m4a),
        ])
        res = self._run_ffmpeg(args, ffmpeg_bin=ffmpeg_bin, pack_dir=pack_dir, cancel_ev=cancel_ev, timeout=180)
        if res.returncode != 0 or not tmp_m4a.is_file():
            raise RuntimeError(f"本机平涂音频混音失败: {(res.stderr or '')[-300:]}")
        tmp_m4a.replace(out_m4a)
        return out_m4a

    def _client_preprocess_flat(
        self,
        *,
        bundle_dir: Path,
        voice_audio: Path | None,
        scratch_dir: Path,
        ffmpeg_bin: Path,
        ffmpeg_pack_dirs: list[Path],
        cancel_ev: threading.Event,
        progress_cb: Callable[[str, int, str], None] | None = None,
    ) -> tuple[Path | None, dict[str, Any]]:
        spec_path = bundle_dir / "audio_spec.json"
        if not spec_path.is_file() or voice_audio is None or not voice_audio.is_file():
            return voice_audio, {"client_preprocessed": False, "audio_mixed_on_client": False}
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
        if str(spec.get("engine") or "flat").lower() != "flat":
            return voice_audio, {"client_preprocessed": False, "audio_mixed_on_client": False}

        if progress_cb:
            progress_cb("rendering", 39, "本机正在合成拟真音效与三轨混音（平涂矢量）...")
        duration = float(spec.get("duration_sec") or 5.0)
        enable_bgm = bool(spec.get("enable_bgm", True))
        actions = spec.get("actions") if isinstance(spec.get("actions"), list) else []
        sfx_wav = self._render_flat_sfx_client(scratch_dir, actions, duration, cancel_ev)

        bgm_file: Path | None = None
        if enable_bgm:
            bgm_res = self.plugin_mgr.resolve_entry("pack-audio-assets", "flat_bgm")
            if bgm_res and bgm_res[1].is_file():
                bgm_file = bgm_res[1]
            else:
                repo_bgm = Path(__file__).resolve().parent.parent / "scripts" / "flat_upstream" / "bgm" / "relax_science.m4a"
                if repo_bgm.is_file():
                    bgm_file = repo_bgm

        out_m4a = scratch_dir / "client_flat_mix.m4a"
        self._mix_flat_audio_client(
            voice_audio=voice_audio,
            sfx_wav=sfx_wav,
            bgm_file=bgm_file,
            duration=duration,
            out_m4a=out_m4a,
            ffmpeg_bin=ffmpeg_bin,
            ffmpeg_pack_dirs=ffmpeg_pack_dirs,
            cancel_ev=cancel_ev,
            enable_bgm=enable_bgm,
        )
        return out_m4a, {
            "client_preprocessed": True,
            "audio_mixed_on_client": True,
            "sfx_enabled": bool(sfx_wav and sfx_wav.is_file()),
            "bgm_enabled": bool(enable_bgm and bgm_file and bgm_file.is_file()),
        }

    def _run_client_local_word_alignment(
        self,
        *,
        voice_audio: Path,
        duration: float,
        scratch_dir: Path,
        ffmpeg_bin: Path,
        ffmpeg_pack_dirs: list[Path],
        cancel_ev: threading.Event,
    ) -> tuple[list[list[Any]] | None, str]:
        """Run local Whisper word alignment (`pack-asr-local` -> host `whisper-cli` -> cached `faster_whisper`)."""
        pack_dir = ffmpeg_pack_dirs[0] if ffmpeg_pack_dirs else ffmpeg_bin.parent
        wav16k = scratch_dir / "asr_align_16k.wav"

        cli_bin: Path | None = None
        model_path: Path | None = None
        asr_pack_dirs: list[Path] = []
        p_cli = self.plugin_mgr.resolve_entry("pack-asr-local", "whisper_cli")
        p_mod = self.plugin_mgr.resolve_entry("pack-asr-local", "model")
        if p_cli and p_mod:
            cli_bin = p_cli[1]
            model_path = p_mod[1]
            asr_pack_dirs = [cli_bin.parents[1]]
        else:
            host_pair = _find_host_whisper_cli_and_model()
            if host_pair:
                cli_bin, model_path = host_pair

        if cli_bin and model_path and cli_bin.is_file() and model_path.is_file():
            conv = self._run_ffmpeg(
                ["-y", "-v", "error", "-i", str(voice_audio), "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav16k)],
                ffmpeg_bin=ffmpeg_bin,
                pack_dir=pack_dir,
                cancel_ev=cancel_ev,
                timeout=90,
            )
            if conv.returncode == 0 and wav16k.is_file():
                out_prefix = scratch_dir / "whisper_align"
                env = self.plugin_mgr.isolated_env(asr_pack_dirs) if asr_pack_dirs else None
                for flag_args in (["-ml", "1", "-ojf"], ["-oj"]):
                    self._check_cancelled(cancel_ev)
                    json_out = Path(f"{out_prefix}.json")
                    json_out.unlink(missing_ok=True)
                    cmd = [str(cli_bin), "-m", str(model_path), "-l", "zh", *flag_args, "-of", str(out_prefix), "-f", str(wav16k)]
                    try:
                        proc = subprocess.run(
                            cmd,
                            capture_output=True,
                            text=True,
                            errors="replace",
                            timeout=max(120, min(360, int(duration * 3))),
                            check=False,
                            env=env,
                            **_subprocess_kwargs(low_priority=True),
                        )
                        if proc.returncode == 0 and json_out.is_file():
                            parsed = json.loads(json_out.read_text(encoding="utf-8", errors="replace"))
                            words = _parse_whisper_cpp_json(parsed)
                            if len(words) >= 2:
                                return words, "client_whisper_cpp_word_alignment"
                    except Exception:
                        continue

        fw_model = _find_cached_faster_whisper_model()
        if fw_model is not None:
            try:
                if not wav16k.is_file():
                    self._run_ffmpeg(
                        ["-y", "-v", "error", "-i", str(voice_audio), "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav16k)],
                        ffmpeg_bin=ffmpeg_bin,
                        pack_dir=pack_dir,
                        cancel_ev=cancel_ev,
                        timeout=90,
                    )
                if wav16k.is_file():
                    from faster_whisper import WhisperModel  # type: ignore

                    model = WhisperModel(str(fw_model), device="cpu", compute_type="int8", local_files_only=True)
                    segments, _ = model.transcribe(str(wav16k), language="zh", word_timestamps=True, vad_filter=False)
                    words: list[list[Any]] = []
                    for seg in segments:
                        for w in (getattr(seg, "words", None) or []):
                            txt = str(getattr(w, "word", "") or "").strip()
                            if txt:
                                words.append([round(float(w.start), 4), round(float(w.end), 4), txt])
                    if len(words) >= 2:
                        return words, "client_faster_whisper_word_alignment"
            except Exception:
                pass

        return None, "measured_narration_segments"

    def _client_preprocess_lanshu(
        self,
        *,
        bundle_dir: Path,
        voice_audio: Path | None,
        scratch_dir: Path,
        ffmpeg_bin: Path,
        ffmpeg_pack_dirs: list[Path],
        cancel_ev: threading.Event,
        progress_cb: Callable[[str, int, str], None] | None = None,
    ) -> tuple[Path | None, dict[str, Any]]:
        prep_path = bundle_dir / "lanshu_preprocess.json"
        if not prep_path.is_file() or voice_audio is None or not voice_audio.is_file():
            return voice_audio, {"client_preprocessed": False, "audio_mixed_on_client": False}
        prep = json.loads(prep_path.read_text(encoding="utf-8"))
        story = prep.get("story") if isinstance(prep.get("story"), dict) else None
        if not story:
            return voice_audio, {"client_preprocessed": False, "audio_mixed_on_client": False}

        options = prep.get("options") if isinstance(prep.get("options"), dict) else {}
        style = str(prep.get("style") or "editorial")
        kit = str(prep.get("kit") or "v1-editorial")
        beats = prep.get("beats") if isinstance(prep.get("beats"), list) else []
        persona = prep.get("persona")
        story_duration = float(story.get("duration") or prep.get("duration_sec") or 5.0)
        word_alignment_mode = "measured_narration_segments"

        if prep.get("enable_word_alignment", True):
            if progress_cb:
                progress_cb("rendering", 38, "本机正在执行蓝书高精度逐字对齐（Whisper）...")
            aligned_words, word_alignment_mode = self._run_client_local_word_alignment(
                voice_audio=voice_audio,
                duration=story_duration,
                scratch_dir=scratch_dir,
                ffmpeg_bin=ffmpeg_bin,
                ffmpeg_pack_dirs=ffmpeg_pack_dirs,
                cancel_ev=cancel_ev,
            )
            if aligned_words:
                for line in story.get("lines") or []:
                    if not isinstance(line, dict):
                        continue
                    txt = str(line.get("text") or "")
                    st = float(line.get("start") or 0.0)
                    ed = float(line.get("end") or st + 0.1)
                    line["words"] = _lanshu_align_line_words(txt, st, ed, aligned_words)
                story_js_path = bundle_dir / "lib" / "story.js"
                if story_js_path.parent.is_dir():
                    with story_js_path.open("w", encoding="utf-8") as stream:
                        for var_name, value in (
                            ("STORY", story),
                            ("ACQUISITION_BEATS", beats),
                            ("ACQUISITION_OPTIONS", options),
                            ("ACQUISITION_STYLE", kit),
                            ("ACQUISITION_PERSONA", persona),
                        ):
                            stream.write(f"window.{var_name} = {json.dumps(value, allow_nan=False)};\n")

        if progress_cb:
            progress_cb("rendering", 40, "本机正在合成蓝书氛围音效与混音...")
        sfx_wav = scratch_dir / "client_lanshu_sfx.wav"
        _synthesize_lanshu_sound_bed(sfx_wav, story, options, style=style)
        out_m4a = scratch_dir / "client_lanshu_mix.m4a"
        tmp_m4a = out_m4a.with_suffix(".m4a.tmp")
        pack_dir = ffmpeg_pack_dirs[0] if ffmpeg_pack_dirs else ffmpeg_bin.parent
        res = self._run_ffmpeg(
            [
                "-y", "-v", "error", "-xerror", "-nostdin",
                "-i", str(voice_audio), "-i", str(sfx_wav),
                "-filter_complex",
                "[0:a]asetpts=PTS-STARTPTS,apad[voice];[1:a]asetpts=PTS-STARTPTS[bed];"
                "[voice][bed]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.95:latency=1[audio]",
                "-map", "[audio]", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                "-t", f"{story_duration:.3f}", "-movflags", "+faststart", "-f", "ipod", str(tmp_m4a),
            ],
            ffmpeg_bin=ffmpeg_bin,
            pack_dir=pack_dir,
            cancel_ev=cancel_ev,
            timeout=180,
        )
        if res.returncode != 0 or not tmp_m4a.is_file():
            raise RuntimeError(f"本机蓝书混音失败: {(res.stderr or '')[-300:]}")
        tmp_m4a.replace(out_m4a)
        return out_m4a, {
            "client_preprocessed": True,
            "audio_mixed_on_client": True,
            "word_alignment": word_alignment_mode,
        }

    def _client_preprocess_markmap(
        self,
        *,
        bundle_dir: Path,
        http_port: int,
        browser_bin: str,
        is_portable_shell: bool,
        prefer_gpu: bool,
        voice_audio: Path | None,
        scratch_dir: Path,
        ffmpeg_bin: Path,
        ffmpeg_pack_dirs: list[Path],
        cancel_ev: threading.Event,
        progress_cb: Callable[[str, int, str], None] | None = None,
    ) -> tuple[str, Path | None, float | None, dict[str, Any]]:
        prep_path = bundle_dir / "markmap_preprocess.json"
        if not prep_path.is_file() or (bundle_dir / "player.html").is_file():
            return "player.html", voice_audio, None, {"client_preprocessed": False, "audio_mixed_on_client": False}

        prep = json.loads(prep_path.read_text(encoding="utf-8"))
        mindmap_path = bundle_dir / "mindmap.html"
        outline_path = bundle_dir / "outline.md"
        if not mindmap_path.is_file() or not outline_path.is_file():
            raise RuntimeError("思维导图轻量舞台包缺少 mindmap.html 或 outline.md")

        outline = _parse_markmap_outline_md(outline_path.read_text(encoding="utf-8"))
        if not outline:
            raise RuntimeError("思维导图 outline.md 解析节点为空")
        timing = prep.get("timing") if isinstance(prep.get("timing"), dict) else {"total": 6.0, "sentences": []}
        font_css_path = bundle_dir / "fonts.css"
        font_css = font_css_path.read_text(encoding="utf-8") if font_css_path.is_file() else ""

        # Locate build_timeline_browser.js & player_core.js (bundle first, then pack-web-render)
        bt_path = bundle_dir / "build_timeline_browser.js"
        if not bt_path.is_file():
            bt_res = (
                self.plugin_mgr.resolve_entry("pack-web-render", "markmap_build_timeline_js")
                or self.plugin_mgr.resolve_entry("pack-web-render", "markmap_build_timeline")
            )
            if bt_res and bt_res[1].is_file():
                bt_path = bt_res[1]
        if not bt_path.is_file():
            raise RuntimeError("缺少思维导图时间轴构建脚本 build_timeline_browser.js（请更新 pack-web-render）")

        pc_path = bundle_dir / "player_core.js"
        if not pc_path.is_file():
            pc_res = (
                self.plugin_mgr.resolve_entry("pack-web-render", "markmap_player_core_js")
                or self.plugin_mgr.resolve_entry("pack-web-render", "markmap_player_core")
            )
            if pc_res and pc_res[1].is_file():
                pc_path = pc_res[1]
        if not pc_path.is_file():
            raise RuntimeError("缺少思维导图播放器脚本 player_core.js（请更新 pack-web-render）")

        if progress_cb:
            progress_cb("rendering", 38, "本机正在用浏览器测量思维导图节点与逐字坐标...")

        min_nodes = min(3, max(1, len(outline)))
        measure_profile = scratch_dir / f"cdp-mm-measure-{secrets.token_hex(4)}"
        m_proc: subprocess.Popen | None = None
        m_cdp: _MinimalCDPClient | None = None
        try:
            m_proc, m_cdp = self._launch_cdp_browser(
                browser_bin=browser_bin,
                is_portable_shell=is_portable_shell,
                width=1920,
                height=1080,
                profile_dir=measure_profile,
                use_gpu=prefer_gpu,
                cancel_ev=cancel_ev,
            )
            m_cdp.call("Page.enable", {}, timeout=15.0)
            m_cdp.call("Runtime.enable", {}, timeout=15.0)
            m_cdp.call(
                "Emulation.setDeviceMetricsOverride",
                {"width": 1920, "height": 1080, "deviceScaleFactor": 1, "mobile": False},
                timeout=15.0,
            )
            m_cdp.call("Page.navigate", {"url": f"http://127.0.0.1:{http_port}/mindmap.html"}, timeout=30.0)

            wait_deadline = time.monotonic() + 25.0
            while time.monotonic() < wait_deadline:
                self._check_cancelled(cancel_ev)
                try:
                    ready = m_cdp.eval_value(
                        f"(() => {{ const v = document.querySelector('markmap-view'); const sr = v && v.shadowRoot; return Boolean(sr && sr.querySelectorAll('g[data-node-id]').length >= {min_nodes}); }})()",
                        await_promise=False,
                        timeout=8.0,
                    )
                    if ready:
                        break
                except Exception:
                    pass
                time.sleep(0.12)
            else:
                raise RuntimeError("思维导图 mindmap.html DOM 渲染超时 (>25s)")

            if font_css:
                inject_css_js = (
                    f"(() => {{ const css = {json.dumps(font_css)}; "
                    "if (!document.getElementById('mm-head-fonts')) { const s = document.createElement('style'); s.id = 'mm-head-fonts'; s.textContent = css; (document.head || document.documentElement).appendChild(s); } "
                    "const sr = document.querySelector('markmap-view')?.shadowRoot; "
                    "if (sr && !sr.querySelector('#mm-local-fonts')) { const st = document.createElement('style'); st.id = 'mm-local-fonts'; st.textContent = css; sr.appendChild(st); } "
                    "return true; })()"
                )
                m_cdp.eval_value(inject_css_js, await_promise=False, timeout=10.0)

            try:
                m_cdp.eval_value("document.fonts ? document.fonts.ready.then(() => true) : true", await_promise=True, timeout=15.0)
            except Exception:
                pass
            time.sleep(0.45)

            measured = m_cdp.eval_value(_MARKMAP_MEASURE_JS, await_promise=False, timeout=25.0)
            measured_nodes = (measured or {}).get("nodes") if isinstance(measured, dict) else None
            if not isinstance(measured_nodes, list) or len(measured_nodes) != len(outline):
                raise RuntimeError(
                    f"思维导图节点测量数量不一致 (outline={len(outline)}, dom={len(measured_nodes or [])})"
                )

            nodes: list[dict[str, Any]] = []
            for idx, o in enumerate(outline):
                mn = measured_nodes[idx]
                nodes.append({
                    "i": idx,
                    "id": mn.get("id"),
                    "text": mn.get("text"),
                    "depth": o["depth"],
                    "parent": o["parent"],
                    "children": [x["i"] for x in outline if x["parent"] == idx],
                    "anchor": mn.get("anchor"),
                    "font": mn.get("font"),
                    "cardRect": mn.get("cardRect"),
                    "textRect": mn.get("textRect"),
                    "toggleRect": mn.get("toggleRect"),
                    "glyphs": mn.get("glyphs") or [],
                })

            min_x, min_y, max_x, max_y = 1e9, 1e9, -1e9, -1e9
            for n in nodes:
                r = n["cardRect"]
                min_x = min(min_x, float(r["x"]))
                min_y = min(min_y, float(r["y"]))
                max_x = max(max_x, float(r["x"]) + float(r["w"]))
                max_y = max(max_y, float(r["y"]) + float(r["h"]))
                tr = n.get("toggleRect")
                if isinstance(tr, dict):
                    min_x = min(min_x, float(tr["x"]))
                    min_y = min(min_y, float(tr["y"]))
                    max_x = max(max_x, float(tr["x"]) + float(tr["w"]))
                    max_y = max(max_y, float(tr["y"]) + float(tr["h"]))
            layout = {
                "viewport": {"w": 1920, "h": 1080},
                "source": "dist/mindmap.html",
                "theme": "cards",
                "bounds": {"x": min_x, "y": min_y, "w": max_x - min_x, "h": max_y - min_y},
                "nodes": nodes,
            }

            if progress_cb:
                progress_cb("rendering", 40, "本机正在生成思维导图镜头轨迹与笔迹时间轴...")

            storyboard = _build_markmap_storyboard_from_layout(
                layout,
                timing,
                ai_plan=prep.get("ai_plan") if isinstance(prep.get("ai_plan"), dict) else None,
                owner_persona=prep.get("owner_persona") if isinstance(prep.get("owner_persona"), dict) else None,
                large_captions=bool(prep.get("large_captions", False)),
                markmap_style=str(prep.get("markmap_style") or "clean"),
                badge_enabled=prep.get("markmap_badge_enabled"),
            )

            # Evaluate build_timeline_browser.js inside Chrome V8 (zero Node.js required on client!)
            bt_code = bt_path.read_text(encoding="utf-8")
            m_cdp.eval_value(f"(() => {{ {bt_code}\n return typeof window.__buildMarkmapTimeline === 'function'; }})()", await_promise=False, timeout=15.0)
            tl_expr = (
                f"(() => window.__buildMarkmapTimeline("
                f"{json.dumps(layout, ensure_ascii=False)}, "
                f"{json.dumps(timing, ensure_ascii=False)}, "
                f"{json.dumps(storyboard, ensure_ascii=False)}))()"
            )
            timeline = m_cdp.eval_value(tl_expr, await_promise=False, timeout=25.0)
            if not isinstance(timeline, dict) or not isinstance(timeline.get("meta"), dict):
                raise RuntimeError("本机 V8 构建思维导图 timeline.json 返回格式无效")
        finally:
            if m_cdp:
                m_cdp.close()
            _kill_process_tree(m_proc)
            shutil.rmtree(measure_profile, ignore_errors=True)

        br_res = self.plugin_mgr.resolve_entry("pack-web-render", "markmap_browser_render_js")
        br_js = br_res[1].read_text(encoding="utf-8") if (br_res and br_res[1].is_file()) else ""
        player_html = _assemble_markmap_player_html(
            mindmap_path.read_text(encoding="utf-8"),
            layout,
            timeline,
            pc_path.read_text(encoding="utf-8"),
            font_css,
            browser_render_js=br_js,
        )
        (bundle_dir / "player.html").write_text(player_html, encoding="utf-8")
        video_dur = float(timeline["meta"].get("videoDuration") or timing.get("total") or 6.0)

        out_audio = voice_audio
        audio_mixed = False
        if voice_audio is not None and voice_audio.is_file():
            audio_cfg = timeline["meta"].get("audioCfg") if isinstance(timeline["meta"].get("audioCfg"), dict) else {}
            use_sfx = bool(audio_cfg.get("sfx", False))
            use_bgm = bool(audio_cfg.get("bgm", False))
            pack_dir = ffmpeg_pack_dirs[0] if ffmpeg_pack_dirs else ffmpeg_bin.parent
            mix_m4a = scratch_dir / "client_markmap_mix.m4a"
            tmp_m4a = mix_m4a.with_suffix(".m4a.tmp")
            if use_sfx or use_bgm:
                bed_wav = _synthesize_markmap_audio_bed(
                    scratch_dir / "client_markmap_bed.wav",
                    timeline,
                    video_dur,
                    use_sfx=use_sfx,
                    use_bgm=use_bgm,
                    sfx_gain=float(audio_cfg.get("sfxGain", 1.0)),
                    bgm_gain=float(audio_cfg.get("bgmGain", 1.0)),
                )
                mix_res = self._run_ffmpeg(
                    [
                        "-y", "-v", "error", "-i", str(voice_audio), "-i", str(bed_wav),
                        "-filter_complex",
                        "[0:a]aformat=channel_layouts=mono,pan=stereo|c0=c0|c1=c0,apad[v];"
                        "[1:a]asetpts=PTS-STARTPTS[b];"
                        "[v][b]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.95[aout]",
                        "-map", "[aout]", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                        "-t", f"{video_dur:.3f}", "-movflags", "+faststart", "-f", "ipod", str(tmp_m4a),
                    ],
                    ffmpeg_bin=ffmpeg_bin,
                    pack_dir=pack_dir,
                    cancel_ev=cancel_ev,
                    timeout=120,
                )
            else:
                mix_res = self._run_ffmpeg(
                    [
                        "-y", "-v", "error", "-i", str(voice_audio),
                        "-af", "aformat=channel_layouts=mono,pan=stereo|c0=c0|c1=c0,apad",
                        "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                        "-t", f"{video_dur:.3f}", "-movflags", "+faststart", "-f", "ipod", str(tmp_m4a),
                    ],
                    ffmpeg_bin=ffmpeg_bin,
                    pack_dir=pack_dir,
                    cancel_ev=cancel_ev,
                    timeout=120,
                )
            if mix_res.returncode == 0 and tmp_m4a.is_file():
                tmp_m4a.replace(mix_m4a)
                out_audio = mix_m4a
                audio_mixed = True

        return "player.html", out_audio, video_dur, {
            "client_preprocessed": True,
            "audio_mixed_on_client": audio_mixed,
            "nodes": len(nodes),
            "shots": len(timeline.get("shots") or []),
            "strokes": len(timeline.get("strokes") or []),
        }

    def _op_render_timeline_video(
        self,
        job_id: str,
        params: dict[str, Any],
        scratch_dir: Path,
        output_dir: Path,
        cancel_ev: threading.Event,
        *,
        progress_cb: Callable[[str, int, str], None] | None = None,
        pause_ev: threading.Event | None = None,
        yield_ev: threading.Event | None = None,
        chunk_cap: int = 0,
        ignore_checkpoint: bool = False,
    ) -> dict[str, Any]:
        """Render a deterministic 1920x1080@30fps web timeline (flat / markmap / lanshu) via pure-Python Chrome CDP -> FFmpeg pipe."""
        engine = str(params.get("engine") or "flat").strip().lower()
        if engine not in _TIMELINE_ENGINE_PRESETS:
            raise ValueError(f"不支持的时间轴视频引擎: {engine}")
        preset_cfg = _TIMELINE_ENGINE_PRESETS[engine]

        selected_browser = self._select_render_browser(min_major=120)
        if not selected_browser:
            raise RuntimeError("本机未检测到 Chrome/Edge (>=120) 且未安装 pack-browser-shell，无法执行时间轴视频渲染")
        browser_bin, is_portable_shell = selected_browser
        ffmpeg_bin, ffmpeg_pack_dirs = self._resolve_ffmpeg_for_timeline()

        bundle_dir_raw = str(params.get("bundle_dir") or "").strip()
        bundle_archive_raw = str(params.get("bundle_archive") or "").strip()
        bundle_dir = scratch_dir / "timeline_bundle"
        if bundle_dir_raw and Path(bundle_dir_raw).is_dir():
            bundle_dir = Path(bundle_dir_raw).resolve()
        elif bundle_archive_raw and Path(bundle_archive_raw).is_file():
            self._safe_extract_bundle(Path(bundle_archive_raw), bundle_dir)
        else:
            raise RuntimeError("缺少时间轴渲染舞台包 (bundle_archive / bundle_dir)")

        audio_raw = str(params.get("audio_file") or "").strip()
        audio_path = Path(audio_raw).resolve() if audio_raw else None
        if audio_path is not None and not audio_path.is_file():
            raise RuntimeError(f"混音音频文件不存在: {audio_path}")

        entry_html = str(params.get("entry_html") or "index.html").lstrip("/")
        if ".." in Path(entry_html).parts:
            raise RuntimeError(f"非法舞台入口页面路径: {entry_html}")

        fonts_dir: Path | None = None
        fw_resolved = self.plugin_mgr.resolve_pack_dir("pack-fonts-web")
        if fw_resolved and (fw_resolved[1] / "fonts").is_dir():
            fonts_dir = fw_resolved[1] / "fonts"
        elif params.get("fonts_dir") and Path(str(params["fonts_dir"])).is_dir():
            fonts_dir = Path(str(params["fonts_dir"])).resolve()

        render_tier = str(params.get("render_tier") or "final").strip().lower()
        is_demo = render_tier == "demo"
        canvas_w = max(320, min(3840, int(params.get("canvas_width") or 1920)))
        canvas_h = max(240, min(2160, int(params.get("canvas_height") or 1080)))
        out_w = max(240, min(3840, int(params.get("width") or (640 if is_demo else canvas_w))))
        out_h = max(180, min(2160, int(params.get("height") or (360 if is_demo else canvas_h))))
        out_w = out_w if out_w % 2 == 0 else out_w - 1
        out_h = out_h if out_h % 2 == 0 else out_h - 1
        fps = max(8, min(60, int(params.get("fps") or (12 if is_demo else 30))))

        encode_cfg = params.get("encode") if isinstance(params.get("encode"), dict) else {}
        frame_format = str(encode_cfg.get("frame_format") or preset_cfg["frame_format"]).lower()
        if frame_format not in ("jpeg", "png"):
            frame_format = "jpeg"
        jpeg_quality = max(55, min(100, int(encode_cfg.get("jpeg_quality") or (78 if is_demo else preset_cfg["jpeg_quality"]))))
        crf = str(max(14, min(38, int(encode_cfg.get("crf") or (32 if is_demo else preset_cfg["crf"])))))
        ff_preset = str(encode_cfg.get("preset") or ("veryfast" if is_demo else preset_cfg["preset"]))
        if ff_preset not in ("ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow"):
            ff_preset = "veryfast" if is_demo else "faster"
        ff_tune = str(encode_cfg.get("tune") if "tune" in encode_cfg else preset_cfg["tune"]).strip()
        target_br_kbps = int(encode_cfg.get("target_bitrate_kbps") or (260 if is_demo else 0))
        audio_br_kbps = int(encode_cfg.get("audio_bitrate_kbps") or (32 if is_demo else 192))
        audio_channels = 1 if int(encode_cfg.get("audio_channels") or (1 if is_demo else 2)) == 1 else 2
        audio_sr = 24000 if is_demo else 48000
        clip_scale = (out_w / float(canvas_w)) if (out_w < canvas_w) else 1.0

        ready_expr = preset_cfg["ready_expr"]
        boot_error_expr = preset_cfg["boot_error_expr"]
        duration_expr = preset_cfg["duration_expr"]
        seek_template = preset_cfg["seek_template"]
        warmup_frames = int(preset_cfg["warmup_frames"])
        post_ready_wait_ms = int(preset_cfg["post_ready_wait_ms"])

        http_server, http_port, _http_thread = _start_timeline_http_server(bundle_dir, fonts_dir)
        prefer_gpu = not current_platform_key().startswith("linux")
        if params.get("force_disable_gpu"):
            prefer_gpu = False

        ff_env = self.plugin_mgr.isolated_env(ffmpeg_pack_dirs) if ffmpeg_pack_dirs else None
        out_mp4 = output_dir / ("demo-preview.mp4" if is_demo else "video.mp4")

        preprocess_info: dict[str, Any] = {"client_preprocessed": False, "audio_mixed_on_client": False}
        preprocess_duration_hint: float | None = None
        t_prep_start = time.monotonic()
        try:
            # Stage 0: Optional client-side engine preprocessing (offloaded from cloud!)
            if engine == "flat" and (bundle_dir / "audio_spec.json").is_file():
                audio_path, preprocess_info = self._client_preprocess_flat(
                    bundle_dir=bundle_dir,
                    voice_audio=audio_path,
                    scratch_dir=scratch_dir,
                    ffmpeg_bin=ffmpeg_bin,
                    ffmpeg_pack_dirs=ffmpeg_pack_dirs,
                    cancel_ev=cancel_ev,
                    progress_cb=progress_cb,
                )
            elif engine == "lanshu" and (bundle_dir / "lanshu_preprocess.json").is_file():
                audio_path, preprocess_info = self._client_preprocess_lanshu(
                    bundle_dir=bundle_dir,
                    voice_audio=audio_path,
                    scratch_dir=scratch_dir,
                    ffmpeg_bin=ffmpeg_bin,
                    ffmpeg_pack_dirs=ffmpeg_pack_dirs,
                    cancel_ev=cancel_ev,
                    progress_cb=progress_cb,
                )
            elif engine == "markmap" and (bundle_dir / "markmap_preprocess.json").is_file() and not (bundle_dir / "player.html").is_file():
                entry_html, audio_path, preprocess_duration_hint, preprocess_info = self._client_preprocess_markmap(
                    bundle_dir=bundle_dir,
                    http_port=http_port,
                    browser_bin=browser_bin,
                    is_portable_shell=is_portable_shell,
                    prefer_gpu=prefer_gpu,
                    voice_audio=audio_path,
                    scratch_dir=scratch_dir,
                    ffmpeg_bin=ffmpeg_bin,
                    ffmpeg_pack_dirs=ffmpeg_pack_dirs,
                    cancel_ev=cancel_ev,
                    progress_cb=progress_cb,
                )
            preprocess_elapsed = round(time.monotonic() - t_prep_start, 2) if preprocess_info.get("client_preprocessed") else 0.0

            if not (bundle_dir / entry_html).is_file():
                raise RuntimeError(f"舞台入口页面不存在: {entry_html}")

            page_url = f"http://127.0.0.1:{http_port}/{entry_html}"
            t_render_start = time.monotonic()

            def _boot_page(cdp: _MinimalCDPClient, *, check_blank: bool = False) -> tuple[float, bool]:
                cdp.call("Page.enable", {}, timeout=15.0)
                cdp.call("Runtime.enable", {}, timeout=15.0)
                cdp.call(
                    "Emulation.setDeviceMetricsOverride",
                    {"width": canvas_w, "height": canvas_h, "deviceScaleFactor": 1, "mobile": False},
                    timeout=15.0,
                )
                cdp.call("Page.navigate", {"url": page_url}, timeout=30.0)
                ready_deadline = time.monotonic() + 30.0
                while time.monotonic() < ready_deadline:
                    self._check_cancelled(cancel_ev)
                    try:
                        if bool(cdp.eval_value(ready_expr, await_promise=True, timeout=10.0)):
                            break
                    except Exception:
                        pass
                    time.sleep(0.12)
                else:
                    raise RuntimeError(f"时间轴舞台 ({engine}) 初始化超时 (>30s)")

                if boot_error_expr:
                    boot_err = str(cdp.eval_value(boot_error_expr, await_promise=False, timeout=10.0) or "").strip()
                    if boot_err:
                        raise RuntimeError(f"时间轴舞台 ({engine}) 启动异常: {boot_err[:240]}")

                try:
                    cdp.eval_value("document.fonts ? document.fonts.ready.then(() => true) : true", await_promise=True, timeout=15.0)
                except Exception:
                    pass
                if post_ready_wait_ms > 0:
                    time.sleep(post_ready_wait_ms / 1000.0)

                blank_detected = False
                if warmup_frames > 0:
                    cdp.eval_value(
                        seek_template.format(t=f"{0.0:.6f}"),
                        await_promise=False,
                        timeout=15.0,
                        return_value=False,
                    )
                    shot_res = cdp.call("Page.captureScreenshot", {"format": "png", "fromSurface": True}, timeout=25.0)
                    warm_bytes = base64.b64decode(shot_res.get("data") or "")
                    if check_blank and (len(warm_bytes) < 512 or self._is_frame_pure_black(warm_bytes)):
                        blank_detected = True

                dur_val = float(cdp.eval_value(duration_expr, await_promise=False, timeout=10.0) or 0.0)
                if dur_val <= 0.05:
                    dur_val = float(preprocess_duration_hint or params.get("duration_sec") or 5.0)
                return dur_val, blank_detected

            # Probe duration & verify GPU rendering works on this host (fallback to software if blank/crash)
            effective_gpu = prefer_gpu
            probed_duration = float(params.get("duration_sec") or 0.0)
            probe_profile = scratch_dir / f"cdp-probe-{secrets.token_hex(4)}"
            probe_proc: subprocess.Popen | None = None
            probe_cdp: _MinimalCDPClient | None = None
            try:
                try:
                    probe_proc, probe_cdp = self._launch_cdp_browser(
                        browser_bin=browser_bin,
                        is_portable_shell=is_portable_shell,
                        width=canvas_w,
                        height=canvas_h,
                        profile_dir=probe_profile,
                        use_gpu=effective_gpu,
                        cancel_ev=cancel_ev,
                    )
                    dur_val, blank_detected = _boot_page(probe_cdp, check_blank=effective_gpu)
                    probed_duration = dur_val
                    if blank_detected and effective_gpu:
                        effective_gpu = False
                except Exception:
                    if not effective_gpu:
                        raise
                    effective_gpu = False
                    if probe_cdp:
                        probe_cdp.close()
                        probe_cdp = None
                    _kill_process_tree(probe_proc)
                    probe_proc = None
                    shutil.rmtree(probe_profile, ignore_errors=True)
                    probe_proc, probe_cdp = self._launch_cdp_browser(
                        browser_bin=browser_bin,
                        is_portable_shell=is_portable_shell,
                        width=canvas_w,
                        height=canvas_h,
                        profile_dir=probe_profile,
                        use_gpu=False,
                        cancel_ev=cancel_ev,
                    )
                    dur_val, _ = _boot_page(probe_cdp, check_blank=False)
                    probed_duration = dur_val
            finally:
                if probe_cdp:
                    probe_cdp.close()
                _kill_process_tree(probe_proc)
                shutil.rmtree(probe_profile, ignore_errors=True)

            eff_duration = probed_duration
            max_dur_param = params.get("max_duration_sec")
            if isinstance(max_dur_param, (int, float)) and max_dur_param > 0:
                eff_duration = min(eff_duration, float(max_dur_param))
            total_frames = max(1, int(round(eff_duration * fps)))
            req_from = max(0, int(params.get("from_frame") or 0))
            req_to = min(total_frames, int(params.get("to_frame") or total_frames))
            if params.get("max_frames"):
                req_to = min(req_to, req_from + max(1, int(params["max_frames"])))
            frame_count = max(1, req_to - req_from)

            cpu_cores = os.cpu_count() or 4
            ram_gb = _detect_total_ram_gb()
            req_chunks = params.get("parallel_chunks")
            if isinstance(req_chunks, int) and req_chunks >= 1:
                n_chunks = max(1, min(4, req_chunks)) if frame_count >= 120 else 1
            else:
                n_chunks = 2 if (frame_count > 1200 and cpu_cores >= 8 and (ram_gb is None or ram_gb >= 12.0)) else 1
            if chunk_cap and chunk_cap > 0:
                n_chunks = min(n_chunks, int(chunk_cap))

            # For resumable / preemptible final renders, split long timelines into bounded segments
            # so pause/yield happens smoothly at a chunk boundary without discarding finished work.
            seg_count = n_chunks
            if not is_demo and frame_count >= 240:
                seg_count = max(n_chunks, min(24, math.ceil(frame_count / 300)))
            reused_chunks = 0
            tl_cp_data = {} if ignore_checkpoint else self._load_checkpoint(scratch_dir)
            tl_cp = dict(tl_cp_data.get("timeline_chunks") or {}) if isinstance(tl_cp_data.get("timeline_chunks"), dict) else {}
            cp_sig = f"{engine}:{out_w}x{out_h}@{fps}:{req_from}-{req_to}:{seg_count}"
            if tl_cp.get("sig") != cp_sig:
                tl_cp = {"sig": cp_sig, "done": []}
            done_chunk_set: set[int] = set(int(x) for x in (tl_cp.get("done") or []) if isinstance(x, int))

            progress_lock = threading.Lock()
            chunk_done: dict[int, int] = {}
            last_report_state = {"pct": -1, "ts": 0.0}
            abort_ev = threading.Event()

            def _report_frames(c_idx: int, done_in_chunk: int) -> None:
                if progress_cb is None:
                    return
                with progress_lock:
                    chunk_done[c_idx] = done_in_chunk
                    total_done = min(frame_count, sum(chunk_done.values()))
                    elapsed = max(0.001, time.monotonic() - t_render_start)
                    fps_rate = total_done / elapsed
                    eta = int((frame_count - total_done) / max(0.1, fps_rate)) if total_done > 0 else -1
                    pct = min(94, 42 + int(total_done * 50 / max(1, frame_count)))
                    now_t = time.monotonic()
                    if total_done == frame_count or pct > last_report_state["pct"] or (now_t - last_report_state["ts"] >= 4.0):
                        last_report_state["pct"] = pct
                        last_report_state["ts"] = now_t
                        eta_txt = f" · 预计剩余 {eta}s" if eta >= 0 else ""
                        progress_cb(
                            "rendering",
                            pct,
                            f"本机渲染 {total_done}/{frame_count} 帧（{fps_rate:.1f} fps{eta_txt}）",
                        )

            def _render_chunk(c_idx: int, f_start: int, f_end: int, target_mp4: Path, chunk_audio: Path | None) -> None:
                ff_args = [
                    str(ffmpeg_bin), "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "image2pipe", "-vcodec", "mjpeg" if frame_format == "jpeg" else "png",
                    "-framerate", str(fps), "-i", "pipe:0",
                ]
                if chunk_audio is not None:
                    ff_args.extend(["-i", str(chunk_audio)])
                ff_args.extend([
                    "-vf", f"scale={out_w}:{out_h}:flags=lanczos,format=yuv420p",
                    "-c:v", "libx264", "-preset", ff_preset, "-crf", crf,
                ])
                if target_br_kbps > 0:
                    ff_args.extend(["-maxrate", f"{target_br_kbps}k", "-bufsize", f"{target_br_kbps * 2}k"])
                if ff_tune:
                    ff_args.extend(["-tune", ff_tune])
                ff_args.extend([
                    "-pix_fmt", "yuv420p", "-profile:v", "high", "-level", "4.1",
                    "-r", str(fps),
                ])
                if chunk_audio is not None:
                    ff_args.extend([
                        "-c:a", "aac", "-b:a", f"{audio_br_kbps}k",
                        "-ar", str(audio_sr), "-ac", str(audio_channels),
                        "-af", "apad", "-shortest",
                    ])
                else:
                    ff_args.append("-an")
                ff_args.extend(["-movflags", "+faststart", str(target_mp4)])

                ff_popen_kwargs = _subprocess_kwargs(low_priority=True)
                if os.name == "nt":
                    ff_popen_kwargs["creationflags"] = ff_popen_kwargs.get("creationflags", 0) | getattr(
                        subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200
                    )
                else:
                    ff_popen_kwargs["start_new_session"] = True
                    ff_popen_kwargs.pop("preexec_fn", None)

                shot_params: dict[str, Any] = {"format": frame_format, "fromSurface": True}
                if frame_format == "jpeg":
                    shot_params["quality"] = jpeg_quality
                    shot_params["optimizeForSpeed"] = True
                if clip_scale < 0.999:
                    shot_params["clip"] = {
                        "x": 0,
                        "y": 0,
                        "width": canvas_w,
                        "height": canvas_h,
                        "scale": round(clip_scale, 6),
                    }

                last_exc: Exception | None = None
                for attempt in range(1, 3):
                    prof_dir = scratch_dir / f"cdp-c{c_idx}-a{attempt}-{secrets.token_hex(3)}"
                    b_proc: subprocess.Popen | None = None
                    cdp: _MinimalCDPClient | None = None
                    ff_proc: subprocess.Popen | None = None
                    try:
                        b_proc, cdp = self._launch_cdp_browser(
                            browser_bin=browser_bin,
                            is_portable_shell=is_portable_shell,
                            width=canvas_w,
                            height=canvas_h,
                            profile_dir=prof_dir,
                            use_gpu=effective_gpu,
                            cancel_ev=cancel_ev,
                        )
                        _boot_page(cdp, check_blank=False)
                        ff_proc = subprocess.Popen(
                            ff_args,
                            stdin=subprocess.PIPE,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE,
                            env=ff_env,
                            **ff_popen_kwargs,
                        )
                        assert ff_proc.stdin is not None
                        ff_err_chunks: list[bytes] = []

                        def _drain_ff_err() -> None:
                            assert ff_proc is not None and ff_proc.stderr is not None
                            try:
                                while True:
                                    b = ff_proc.stderr.read(4096)
                                    if not b:
                                        break
                                    if len(ff_err_chunks) < 32:
                                        ff_err_chunks.append(b)
                            except OSError:
                                pass

                        t_ff_err = threading.Thread(target=_drain_ff_err, name=f"ff-err-{c_idx}", daemon=True)
                        t_ff_err.start()
                        c_total = f_end - f_start
                        for idx_in_chunk, frame_i in enumerate(range(f_start, f_end), start=1):
                            if cancel_ev.is_set() or abort_ev.is_set():
                                raise RuntimeError("视频渲染任务已被取消")
                            t_sec = frame_i / float(fps)
                            cdp.eval_value(
                                seek_template.format(t=f"{t_sec:.6f}"),
                                await_promise=False,
                                timeout=25.0,
                                return_value=False,
                            )
                            shot_res = cdp.call("Page.captureScreenshot", shot_params, timeout=30.0)
                            raw_img = base64.b64decode(shot_res.get("data") or "")
                            if not raw_img:
                                raise RuntimeError(f"第 {frame_i} 帧截屏返回空数据")
                            ff_proc.stdin.write(raw_img)
                            if idx_in_chunk == c_total or idx_in_chunk % 15 == 0:
                                _report_frames(c_idx, idx_in_chunk)
                        ff_proc.stdin.close()
                        ff_proc.wait(timeout=240)
                        t_ff_err.join(timeout=5)
                        ff_err_bytes = b"".join(ff_err_chunks)
                        if ff_proc.returncode != 0 or not target_mp4.is_file() or target_mp4.stat().st_size == 0:
                            err_tail = ff_err_bytes.decode("utf-8", errors="replace")[-400:]
                            raise RuntimeError(f"本机 FFmpeg 分块编码失败 (code={ff_proc.returncode}): {err_tail}")
                        return
                    except Exception as exc:
                        last_exc = exc
                        if cancel_ev.is_set() or abort_ev.is_set() or attempt >= 2:
                            raise
                    finally:
                        if cdp:
                            cdp.close()
                        _kill_process_tree(b_proc)
                        if ff_proc is not None and ff_proc.poll() is None:
                            _kill_process_tree(ff_proc)
                        shutil.rmtree(prof_dir, ignore_errors=True)
                if last_exc:
                    raise last_exc

            if seg_count == 1:
                _render_chunk(0, req_from, req_to, out_mp4, audio_path)
            else:
                step_size = math.ceil(frame_count / seg_count)
                chunk_specs: list[tuple[int, int, int, Path]] = []
                for ci in range(seg_count):
                    a = req_from + ci * step_size
                    b = min(req_to, a + step_size)
                    if a < b:
                        chunk_specs.append((ci, a, b, scratch_dir / f"chunk_{ci:02d}.mp4"))

                # Pre-credit already completed chunks from checkpoint
                pending_specs: list[tuple[int, int, int, Path]] = []
                for ci, a, b, c_mp4 in chunk_specs:
                    if ci in done_chunk_set and c_mp4.is_file() and c_mp4.stat().st_size > 0:
                        reused_chunks += 1
                        chunk_done[ci] = b - a
                    else:
                        pending_specs.append((ci, a, b, c_mp4))

                if reused_chunks > 0 and progress_cb:
                    _report_frames(chunk_specs[0][0], chunk_done.get(chunk_specs[0][0], 0))

                max_workers = max(1, min(n_chunks, len(pending_specs) or 1))
                idx_cursor = 0
                while idx_cursor < len(pending_specs):
                    self._check_cancelled(cancel_ev)
                    if pause_ev is not None and pause_ev.is_set():
                        tl_cp["done"] = sorted(done_chunk_set)
                        tl_cp_data["timeline_chunks"] = tl_cp
                        tl_cp_data["percent"] = min(94, 42 + int(sum(chunk_done.values()) * 50 / max(1, frame_count)))
                        self._save_checkpoint(scratch_dir, tl_cp_data)
                        raise PausePreemptedError(self._pause_reasons.get(job_id, "deadline_preempt"), tl_cp_data)
                    if yield_ev is not None and yield_ev.is_set():
                        _GLOBAL_RENDER_GATE.wait_through_yield(
                            job_id,
                            yield_ev,
                            cancel_ev=cancel_ev,
                            pause_ev=pause_ev,
                            on_yield=lambda: progress_cb(
                                "yielded",
                                min(94, 42 + int(sum(chunk_done.values()) * 50 / max(1, frame_count))),
                                "已礼让前台预览任务，稍后自动续跑…",
                            ) if progress_cb else None,
                        )
                    batch = pending_specs[idx_cursor : idx_cursor + max_workers]
                    idx_cursor += len(batch)
                    if len(batch) == 1:
                        ci, a, b, c_mp4 = batch[0]
                        _render_chunk(ci, a, b, c_mp4, None)
                        done_chunk_set.add(ci)
                    else:
                        pool = ThreadPoolExecutor(max_workers=len(batch))
                        futs = {
                            pool.submit(_render_chunk, ci, a, b, c_mp4, None): ci
                            for ci, a, b, c_mp4 in batch
                        }
                        try:
                            for fut in as_completed(futs):
                                fut.result()
                                done_chunk_set.add(futs[fut])
                        except BaseException:
                            abort_ev.set()
                            raise
                        finally:
                            pool.shutdown(wait=True, cancel_futures=True)
                    tl_cp["done"] = sorted(done_chunk_set)
                    tl_cp_data["timeline_chunks"] = tl_cp
                    tl_cp_data["percent"] = min(94, 42 + int(sum(chunk_done.values()) * 50 / max(1, frame_count)))
                    self._save_checkpoint(scratch_dir, tl_cp_data)

                concat_txt = scratch_dir / "concat.txt"
                concat_txt.write_text(
                    "\n".join(f"file '{c_mp4.as_posix()}'" for _, _, _, c_mp4 in chunk_specs) + "\n",
                    encoding="utf-8",
                )
                video_only = scratch_dir / "video_only.mp4"
                c_res = self._run_ffmpeg(
                    ["-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(concat_txt), "-c", "copy", str(video_only)],
                    ffmpeg_bin=ffmpeg_bin,
                    pack_dir=ffmpeg_pack_dirs[0] if ffmpeg_pack_dirs else ffmpeg_bin.parent,
                    cancel_ev=cancel_ev,
                    timeout=180,
                )
                if c_res.returncode != 0 or not video_only.is_file():
                    raise RuntimeError(f"分块视频拼接失败: {(c_res.stderr or '')[-400:]}")
                if audio_path is not None:
                    mux_res = self._run_ffmpeg(
                        [
                            "-y", "-v", "error",
                            "-i", str(video_only), "-i", str(audio_path),
                            "-c:v", "copy", "-c:a", "aac", "-b:a", f"{audio_br_kbps}k",
                            "-ar", str(audio_sr), "-ac", str(audio_channels),
                            "-af", "apad", "-shortest", "-movflags", "+faststart", str(out_mp4),
                        ],
                        ffmpeg_bin=ffmpeg_bin,
                        pack_dir=ffmpeg_pack_dirs[0] if ffmpeg_pack_dirs else ffmpeg_bin.parent,
                        cancel_ev=cancel_ev,
                        timeout=240,
                    )
                    if mux_res.returncode != 0 or not out_mp4.is_file():
                        raise RuntimeError(f"音画封装失败: {(mux_res.stderr or '')[-400:]}")
                else:
                    shutil.move(str(video_only), str(out_mp4))

            render_elapsed = round(time.monotonic() - t_render_start, 2)
            actual_dur = round(frame_count / float(fps), 2)
            video_reg = self.assets.register(
                out_mp4,
                job_id=job_id,
                modality="video",
                title=f"本机渲染{'小样' if is_demo else '成片'}（{engine}）",
                width=out_w,
                height=out_h,
                duration_sec=actual_dur,
            )
            video_reg["role"] = "video"
            registered: list[dict[str, Any]] = [video_reg]

            cover_cfg = params.get("covers") if isinstance(params.get("covers"), dict) else {}
            if cover_cfg.get("enabled"):
                if progress_cb:
                    progress_cb("rendering", 96, "本机正在抽取并合成发布封面...")
                registered.extend(
                    self._render_timeline_covers(
                        job_id=job_id,
                        video_path=out_mp4,
                        duration=actual_dur,
                        cover_cfg=cover_cfg,
                        engine_preset=preset_cfg,
                        ffmpeg_bin=ffmpeg_bin,
                        ffmpeg_pack_dirs=ffmpeg_pack_dirs,
                        output_dir=output_dir,
                    )
                )

            return {
                "engine": engine,
                "video_path": str(out_mp4),
                "frame_count": frame_count,
                "fps": fps,
                "chunks": seg_count,
                "reused_chunks": reused_chunks,
                "gpu_accelerated": effective_gpu,
                "browser_kind": "portable_headless_shell" if is_portable_shell else "host_browser",
                "render_elapsed_sec": render_elapsed,
                "avg_fps": round(frame_count / max(0.01, render_elapsed), 2),
                "client_preprocessed": bool(preprocess_info.get("client_preprocessed", False)),
                "audio_mixed_on_client": bool(preprocess_info.get("audio_mixed_on_client", False)),
                "word_alignment": preprocess_info.get("word_alignment"),
                "preprocess_elapsed_sec": preprocess_elapsed,
                "registered_outputs": registered,
            }
        finally:
            try:
                http_server.shutdown()
                http_server.server_close()
            except Exception:
                pass

    def _op_render_pixel_video(
        self,
        job_id: str,
        params: dict[str, Any],
        scratch_dir: Path,
        output_dir: Path,
        cancel_ev: threading.Event,
        *,
        progress_cb: Callable[[str, int, str], None] | None = None,
    ) -> dict[str, Any]:
        """Render authentic Jaycen v5 Pixel Explainer video locally using `pack-pixel-jaycen` + `pack-media-core`."""
        import importlib
        import importlib.util

        self._check_cancelled(cancel_ev)
        t_start = time.monotonic()

        render_tier = str(params.get("render_tier") or "final").strip().lower()
        is_demo = render_tier == "demo"
        bundle_archive = Path(str(params.get("bundle_archive") or "")).expanduser()
        if not bundle_archive.is_file():
            raise RuntimeError(f"像素视频渲染包不存在: {bundle_archive}")

        audio_src = Path(str(params.get("audio_file") or "")).expanduser()
        if not audio_src.is_file():
            raise RuntimeError(f"像素视频配音文件不存在: {audio_src}")

        pj_resolved = self.plugin_mgr.resolve_pack_dir("pack-pixel-jaycen")
        if not pj_resolved:
            raise RuntimeError("缺少必需插件包 pack-pixel-jaycen，请先安装后再渲染像素视频")
        pj_dir = Path(pj_resolved[1])
        scripts_dir = pj_dir / "scripts"
        pixel_script = scripts_dir / "pixel_video.py"
        if not pixel_script.is_file():
            raise RuntimeError(f"pack-pixel-jaycen 中缺少 scripts/pixel_video.py ({pj_dir})")

        ff_resolved = self.plugin_mgr.resolve_entry("pack-media-core", "ffmpeg")
        if ff_resolved:
            _, ffmpeg_bin = ff_resolved
            ffmpeg_pack_dirs = [ffmpeg_bin.parents[1]]
        else:
            sys_ff = shutil.which("ffmpeg")
            if not sys_ff:
                raise RuntimeError("缺少 pack-media-core FFmpeg，无法编码像素视频")
            ffmpeg_bin = Path(sys_ff)
            ffmpeg_pack_dirs = []

        work_dir = scratch_dir / "pixel_work"
        work_dir.mkdir(parents=True, exist_ok=True)
        self._safe_extract_bundle(bundle_archive, work_dir)

        narration_wav = work_dir / "narration.wav"
        if audio_src.suffix.lower() == ".wav":
            shutil.copy2(audio_src, narration_wav)
        else:
            if progress_cb:
                progress_cb("rendering", 44, "本机正在解码配音音频...")
            dec_res = self._run_ffmpeg(
                [
                    "-y", "-v", "error", "-nostdin",
                    "-i", str(audio_src),
                    "-vn", "-ac", "1", "-ar", "48000", "-c:a", "pcm_s16le",
                    str(narration_wav),
                ],
                ffmpeg_bin=ffmpeg_bin,
                pack_dir=ffmpeg_pack_dirs[0] if ffmpeg_pack_dirs else ffmpeg_bin.parent,
                cancel_ev=cancel_ev,
                timeout=120,
            )
            if dec_res.returncode != 0 or not narration_wav.is_file():
                raise RuntimeError(f"配音解码失败: {(dec_res.stderr or '')[-300:]}")

        manifest_path = work_dir / "job.json"
        if not manifest_path.is_file():
            raise RuntimeError("像素视频渲染包中缺少 job.json")
        spec = json.loads(manifest_path.read_text(encoding="utf-8"))
        cover_cfg = params.get("covers") if isinstance(params.get("covers"), dict) else {}
        if not cover_cfg.get("enabled", True):
            spec["external_covers"] = True
        else:
            spec["external_covers"] = False
        manifest_path.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")

        if progress_cb:
            progress_cb(
                "rendering",
                50,
                f"本机正在运行 Jaycen v5 像素精灵渲染（{'极轻小样' if is_demo else '高清正片'}）...",
            )

        # Resolve optional CJK fallback font from pack-fonts-cjk
        cjk_font_path = ""
        font_resolved = self.plugin_mgr.resolve_pack_dir("pack-fonts-cjk")
        if font_resolved:
            for cand in sorted(Path(font_resolved[1]).rglob("*")):
                if cand.is_file() and cand.suffix.lower() in (".ttf", ".otf", ".ttc"):
                    cjk_font_path = str(cand)
                    break

        old_env_ffmpeg = os.environ.get("PIXKIT_FFMPEG")
        old_env_font = os.environ.get("PIXKIT_FONT")
        old_sys_path = list(sys.path)
        saved_mods: dict[str, Any] = {}
        isolated_names = (
            "pixel_video",
            "pixkit",
            "jaycen_bridge",
            "content_objects",
            "video_schemes",
            "video_story",
            "video_validation",
            "pyav_media",
            "preflight",
            "hongguo_kit",
            "film_kit",
            "scene_kit",
            "chart_kit",
            "motion_kit",
            "character_kit",
            "audio_kit",
            "style_presets",
        )
        try:
            os.environ["PIXKIT_FFMPEG"] = str(ffmpeg_bin)
            if cjk_font_path:
                os.environ["PIXKIT_FONT"] = cjk_font_path
            for mname in isolated_names:
                if mname in sys.modules:
                    saved_mods[mname] = sys.modules.pop(mname)
            sys.path.insert(0, str(scripts_dir))
            up_dir = scripts_dir / "jaycen_upstream"
            if up_dir.is_dir():
                sys.path.insert(0, str(up_dir))

            pv_spec = importlib.util.spec_from_file_location("pixel_video", pixel_script)
            if pv_spec is None or pv_spec.loader is None:
                raise RuntimeError("无法加载 pack-pixel-jaycen/scripts/pixel_video.py")
            pv_mod = importlib.util.module_from_spec(pv_spec)
            sys.modules["pixel_video"] = pv_mod
            pv_spec.loader.exec_module(pv_mod)

            if is_demo:
                demo_fps = max(8, min(15, int(params.get("fps") or 12)))
                orig_load_engine = pv_mod.load_engine

                def _demo_load_engine(sdir, *, aspect_ratio="9:16"):
                    mod = orig_load_engine(sdir, aspect_ratio=aspect_ratio)
                    mod.FPS = demo_fps
                    return mod

                pv_mod.load_engine = _demo_load_engine
                pv_mod.run_jaycen_qa_check = lambda *a, **kw: {"skipped": "demo_tier", "fatal_errors": []}
                pv_mod.verify_render = lambda *a, **kw: {"demo": True}
            else:
                orig_verify = pv_mod.verify_render

                def _client_verify_render(directory, scheme, expected_duration, *, covers=True, aspect_ratio=None):
                    try:
                        return orig_verify(directory, scheme, expected_duration, covers=covers, aspect_ratio=aspect_ratio)
                    except Exception:
                        # Bare thick-client environments may lack PyAV/ffprobe; validate via pack-media-core ffmpeg probe
                        vid_p = Path(directory) / "video.mp4"
                        if not vid_p.is_file() or vid_p.stat().st_size < 1024:
                            raise
                        probed = self._op_media_probe({"input_file": str(vid_p)})
                        if not probed.get("ok"):
                            raise
                        return probed

                pv_mod.verify_render = _client_verify_render

            pv_mod.render(manifest_path, pj_dir)
        finally:
            if old_env_ffmpeg is None:
                os.environ.pop("PIXKIT_FFMPEG", None)
            else:
                os.environ["PIXKIT_FFMPEG"] = old_env_ffmpeg
            if old_env_font is None:
                os.environ.pop("PIXKIT_FONT", None)
            else:
                os.environ["PIXKIT_FONT"] = old_env_font
            sys.path[:] = old_sys_path
            for mname in isolated_names:
                sys.modules.pop(mname, None)
            sys.modules.update(saved_mods)

        self._check_cancelled(cancel_ev)
        rendered_mp4 = work_dir / "video.mp4"
        if not rendered_mp4.is_file() or rendered_mp4.stat().st_size < 1024:
            raise RuntimeError("Jaycen v5 像素渲染未生成有效 video.mp4")

        output_dir.mkdir(parents=True, exist_ok=True)
        out_mp4 = output_dir / "video.mp4"
        target_w = int(params.get("width") or (640 if is_demo else 1920))
        target_h = int(params.get("height") or (360 if is_demo else 1080))
        target_fps = int(params.get("fps") or (12 if is_demo else 30))

        if is_demo and target_w > 0 and target_h > 0 and target_w < 1920:
            if progress_cb:
                progress_cb("rendering", 92, f"本机正在压制极轻预览小样 ({target_w}x{target_h})...")
            scale_res = self._run_ffmpeg(
                [
                    "-y", "-v", "error", "-nostdin",
                    "-i", str(rendered_mp4),
                    "-vf", f"scale={target_w}:{target_h}:flags=neighbor",
                    "-c:v", "libx264", "-preset", "ultrafast", "-crf", "26",
                    "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "96k", "-ac", "1",
                    "-movflags", "+faststart",
                    str(out_mp4),
                ],
                ffmpeg_bin=ffmpeg_bin,
                pack_dir=ffmpeg_pack_dirs[0] if ffmpeg_pack_dirs else ffmpeg_bin.parent,
                cancel_ev=cancel_ev,
                timeout=180,
            )
            if scale_res.returncode != 0 or not out_mp4.is_file():
                shutil.copy2(rendered_mp4, out_mp4)
        else:
            shutil.copy2(rendered_mp4, out_mp4)

        render_elapsed = round(time.monotonic() - t_start, 2)
        duration_sec = float(params.get("duration_sec") or 0.0)
        video_reg = self.assets.register(
            out_mp4,
            job_id=job_id,
            modality="video",
            title=f"本机像素精灵{'小样' if is_demo else '成片'}（Jaycen v5）",
            width=target_w,
            height=target_h,
            duration_sec=duration_sec,
        )
        video_reg["role"] = "video"
        registered: list[dict[str, Any]] = [video_reg]

        for role, fname, label in (
            ("portrait", "cover-portrait.png", "像素风竖版封面 (3:4)"),
            ("landscape", "cover-landscape.png", "像素风横版封面 (4:3)"),
        ):
            csrc = work_dir / fname
            if csrc.is_file() and csrc.stat().st_size > 256:
                cdst = output_dir / fname
                shutil.copy2(csrc, cdst)
                creg = self.assets.register(
                    cdst,
                    job_id=job_id,
                    modality="image",
                    title=label,
                )
                creg["role"] = role
                registered.append(creg)

        return {
            "engine": "pixel",
            "video_path": str(out_mp4),
            "fps": target_fps,
            "frame_count": max(1, int(round(duration_sec * target_fps))),
            "chunks": 1,
            "gpu_accelerated": False,
            "browser_kind": "python_jaycen_v5",
            "render_elapsed_sec": render_elapsed,
            "avg_fps": round((duration_sec * target_fps) / max(0.01, render_elapsed), 2),
            "client_preprocessed": False,
            "audio_mixed_on_client": True,
            "registered_outputs": registered,
        }

    def _op_plugin_run_signed(
        self,
        job_id: str,
        params: dict[str, Any],
        scratch_dir: Path,
        output_dir: Path,
        cancel_ev: threading.Event,
        *,
        step_id: str = "plugin",
        progress_cb: Callable[[str, int, str], None] | None = None,
    ) -> dict[str, Any]:
        """Execute a strictly SHA-256-verified COS plugin pack entrypoint inside a sandboxed context.

        Enforces 4 security redlines:
        1. Strong SHA-256 lock matching installed pack archive hash (and optional manifest file_hashes).
        2. Entrypoint MUST be explicitly declared in pack `manifest.json["allowed_entrypoints"]`,
           rejecting path traversal, absolute paths, symlinks, non-.py files, and private callables.
        3. Sandboxed context: writes/outputs restricted strictly inside `scratch_dir`/`output_dir`.
        4. No arbitrary shell: native helpers only run manifest-declared pack binaries with shell=False.
        """
        import importlib.util

        self._check_cancelled(cancel_ev)
        t_start = time.monotonic()

        pack_id = str(params.get("pack_id") or "").strip()
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{1,63}", pack_id):
            raise PermissionError(f"安全校验拒绝：非法的插件包标识 {pack_id!r}")

        expected_sha256 = str(params.get("expected_sha256") or "").strip().lower()
        if not re.fullmatch(r"[0-9a-f]{64}", expected_sha256):
            raise PermissionError("安全校验拒绝：plugin.run_signed 必须提供有效的 64 位 SHA-256 签名")

        entrypoint = str(params.get("entrypoint") or "").strip()
        if ":" not in entrypoint or entrypoint.count(":") != 1:
            raise PermissionError(f"安全校验拒绝：entrypoint 格式无效（应为 module.py:func）: {entrypoint!r}")
        rel_mod_str, func_name = [p.strip() for p in entrypoint.split(":", 1)]
        if (
            not rel_mod_str
            or rel_mod_str.startswith("/")
            or rel_mod_str.startswith("\\")
            or "\\" in rel_mod_str
            or ".." in Path(rel_mod_str).parts
            or not rel_mod_str.endswith(".py")
        ):
            raise PermissionError(f"安全校验拒绝：entrypoint 路径越界或非 Python 脚本: {entrypoint!r}")
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", func_name):
            raise PermissionError(f"安全校验拒绝：entrypoint 函数名不合法: {func_name!r}")

        requested_version = str(params.get("version") or "").strip() or None
        resolved = self.plugin_mgr.resolve_pack_dir(pack_id, version_spec=requested_version)
        if not resolved:
            raise RuntimeError(f"缺少签名插件包 {pack_id}（version={requested_version or 'latest'}）")
        installed_ver, pack_dir, meta = resolved
        if requested_version and not requested_version.startswith("^") and installed_ver != requested_version:
            raise PermissionError(
                f"安全校验拒绝：插件包 {pack_id} 版本不匹配（期望 {requested_version}，实际 {installed_ver}）"
            )

        actual_sha256 = str(meta.get("sha256") or "").strip().lower()
        if not actual_sha256 or actual_sha256 != expected_sha256:
            raise PermissionError(
                f"安全校验拒绝：插件包 {pack_id}@{installed_ver} SHA-256 签名不匹配"
            )

        pack_real = pack_dir.resolve()
        manifest_path = pack_real / "manifest.json"
        if not manifest_path.is_file() or manifest_path.is_symlink():
            raise PermissionError(f"安全校验拒绝：插件包 {pack_id} 缺少合法 manifest.json")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(manifest, dict):
            raise PermissionError(f"安全校验拒绝：插件包 {pack_id} manifest.json 格式无效")

        # Redline 1b: Optional per-file integrity hashes inside manifest.json
        file_hashes = manifest.get("file_hashes")
        if isinstance(file_hashes, dict):
            for frel, fsha in file_hashes.items():
                frel_s = str(frel or "").strip()
                if not frel_s or frel_s.startswith("/") or ".." in Path(frel_s).parts:
                    raise PermissionError(f"安全校验拒绝：manifest file_hashes 包含非法路径 {frel_s!r}")
                ftarget = (pack_real / frel_s).resolve()
                if not ftarget.is_relative_to(pack_real) or not ftarget.is_file() or ftarget.is_symlink():
                    raise PermissionError(f"安全校验拒绝：签名文件缺失或越界 {frel_s!r}")
                if _sha256_file(ftarget).lower() != str(fsha or "").strip().lower():
                    raise PermissionError(f"安全校验拒绝：插件文件被篡改 {frel_s!r}")

        # Redline 2: Manifest explicit allowed_entrypoints whitelist
        allowed_eps = manifest.get("allowed_entrypoints")
        if not isinstance(allowed_eps, list) or entrypoint not in [str(x).strip() for x in allowed_eps]:
            raise PermissionError(
                f"安全校验拒绝：entrypoint {entrypoint!r} 未在 {pack_id} manifest.json allowed_entrypoints 白名单中声明"
            )

        raw_target = pack_real / rel_mod_str
        if raw_target.is_symlink():
            raise PermissionError(f"安全校验拒绝：禁止执行符号链接入口 {rel_mod_str!r}")
        target_file = raw_target.resolve()
        if not target_file.is_relative_to(pack_real) or not target_file.is_file():
            raise PermissionError(f"安全校验拒绝：入口脚本越界或不存在 {rel_mod_str!r}")

        # Redline 3: Sandboxed directories & controlled context
        safe_sid = re.sub(r"[^A-Za-z0-9_-]+", "_", str(step_id or "plugin"))[:32]
        work_dir = (scratch_dir / f"signed_{safe_sid}").resolve()
        work_dir.mkdir(parents=True, exist_ok=True)
        out_real = output_dir.resolve()
        out_real.mkdir(parents=True, exist_ok=True)

        ff_resolved = self.plugin_mgr.resolve_entry("pack-media-core", "ffmpeg")
        ffmpeg_bin = ff_resolved[1] if ff_resolved else (Path(shutil.which("ffmpeg")) if shutil.which("ffmpeg") else None)
        ffmpeg_pack_dir = ff_resolved[1].parents[1] if ff_resolved else (ffmpeg_bin.parent if ffmpeg_bin else None)
        ffprobe_resolved = self.plugin_mgr.resolve_entry("pack-media-core", "ffprobe")
        ffprobe_bin = ffprobe_resolved[1] if ffprobe_resolved else (Path(shutil.which("ffprobe")) if shutil.which("ffprobe") else None)

        fonts_dir: Path | None = None
        cjk_font_path: Path | None = None
        font_resolved = self.plugin_mgr.resolve_pack_dir("pack-fonts-cjk")
        if font_resolved:
            fonts_dir = Path(font_resolved[1]).resolve()
            for cand in sorted(fonts_dir.rglob("*")):
                if cand.is_file() and cand.suffix.lower() in (".ttf", ".otf", ".ttc"):
                    cjk_font_path = cand.resolve()
                    break

        registered_outputs: list[dict[str, Any]] = []

        def _register_output(
            file_path: str | Path,
            *,
            modality: str = "file",
            title: str = "",
            role: str = "",
            width: int | None = None,
            height: int | None = None,
            duration_sec: float | None = None,
            extra: dict[str, Any] | None = None,
        ) -> dict[str, Any]:
            fp = Path(file_path).resolve()
            if not fp.is_relative_to(out_real) or not fp.is_file() or fp.is_symlink():
                raise PermissionError(f"安全校验拒绝：插件输出路径超出受控输出目录 {file_path}")
            reg = self.assets.register(
                fp,
                job_id=job_id,
                modality=modality,
                title=title or fp.name,
                width=width,
                height=height,
                duration_sec=duration_sec,
            )
            if role:
                reg["role"] = role
            if isinstance(extra, dict):
                for ek, ev in extra.items():
                    if ek not in ("local_asset_id", "local_path", "job_id"):
                        reg[ek] = ev
            registered_outputs.append(reg)
            return reg

        def _run_ffmpeg_safe(args: list[str], *, timeout: int = 300) -> subprocess.CompletedProcess:
            if not ffmpeg_bin:
                raise RuntimeError("缺少 pack-media-core FFmpeg，无法执行音视频处理")
            if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
                raise PermissionError("安全校验拒绝：FFmpeg 参数必须为字符串列表")
            return self._run_ffmpeg(
                args,
                ffmpeg_bin=ffmpeg_bin,
                pack_dir=ffmpeg_pack_dir or ffmpeg_bin.parent,
                cancel_ev=cancel_ev,
                timeout=timeout,
            )

        def _run_pack_binary_safe(
            bin_pack_id: str,
            entry_name: str,
            args: list[str],
            *,
            timeout: int = 300,
        ) -> subprocess.CompletedProcess:
            if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
                raise PermissionError("安全校验拒绝：二进制参数必须为字符串列表")
            bin_res = self.plugin_mgr.resolve_entry(bin_pack_id, entry_name)
            if not bin_res:
                raise PermissionError(f"安全校验拒绝：未在已安装插件包中声明可执行入口 {bin_pack_id}:{entry_name}")
            _, bin_path = bin_res
            env = self.plugin_mgr.isolated_env([bin_path.parents[1]])
            return subprocess.run(
                [str(bin_path), *args],
                cwd=str(work_dir),
                env=env,
                capture_output=True,
                text=True,
                errors="replace",
                timeout=timeout,
                check=False,
                shell=False,
                **_subprocess_kwargs(low_priority=True),
            )

        def _extract_archive_safe(archive_path: str | Path, subdir: str = "") -> Path:
            dst = (work_dir / subdir).resolve() if subdir else work_dir
            if not dst.is_relative_to(work_dir):
                raise PermissionError("安全校验拒绝：解压目录越界")
            dst.mkdir(parents=True, exist_ok=True)
            self._safe_extract_bundle(Path(archive_path), dst)
            return dst

        def _resolve_dep_pack_dir(dep_pack_id: str, version_spec: str | None = None) -> Path | None:
            dep = self.plugin_mgr.resolve_pack_dir(dep_pack_id, version_spec=version_spec)
            return Path(dep[1]).resolve() if dep else None

        ctx: dict[str, Any] = {
            "job_id": job_id,
            "pack_id": pack_id,
            "pack_version": installed_ver,
            "pack_dir": pack_real,
            "work_dir": work_dir,
            "output_dir": out_real,
            "ffmpeg_bin": ffmpeg_bin,
            "ffprobe_bin": ffprobe_bin,
            "fonts_dir": fonts_dir,
            "cjk_font_path": cjk_font_path,
            "runtime_policy": get_runtime_policy(),
            "progress_cb": progress_cb or (lambda _st, _pct, _msg: None),
            "cancel_ev": cancel_ev,
            "check_cancelled": lambda: self._check_cancelled(cancel_ev),
            "register_output": _register_output,
            "run_ffmpeg": _run_ffmpeg_safe,
            "run_pack_binary": _run_pack_binary_safe,
            "extract_archive": _extract_archive_safe,
            "resolve_pack_dir": _resolve_dep_pack_dir,
            "plugin_mgr": self.plugin_mgr,
            "runner": self,
        }

        plugin_args = params.get("args") if isinstance(params.get("args"), dict) else {}
        mod_name = f"_acq_signed_plugin_{re.sub(r'[^A-Za-z0-9_]', '_', pack_id)}_{secrets.token_hex(4)}"
        spec = importlib.util.spec_from_file_location(mod_name, str(target_file))
        if spec is None or spec.loader is None:
            raise RuntimeError(f"无法加载签名插件模块: {target_file}")

        old_sys_path = list(sys.path)
        pack_scripts_dir = str(target_file.parent)
        if pack_scripts_dir not in sys.path:
            sys.path.insert(0, pack_scripts_dir)
        if str(pack_real) not in sys.path:
            sys.path.insert(0, str(pack_real))
        try:
            module = importlib.util.module_from_spec(spec)
            sys.modules[mod_name] = module
            spec.loader.exec_module(module)
            fn = getattr(module, func_name, None)
            if not callable(fn):
                raise RuntimeError(f"签名插件入口不可调用: {entrypoint}")
            raw_res = fn(ctx, plugin_args)
        finally:
            sys.modules.pop(mod_name, None)
            sys.path[:] = old_sys_path

        out_dict = dict(raw_res) if isinstance(raw_res, dict) else {"result": raw_res}
        # Validate any extra outputs returned directly by the plugin
        extra_regs = out_dict.get("registered_outputs")
        if isinstance(extra_regs, list):
            seen_ids = {r.get("local_asset_id") for r in registered_outputs}
            for item in extra_regs:
                if not isinstance(item, dict):
                    continue
                lp = Path(str(item.get("local_path") or "")).resolve()
                if not lp.is_relative_to(out_real):
                    raise PermissionError(f"安全校验拒绝：插件返回了沙箱外产物路径 {lp}")
                if item.get("local_asset_id") not in seen_ids:
                    registered_outputs.append(item)
                    seen_ids.add(item.get("local_asset_id"))

        out_dict["pack_id"] = pack_id
        out_dict["pack_version"] = installed_ver
        out_dict["entrypoint"] = entrypoint
        out_dict["signed_verified"] = True
        out_dict["elapsed_sec"] = round(time.monotonic() - t_start, 2)
        out_dict["registered_outputs"] = registered_outputs
        return out_dict

    def _measure_lufs(
        self,
        media_path: Path,
        *,
        ffmpeg_bin: Path,
        pack_dir: Path,
        cancel_ev: threading.Event,
    ) -> float | None:
        """Measure integrated loudness (LUFS) of a media file using FFmpeg loudnorm analysis."""
        res = self._run_ffmpeg(
            [
                "-hide_banner", "-nostdin",
                "-i", str(media_path),
                "-af", "loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json",
                "-f", "null", "-",
            ],
            ffmpeg_bin=ffmpeg_bin,
            pack_dir=pack_dir,
            cancel_ev=cancel_ev,
            timeout=90,
        )
        stderr = res.stderr or ""
        m = re.search(r'"input_i"\s*:\s*"([-+]?\d+(?:\.\d+)?)"', stderr)
        if m:
            try:
                val = float(m.group(1))
                if -70.0 <= val <= 0.0:
                    return round(val, 1)
            except ValueError:
                pass
        return None

    def _op_presenter_package(
        self,
        job_id: str,
        params: dict[str, Any],
        scratch_dir: Path,
        output_dir: Path,
        cancel_ev: threading.Event,
        *,
        progress_cb: Callable[[str, int, str], None] | None = None,
    ) -> dict[str, Any]:
        """Thick-client Digital Human / Talking-Head post-production packager (0 new tools).

        Supports dual modes sharing the exact same presenter raw footage (`presenter-source.mp4` or selfie video):
        - `classic`: backward-compatible FrameVideo layout (top branded header + presenter + timed bottom subtitles + 3:4/4:3 covers)
        - `enhanced` (lanshu-presenter Route 2): adds synchronized keypoint callout overlays, -16 LUFS broadcast loudness normalization,
          and a 3x3 9-grid quality contact sheet with automatic black-frame QC.
        Also supports optional `explainer_file` transition splice (`generate_transition`).
        """
        from PIL import Image, ImageDraw, ImageStat

        self._check_cancelled(cancel_ev)
        t_start = time.monotonic()

        ff_res = self.plugin_mgr.resolve_entry("pack-media-core", "ffmpeg")
        if ff_res:
            _, ffmpeg_bin = ff_res
            pack_dir = ffmpeg_bin.parents[1]
        else:
            sys_ff = shutil.which("ffmpeg")
            if not sys_ff:
                raise RuntimeError("隔离插件包 pack-media-core 未安装或缺少 ffmpeg")
            ffmpeg_bin = Path(sys_ff)
            pack_dir = ffmpeg_bin.parent

        in_file = Path(str(params.get("input_file") or "")).expanduser()
        if not in_file.is_file():
            raise RuntimeError(f"数字人/口播底片文件不存在: {in_file}")

        narration_raw = str(params.get("narration_file") or "").strip()
        narration_file = Path(narration_raw).expanduser() if narration_raw else None
        if narration_file is not None and not narration_file.is_file():
            narration_file = None

        explainer_raw = str(params.get("explainer_file") or "").strip()
        explainer_file = Path(explainer_raw).expanduser() if explainer_raw else None
        if explainer_raw and (explainer_file is None or not explainer_file.is_file()):
            raise RuntimeError(f"未找到动画底片文件（{explainer_raw}），已中止合成以避免退化为纯数字人")
        if explainer_file is not None and not explainer_file.is_file():
            explainer_file = None

        mode = str(params.get("packaging_mode") or "enhanced").strip().lower()
        if mode not in ("classic", "enhanced"):
            mode = "enhanced"
        enh_opts = params.get("enhance_options") if isinstance(params.get("enhance_options"), dict) else {}
        use_callouts = bool(enh_opts.get("keypoint_callouts", mode == "enhanced")) and mode == "enhanced"
        use_loudnorm = bool(enh_opts.get("loudnorm_lufs16", mode == "enhanced")) and mode == "enhanced"
        use_contact_sheet = bool(enh_opts.get("contact_sheet_9", mode == "enhanced")) and mode == "enhanced"

        aspect = str(params.get("aspect_ratio") or "9:16").strip()
        w, h = (1280, 720) if aspect == "16:9" else (720, 1280)
        fast_ffmpeg = os.environ.get("ACQUISITION_TEST_FAST_FFMPEG") == "1"
        fps = 8 if fast_ffmpeg else int(params.get("fps") or 24)

        accent_hex = str(params.get("accent_color") or "#226448").strip()
        if not re.fullmatch(r"#[0-9A-Fa-f]{6}", accent_hex):
            accent_hex = "#226448"
        accent_rgb = tuple(int(accent_hex[i:i + 2], 16) for i in (1, 3, 5))

        title = str(params.get("title") or "").strip()[:42]
        body = str(params.get("body") or "").strip()

        # Probe source duration
        probe_info = self._op_media_probe({"input_file": str(in_file)})
        duration_sec = float(probe_info.get("duration_sec") or params.get("duration_sec") or 6.0)
        if duration_sec <= 0.1:
            duration_sec = 6.0

        work_dir = scratch_dir / f"presenter_{mode}"
        work_dir.mkdir(parents=True, exist_ok=True)
        output_dir.mkdir(parents=True, exist_ok=True)

        # Optional transition composite: keep full explainer animation visible + overlay presenter PiP badge.
        # Never silently fall back to digital-human-only if explainer_file was requested!
        base_video = in_file
        is_explainer_transition = explainer_file is not None
        if is_explainer_transition and explainer_file is not None:
            if progress_cb:
                progress_cb("rendering", 46, "本机正在合成动画主体与数字人画中画转场...")
            spliced_mp4 = work_dir / "spliced.mp4"
            expl_probe = self._op_media_probe({"input_file": str(explainer_file)})
            expl_dur = float(expl_probe.get("duration_sec") or duration_sec)
            if expl_dur > 0.1:
                duration_sec = expl_dur
            badge_w = max(140, (int(round(w * 0.18)) // 2) * 2)
            margin_px = max(16, int(round(min(w, h) * 0.03)))
            story_w = max(320, ((w - badge_w - margin_px * 2) // 2) * 2)
            sp_res = self._run_ffmpeg(
                [
                    "-y", "-hide_banner", "-loglevel", "error", "-nostdin",
                    "-i", str(explainer_file),
                    "-i", str(in_file),
                    "-filter_complex",
                    (
                        f"[0:v]scale={story_w}:{h}:force_original_aspect_ratio=decrease,setsar=1,"
                        f"pad={w}:{h}:{margin_px}:(oh-ih)/2:color=#FFFFFF,fps={fps},format=yuv420p[story];"
                        f"[1:v]crop='min(iw,ih)':'min(iw,ih)':(iw-ow)/2:(ih-oh)*0.22,"
                        f"scale={badge_w}:{badge_w},setsar=1,fps={fps},format=yuv420p[pip];"
                        f"[story][pip]overlay=W-w-{margin_px}:{margin_px}:shortest=1[vout]"
                    ),
                    "-map", "[vout]",
                    "-map", "0:a?",
                    "-c:v", "libx264", "-preset", "ultrafast" if fast_ffmpeg else "veryfast", "-crf", "20",
                    "-c:a", "aac", "-b:a", "128k", "-shortest",
                    str(spliced_mp4),
                ],
                ffmpeg_bin=ffmpeg_bin,
                pack_dir=pack_dir,
                cancel_ev=cancel_ev,
                timeout=360,
            )
            if sp_res.returncode != 0 or not spliced_mp4.is_file() or spliced_mp4.stat().st_size <= 0:
                raise RuntimeError(f"本机动画与数字人转场合成失败: {(sp_res.stderr or '')[-360:]}")
            base_video = spliced_mp4
            sp_probe = self._op_media_probe({"input_file": str(base_video)})
            if sp_probe.get("duration_sec"):
                duration_sec = float(sp_probe["duration_sec"])

        # Measure input LUFS before normalization (enhanced mode)
        audio_source = narration_file or base_video
        input_lufs = None
        if use_loudnorm and not fast_ffmpeg:
            input_lufs = self._measure_lufs(audio_source, ffmpeg_bin=ffmpeg_bin, pack_dir=pack_dir, cancel_ev=cancel_ev)
        elif use_loudnorm:
            input_lufs = self._measure_lufs(audio_source, ffmpeg_bin=ffmpeg_bin, pack_dir=pack_dir, cancel_ev=cancel_ev)

        if progress_cb:
            progress_cb(
                "rendering",
                55,
                f"本机正在绘制数字人后期图层（{'增强包装模式' if mode == 'enhanced' else '经典兼容模式'}）...",
            )

        # For explainer+presenter transitions, keep the explainer's own typography/subtitles unobstructed
        # instead of stamping FrameVideo's white top header banner, callout boxes, and duplicate subtitles.
        header_png = work_dir / "header_overlay.png"
        ov = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(ov)
        if title and not is_explainer_transition:
            pad_x = 32 if w <= 720 else 48
            top_y = 34 if w <= 720 else 28
            box_h = 84 if w <= 720 else 74
            draw.rounded_rectangle(
                [pad_x, top_y, w - pad_x, top_y + box_h],
                radius=16,
                fill=(255, 255, 255, 232),
            )
            draw.rounded_rectangle(
                [pad_x + 14, top_y + 16, pad_x + 24, top_y + box_h - 16],
                radius=4,
                fill=(*accent_rgb, 255),
            )
            f_ttl = _load_cjk_font(30 if w <= 720 else 28, self.plugin_mgr)
            draw.text((pad_x + 38, top_y + (box_h - 34) // 2), title[:24], font=f_ttl, fill=(15, 23, 42, 255))

        # Mode watermark subtle pill on classic vs enhanced (small non-intrusive badge if requested)
        ov.save(header_png, "PNG")

        # 2. Timed Subtitle PNGs (auto-segmented from body or provided captions; skip for explainer transition)
        captions_in = params.get("captions") if isinstance(params.get("captions"), list) else []
        caption_cues: list[dict[str, Any]] = []
        if not is_explainer_transition:
            if captions_in:
                for item in captions_in[:20]:
                    if isinstance(item, dict) and str(item.get("text") or "").strip():
                        c_start = max(0.0, float(item.get("start_sec") or 0.0))
                        c_end = min(duration_sec, float(item.get("end_sec") or duration_sec))
                        if c_end > c_start + 0.05:
                            caption_cues.append({
                                "text": str(item["text"]).strip()[:36],
                                "start_sec": round(c_start, 2),
                                "end_sec": round(c_end, 2),
                            })
            elif body:
                sents = [s.strip() for s in re.split(r"[。！？!?\n;；]+", body) if s.strip()][:12]
                if sents:
                    total_len = sum(len(s) for s in sents) or 1
                    cur_t = 0.0
                    for s in sents:
                        seg = duration_sec * (len(s) / total_len)
                        caption_cues.append({
                            "text": s[:24] + ("…" if len(s) > 24 else ""),
                            "start_sec": round(cur_t, 2),
                            "end_sec": round(min(duration_sec, cur_t + seg), 2),
                        })
                        cur_t += seg

        # 3. Enhanced Keypoint Callouts (lanshu-presenter Route 2; skip for explainer transition)
        callouts_list: list[dict[str, Any]] = []
        if use_callouts and not is_explainer_transition:
            raw_callouts = params.get("callouts")
            if isinstance(raw_callouts, list) and raw_callouts:
                planned_dur_raw = params.get("duration_sec")
                planned_dur = None
                try:
                    if planned_dur_raw is not None and float(planned_dur_raw) > 0.5:
                        planned_dur = float(planned_dur_raw)
                except (TypeError, ValueError):
                    planned_dur = None
                callouts_list = _normalize_presenter_callouts(
                    raw_callouts,
                    actual_duration_sec=duration_sec,
                    planned_duration_sec=planned_dur,
                    max_items=5,
                )
            elif caption_cues:
                # Auto-derive up to 3 callout cards from captions
                step_n = max(1, len(caption_cues) // 3)
                derived = [
                    {
                        "id": f"kp_{c_idx + 1}",
                        "tag": "核心要点" if c_idx else "开篇重点",
                        "label": cue["text"][:18],
                        "start_sec": cue["start_sec"],
                        "end_sec": max(cue["start_sec"] + 1.8, cue["end_sec"]),
                    }
                    for c_idx, cue in enumerate(caption_cues[::step_n][:3])
                ]
                callouts_list = _normalize_presenter_callouts(
                    derived,
                    actual_duration_sec=duration_sec,
                    planned_duration_sec=duration_sec,
                    max_items=3,
                )

        # Render subtitle & callout PNG overlays
        extra_inputs: list[str] = ["-i", str(header_png)]
        filter_parts: list[str] = [
            f"[0:v]scale={w}:{h}:force_original_aspect_ratio=decrease,"
            f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=#0F172A,fps={fps},format=rgba[base0]",
            "[base0][1:v]overlay=0:0[v_cur0]",
        ]
        cur_label = "v_cur0"
        next_in_idx = 2

        f_sub = _load_cjk_font(28 if w <= 720 else 30, self.plugin_mgr)
        for idx, cue in enumerate(caption_cues[:8]):
            sub_png = work_dir / f"sub_{idx}.png"
            s_img = Image.new("RGBA", (w, 120), (0, 0, 0, 0))
            sd = ImageDraw.Draw(s_img)
            sd.rounded_rectangle([36, 18, w - 36, 102], radius=14, fill=(15, 23, 42, 204))
            txt = cue["text"]
            tw = sd.textlength(txt, font=f_sub) if hasattr(sd, "textlength") else len(txt) * 26
            tx = max(52, int((w - tw) / 2))
            sd.text((tx, 44), txt, font=f_sub, fill=(255, 255, 255, 255))
            s_img.save(sub_png, "PNG")
            extra_inputs.extend(["-i", str(sub_png)])
            next_label = f"v_sub_{idx}"
            sub_y = h - 190 if w <= 720 else h - 132
            filter_parts.append(
                f"[{cur_label}][{next_in_idx}:v]overlay=0:{sub_y}:enable='between(t,{cue['start_sec']:.2f},{cue['end_sec']:.2f})'[{next_label}]"
            )
            cur_label = next_label
            next_in_idx += 1

        f_tag = _load_cjk_font(18, self.plugin_mgr)
        f_kp = _load_cjk_font(26, self.plugin_mgr)
        for idx, kp in enumerate(callouts_list):
            kp_png = work_dir / f"kp_{idx}.png"
            cw = min(440, w - 72)
            ch = 104
            k_img = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
            kd = ImageDraw.Draw(k_img)
            kd.rounded_rectangle([0, 0, cw - 1, ch - 1], radius=16, fill=(15, 23, 42, 228))
            kd.rounded_rectangle([0, 0, 10, ch - 1], radius=4, fill=(*accent_rgb, 255))
            kd.text((24, 14), kp["tag"], font=f_tag, fill=(167, 243, 208, 255))
            kd.text((24, 46), kp["label"], font=f_kp, fill=(255, 255, 255, 255))
            k_img.save(kp_png, "PNG")
            extra_inputs.extend(["-i", str(kp_png)])
            next_label = f"v_kp_{idx}"
            kp_x = w - cw - 32
            kp_y = 142 if w <= 720 else 120
            filter_parts.append(
                f"[{cur_label}][{next_in_idx}:v]overlay={kp_x}:{kp_y}:enable='between(t,{kp['start_sec']:.2f},{kp['end_sec']:.2f})'[{next_label}]"
            )
            cur_label = next_label
            next_in_idx += 1

        filter_parts.append(f"[{cur_label}]format=yuv420p[vfinal]")

        # Audio map & optional -16 LUFS normalization
        audio_input_args: list[str] = []
        audio_map = "0:a?"
        if narration_file is not None:
            audio_input_args = ["-i", str(narration_file)]
            audio_map = f"{next_in_idx}:a:0"

        out_mp4 = output_dir / f"presenter-{mode}.mp4"
        if progress_cb:
            progress_cb("rendering", 72, "本机 FFmpeg 正在合成数字人成片与音轨...")

        ff_cmd = [
            "-y", "-hide_banner", "-loglevel", "error", "-nostdin",
            "-i", str(base_video),
            *extra_inputs,
            *audio_input_args,
            "-filter_complex", ";".join(filter_parts),
            "-map", "[vfinal]",
            "-map", audio_map,
            "-c:v", "libx264",
            "-preset", "ultrafast" if fast_ffmpeg else "veryfast",
            "-crf", "24" if fast_ffmpeg else "20",
            "-pix_fmt", "yuv420p",
        ]
        if use_loudnorm:
            ff_cmd.extend(["-af", "loudnorm=I=-16:TP=-1.5:LRA=11"])
        ff_cmd.extend(["-c:a", "aac", "-b:a", "128k", "-shortest", "-movflags", "+faststart", str(out_mp4)])

        enc_res = self._run_ffmpeg(ff_cmd, ffmpeg_bin=ffmpeg_bin, pack_dir=pack_dir, cancel_ev=cancel_ev, timeout=420)
        if use_loudnorm and (enc_res.returncode != 0 or not out_mp4.is_file() or out_mp4.stat().st_size == 0):
            # Fallback if source clip has no audio stream or bundled ffmpeg omits loudnorm filter
            ff_cmd_no_ln = [a for idx_a, a in enumerate(ff_cmd) if a != "-af" and (idx_a == 0 or ff_cmd[idx_a - 1] != "-af")]
            enc_res = self._run_ffmpeg(ff_cmd_no_ln, ffmpeg_bin=ffmpeg_bin, pack_dir=pack_dir, cancel_ev=cancel_ev, timeout=420)
            if enc_res.returncode == 0 and out_mp4.is_file() and out_mp4.stat().st_size > 0:
                use_loudnorm = False
        if enc_res.returncode != 0 or not out_mp4.is_file() or out_mp4.stat().st_size == 0:
            raise RuntimeError(f"本机数字人后期合成失败: {(enc_res.stderr or '')[-360:]}")

        output_lufs = None
        if use_loudnorm:
            output_lufs = self._measure_lufs(out_mp4, ffmpeg_bin=ffmpeg_bin, pack_dir=pack_dir, cancel_ev=cancel_ev)

        final_probe = self._op_media_probe({"input_file": str(out_mp4)})
        final_dur = float(final_probe.get("duration_sec") or duration_sec)

        registered: list[dict[str, Any]] = []
        v_reg = self.assets.register(
            out_mp4,
            job_id=job_id,
            modality="video",
            title=f"本机数字人成片（{'增强包装' if mode == 'enhanced' else '经典模式'}）",
            width=w,
            height=h,
            duration_sec=round(final_dur, 2),
        )
        v_reg["role"] = "video"
        registered.append(v_reg)

        # 4. Extract frame & build 3:4 Portrait + 4:3 Landscape Covers
        mid_frame = work_dir / "cover_src.png"
        self._run_ffmpeg(
            [
                "-y", "-hide_banner", "-loglevel", "error", "-nostdin",
                "-ss", f"{min(max(0.2, final_dur * 0.35), max(0.2, final_dur - 0.1)):.2f}",
                "-i", str(out_mp4),
                "-frames:v", "1",
                str(mid_frame),
            ],
            ffmpeg_bin=ffmpeg_bin,
            pack_dir=pack_dir,
            cancel_ev=cancel_ev,
            timeout=60,
        )
        if not mid_frame.is_file():
            self._run_ffmpeg(
                [
                    "-y", "-hide_banner", "-loglevel", "error", "-nostdin",
                    "-i", str(out_mp4),
                    "-frames:v", "1",
                    str(mid_frame),
                ],
                ffmpeg_bin=ffmpeg_bin,
                pack_dir=pack_dir,
                cancel_ev=cancel_ev,
                timeout=60,
            )
        if mid_frame.is_file():
            from PIL import ImageOps

            with Image.open(mid_frame) as base_cov:
                base_rgb = base_cov.convert("RGB")
                for role, fname, csize, clabel in (
                    ("portrait", f"cover-portrait-{mode}.png", (900, 1200), "数字人竖版封面 (3:4)"),
                    ("landscape", f"cover-landscape-{mode}.png", (1200, 900), "数字人横版封面 (4:3)"),
                ):
                    cov_out = output_dir / fname
                    fitted = ImageOps.fit(base_rgb, csize, method=Image.Resampling.LANCZOS)
                    fitted.save(cov_out, "PNG")
                    c_reg = self.assets.register(
                        cov_out,
                        job_id=job_id,
                        modality="image",
                        title=clabel,
                        width=csize[0],
                        height=csize[1],
                    )
                    c_reg["role"] = role
                    registered.append(c_reg)

        # 5. 9-Grid Quality Contact Sheet (3x3) + Black-frame QC (enhanced mode)
        contact_sheet_path: Path | None = None
        qc_passed = True
        black_frame_count = 0
        if use_contact_sheet:
            if progress_cb:
                progress_cb("rendering", 88, "本机正在生成 9 格质检拼图与自动画面核验...")
            tile_w, tile_h = (320, 568) if aspect != "16:9" else (426, 240)
            gap = 12
            sheet_w = tile_w * 3 + gap * 4
            sheet_h = tile_h * 3 + gap * 4 + 44
            sheet = Image.new("RGB", (sheet_w, sheet_h), (15, 23, 42))
            sd = ImageDraw.Draw(sheet)
            f_hdr = _load_cjk_font(20, self.plugin_mgr)
            f_ts = _load_cjk_font(16, self.plugin_mgr)
            sd.text(
                (gap, 10),
                f"9 格自动质检总览 · {'增强包装' if mode == 'enhanced' else '经典模式'} · {final_dur:.1f}s",
                font=f_hdr,
                fill=(226, 232, 240),
            )
            for idx in range(9):
                t_pos = round(max(0.05, min(max(0.05, final_dur - 0.08), (idx + 0.5) * final_dur / 9.0)), 2)
                f_path = work_dir / f"qc_{idx}.jpg"
                self._run_ffmpeg(
                    [
                        "-y", "-hide_banner", "-loglevel", "error", "-nostdin",
                        "-ss", f"{t_pos:.2f}",
                        "-i", str(out_mp4),
                        "-frames:v", "1",
                        "-vf", f"scale={tile_w}:{tile_h}:force_original_aspect_ratio=decrease,pad={tile_w}:{tile_h}:(ow-iw)/2:(oh-ih)/2",
                        str(f_path),
                    ],
                    ffmpeg_bin=ffmpeg_bin,
                    pack_dir=pack_dir,
                    cancel_ev=cancel_ev,
                    timeout=30,
                )
                row_i, col_i = divmod(idx, 3)
                ox = gap + col_i * (tile_w + gap)
                oy = 44 + gap + row_i * (tile_h + gap)
                if f_path.is_file():
                    with Image.open(f_path) as tf:
                        t_rgb = tf.convert("RGB")
                        mean_luma = ImageStat.Stat(t_rgb.convert("L")).mean[0]
                        if mean_luma < 8.0:
                            black_frame_count += 1
                        sheet.paste(t_rgb, (ox, oy))
                else:
                    black_frame_count += 1
                ts_label = f"{int(t_pos // 60):02d}:{int(t_pos % 60):02d}"
                sd.rounded_rectangle([ox + 8, oy + 8, ox + 76, oy + 34], radius=6, fill=(15, 23, 42))
                sd.text((ox + 16, oy + 11), ts_label, font=f_ts, fill=(248, 250, 252))

            qc_passed = black_frame_count == 0
            contact_sheet_path = output_dir / f"contact-sheet-9-{mode}.png"
            sheet.save(contact_sheet_path, "PNG")
            cs_reg = self.assets.register(
                contact_sheet_path,
                job_id=job_id,
                modality="image",
                title="9 格自动质检拼图 (3×3)",
                width=sheet_w,
                height=sheet_h,
            )
            cs_reg["role"] = "contact_sheet"
            registered.append(cs_reg)

        render_elapsed = round(time.monotonic() - t_start, 2)
        packaging_metrics = {
            "packaging_mode": mode,
            "rendered_on": "thick_client",
            "render_elapsed_sec": render_elapsed,
            "duration_sec": round(final_dur, 2),
            "keypoint_callout_enabled": use_callouts,
            "keypoint_callout_count": len(callouts_list),
            "callouts": callouts_list,
            "loudnorm_enabled": use_loudnorm,
            "target_lufs": -16.0 if use_loudnorm else None,
            "input_lufs": input_lufs,
            "output_lufs": output_lufs,
            "contact_sheet_enabled": use_contact_sheet,
            "qc_passed": qc_passed,
            "black_frame_count": black_frame_count,
            "checked_frames": 9 if use_contact_sheet else 0,
            "transition_spliced": explainer_file is not None,
        }
        return {
            "engine": "presenter",
            "video_path": str(out_mp4),
            "contact_sheet_path": str(contact_sheet_path) if contact_sheet_path else "",
            "packaging_metrics": packaging_metrics,
            "registered_outputs": registered,
        }
