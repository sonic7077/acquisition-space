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
import re
import secrets
import shutil
import signal
import socket
import struct
import subprocess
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
    "media.assemble_video",
    "media.video_polish",
    "media.extract_audio",
    "media.probe",
    "asr.transcribe",
})

TIMELINE_VIDEO_ENGINES = ("flat", "markmap", "lanshu")

_TIMELINE_ENGINE_PRESETS: dict[str, dict[str, Any]] = {
    "flat": {
        "ready_expr": "window.__ready === true || Boolean(window.__bootError)",
        "boot_error_expr": "window.__bootError || ''",
        "duration_expr": "Number(window.TOTAL || window.__duration || 0)",
        "seek_template": "window.renderAt({t})",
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
        "seek_template": "window.__seek({t})",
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
        "seek_template": "window.__timelines.main.time({t})",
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

    def eval_value(self, expression: str, *, await_promise: bool = True, timeout: float = 30.0) -> Any:
        res = self.call(
            "Runtime.evaluate",
            {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": await_promise,
            },
            timeout=timeout,
        )
        exc = res.get("exceptionDetails")
        if exc:
            desc = (exc.get("exception") or {}).get("description") or exc.get("text") or str(exc)
            raise RuntimeError(f"页面 JS 执行异常: {desc[:300]}")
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
        self._ref_counts: dict[str, int] = {}
        for d in (self.plugins_dir, self.models_dir, self.libs_cache_dir, self.downloads_dir):
            d.mkdir(parents=True, exist_ok=True)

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
            want_major: int | None = None
            if version_spec and str(version_spec).strip().startswith("^"):
                want_major = _parse_semver(str(version_spec).strip()[1:])[0]
            for ver, meta in versions.items():
                if not isinstance(meta, dict):
                    continue
                sv = _parse_semver(ver)
                if want_major is not None and sv[0] != want_major:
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

    def prune_cache(self, *, max_scratch_age_days: int = 7) -> dict[str, Any]:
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
        "skill_runner_protocol": RUNNER_PROTOCOL_VERSION,
        "supported_ops": sorted(ALLOWED_ATOMIC_OPS),
        "timeline_video_engines": list(TIMELINE_VIDEO_ENGINES),
        "platform_key": plat_key,
        "cpu_cores": os.cpu_count() or 2,
        "ram_gb": _detect_total_ram_gb(),
        "disk_free_gb": disk_free_gb,
        "hw_encoders": hw_encoders,
        "system_browsers": _probe_system_browsers(),
        "installed_packs": plugin_mgr.list_installed(),
        "workspace_outputs_dir": str((state_dir / "workspace" / "outputs").resolve()),
    }


def _load_cjk_font(size: int, plugin_mgr: PluginManager):
    from PIL import ImageFont

    # 1. Prefer isolated pack-fonts-cjk first
    resolved = plugin_mgr.resolve_entry("pack-fonts-cjk", "default_cjk")
    if resolved:
        try:
            return ImageFont.truetype(str(resolved[1]), size=size)
        except OSError:
            pass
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


class SkillRunner:
    """Executes strongly-typed cloud-compiled Execution Plans inside the local sandbox."""

    def __init__(self, state_dir: Path, plugin_mgr: PluginManager, assets: LocalAssetRegistry) -> None:
        self.state_dir = Path(state_dir).expanduser().resolve()
        self.plugin_mgr = plugin_mgr
        self.assets = assets
        self._cancel_lock = threading.Lock()
        self._cancel_events: dict[str, threading.Event] = {}

    def cancel_job(self, job_id: str) -> bool:
        with self._cancel_lock:
            ev = self._cancel_events.get(job_id)
            if ev is not None:
                ev.set()
                return True
        return False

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
    ) -> dict[str, Any]:
        started = time.monotonic()
        cancel_ev = threading.Event()
        with self._cancel_lock:
            self._cancel_events[job_id] = cancel_ev

        acquired_refs: list[tuple[str, str]] = []
        installed_delta: list[dict[str, Any]] = []
        # ASCII-only scratch dir avoids Windows Chinese path issues in FFmpeg
        safe_id = re.sub(r"[^A-Za-z0-9_-]", "", job_id)[:32] or secrets.token_hex(6)
        scratch_dir = self.assets.scratch_dir / safe_id
        output_dir = self.assets.outputs_dir / safe_id
        scratch_dir.mkdir(parents=True, exist_ok=True)
        output_dir.mkdir(parents=True, exist_ok=True)

        try:
            # Disk space guard (< 0.5 GB refuse heavy media run)
            try:
                free_gb = shutil.disk_usage(str(self.state_dir)).free / (1024 ** 3)
                if free_gb < 0.5:
                    raise RuntimeError(f"本机可用磁盘空间不足（仅剩 {free_gb:.2f} GB），请先清理缓存")
            except OSError:
                pass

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
                            expected_sha256=str(pspec.get("sha256") or ""),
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

            for s_idx, step in enumerate(steps):
                self._check_cancelled(cancel_ev)
                sid = str(step.get("step_id") or f"step_{s_idx + 1}")
                op = str(step.get("op") or "").strip()
                if op not in ALLOWED_ATOMIC_OPS:
                    raise ValueError(f"拒绝执行未授权原子操作: {op}")
                params = {
                    k: self._resolve_step_ref(v, step_outputs)
                    for k, v in (step.get("params") or {}).items()
                }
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
                elif op == "media.extract_audio":
                    out = self._op_extract_audio(params, scratch_dir, cancel_ev)
                    step_outputs[sid] = out
                elif op == "asr.transcribe":
                    out = self._op_asr_transcribe(job_id, params, output_dir, cancel_ev)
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

            elapsed = round(time.monotonic() - started, 2)
            timeline_metrics: dict[str, Any] = {}
            for sout in step_outputs.values():
                if isinstance(sout, dict) and sout.get("frame_count") and sout.get("engine"):
                    timeline_metrics = {
                        "engine": sout.get("engine"),
                        "frame_count": sout.get("frame_count"),
                        "fps": sout.get("fps"),
                        "chunks": sout.get("chunks"),
                        "gpu_accelerated": sout.get("gpu_accelerated"),
                        "browser_kind": sout.get("browser_kind"),
                        "render_elapsed_sec": sout.get("render_elapsed_sec"),
                        "avg_fps": sout.get("avg_fps"),
                    }
                    break
            progress_cb("completed", 100, f"本机执行完成（耗时 {elapsed}s）")
            return {
                "job_id": job_id,
                "outputs": registered_outputs,
                "installed_packs": installed_delta,
                "metrics": {
                    "elapsed_sec": elapsed,
                    "step_count": len(steps),
                    "platform_key": current_platform_key(),
                    **timeline_metrics,
                },
                "summary": f"本机执行完成，共生成 {len(registered_outputs)} 个本地成品（耗时 {elapsed}s）",
            }
        finally:
            for pid, pver in acquired_refs:
                self.plugin_mgr.release_ref(pid, pver)
            with self._cancel_lock:
                self._cancel_events.pop(job_id, None)
            # Clean scratch directory right away to keep disk tidy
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
            pack_dir = ffmpeg_bin.parents[1]
            try:
                proc = subprocess.run(
                    [str(ffmpeg_bin), "-hide_banner", "-i", str(target)],
                    capture_output=True,
                    text=True,
                    errors="replace",
                    timeout=20,
                    check=False,
                    env=self.plugin_mgr.isolated_env([pack_dir]),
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
        import wave

        audio_path = Path(str(params.get("audio_file") or ""))
        if not audio_path.is_file():
            raise RuntimeError(f"待转写音频文件不存在: {audio_path}")
        duration_sec = 0.0
        try:
            with wave.open(str(audio_path), "rb") as wf:
                if wf.getframerate() > 0:
                    duration_sec = round(wf.getnframes() / wf.getframerate(), 2)
        except Exception:
            pass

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

    def _op_render_timeline_video(
        self,
        job_id: str,
        params: dict[str, Any],
        scratch_dir: Path,
        output_dir: Path,
        cancel_ev: threading.Event,
        *,
        progress_cb: Callable[[str, int, str], None] | None = None,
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
        if ".." in Path(entry_html).parts or not (bundle_dir / entry_html).is_file():
            raise RuntimeError(f"舞台入口页面不存在: {entry_html}")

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
        page_url = f"http://127.0.0.1:{http_port}/{entry_html}"
        prefer_gpu = not current_platform_key().startswith("linux")
        if params.get("force_disable_gpu"):
            prefer_gpu = False

        ff_env = self.plugin_mgr.isolated_env(ffmpeg_pack_dirs) if ffmpeg_pack_dirs else None
        out_mp4 = output_dir / ("demo-preview.mp4" if is_demo else "video.mp4")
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
                cdp.eval_value(seek_template.format(t=f"{0.0:.6f}"), await_promise=False, timeout=15.0)
                shot_res = cdp.call("Page.captureScreenshot", {"format": "png", "fromSurface": True}, timeout=25.0)
                warm_bytes = base64.b64decode(shot_res.get("data") or "")
                if check_blank and (len(warm_bytes) < 512 or self._is_frame_pure_black(warm_bytes)):
                    blank_detected = True

            dur_val = float(cdp.eval_value(duration_expr, await_promise=False, timeout=10.0) or 0.0)
            if dur_val <= 0.05:
                dur_val = float(params.get("duration_sec") or 5.0)
            return dur_val, blank_detected

        try:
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
                            cdp.eval_value(seek_template.format(t=f"{t_sec:.6f}"), await_promise=False, timeout=25.0)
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

            if n_chunks == 1:
                _render_chunk(0, req_from, req_to, out_mp4, audio_path)
            else:
                step_size = math.ceil(frame_count / n_chunks)
                chunk_specs: list[tuple[int, int, int, Path]] = []
                for ci in range(n_chunks):
                    a = req_from + ci * step_size
                    b = min(req_to, a + step_size)
                    if a < b:
                        chunk_specs.append((ci, a, b, scratch_dir / f"chunk_{ci:02d}.mp4"))
                pool = ThreadPoolExecutor(max_workers=len(chunk_specs))
                futs = [
                    pool.submit(_render_chunk, ci, a, b, c_mp4, None)
                    for ci, a, b, c_mp4 in chunk_specs
                ]
                try:
                    for fut in as_completed(futs):
                        fut.result()
                except BaseException:
                    abort_ev.set()
                    raise
                finally:
                    pool.shutdown(wait=True, cancel_futures=True)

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
                "chunks": n_chunks,
                "gpu_accelerated": effective_gpu,
                "browser_kind": "portable_headless_shell" if is_portable_shell else "host_browser",
                "render_elapsed_sec": render_elapsed,
                "avg_fps": round(frame_count / max(0.01, render_elapsed), 2),
                "registered_outputs": registered,
            }
        finally:
            try:
                http_server.shutdown()
                http_server.server_close()
            except Exception:
                pass
