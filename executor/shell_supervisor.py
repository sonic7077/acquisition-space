#!/usr/bin/env python3
"""Unified Shell Supervisor & Multi-Profile / Version-Isolated Gateway for AcquisitionAgent.

Architecture (3 decoupled layers):
1. Shell (this module): Single app instance owning 127.0.0.1:18899 gateway, acq-vcat-agent://
   protocol routing, system tray status, and Worker process lifecycle.
2. Versioned Runtime Workers (`runtimes/<version>-<sha12>/`):
   - Same `(version, sha256)` across environments -> share ONE Worker subprocess.
   - Different `(version, sha256)` (e.g. prod v3.8.0 vs test v3.9.0) -> isolated Worker subprocesses.
   - Legacy scripts without `--worker-mode` -> isolated per-profile subprocess adapter.
3. Isolated Profiles (`profiles/<origin_hash>__<user_id>/`):
   - Independent credentials, node_id/secret, heartbeat/poll loops, logs, and workspace per
     `(server_origin, owner_user_id)` so prod, test, and multiple accounts never overwrite each other.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import hmac
import html
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import platform
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx

try:
    import vcat_agent as _bundled_agent  # type: ignore
except Exception:
    _THIS_DIR = Path(__file__).resolve().parent
    if str(_THIS_DIR) not in sys.path:
        sys.path.insert(0, str(_THIS_DIR))
    import vcat_agent as _bundled_agent  # type: ignore


SHELL_VERSION = "4.0.0"
DEFAULT_GATEWAY_PORT = 18899
DEFAULT_MCP_URL = "http://127.0.0.1:3199/mcp"


def normalize_origin(raw: str | None) -> str:
    text = str(raw or "").strip().rstrip("/")
    if not text:
        return ""
    parsed = urlparse(text)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return ""
    scheme = parsed.scheme.lower()
    host = parsed.hostname.lower()
    port = parsed.port
    if (scheme == "http" and port == 80) or (scheme == "https" and port == 443) or port is None:
        return f"{scheme}://{host}"
    return f"{scheme}://{host}:{port}"


def _sanitize_user_segment(raw: str | None) -> str:
    clean = re.sub(r"[^a-zA-Z0-9._-]+", "_", str(raw or "").strip()).strip("._-")
    return (clean[:48] if clean else "default")


def make_profile_id(server_url: str, owner_user_id: str = "") -> str:
    origin = normalize_origin(server_url)
    if not origin:
        raise ValueError(f"无效的服务端地址: {server_url!r}")
    origin_hash = hashlib.sha256(origin.encode("utf-8")).hexdigest()[:10]
    return f"{origin_hash}__{_sanitize_user_segment(owner_user_id)}"


def _pick_free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _read_env_dict(path: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    if not path.is_file():
        return result
    for raw_line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
            v = v[1:-1]
        if k:
            result[k] = v
    return result


def _write_env_dict(path: Path, values: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [f"{k}={v}" for k, v in values.items() if k]
    tmp = path.parent / f".{path.name}.{secrets.token_hex(4)}.tmp"
    tmp.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def _extract_version_from_code(source: str) -> str:
    m = re.search(r'^AGENT_VERSION\s*=\s*["\']([^"\']+)["\']', source, re.M)
    return m.group(1).strip() if m else ""


def cleanup_legacy_host_env_pollution() -> None:
    """Remove legacy global VCAT_SERVER_URL lines written by older single-instance agents."""
    if os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("ACQ_SKIP_USER_ENV") == "1":
        return
    sys_name = platform.system().lower()
    if sys_name in ("darwin", "linux"):
        pattern = re.compile(
            r"\n?# >>> acquisition-vcat-agent env >>>.*?# <<< acquisition-vcat-agent env <<<\n?",
            re.S,
        )
        for rc_name in (".zshrc", ".bashrc"):
            rc_path = Path.home() / rc_name
            if not rc_path.is_file():
                continue
            try:
                text = rc_path.read_text(encoding="utf-8")
                if "# >>> acquisition-vcat-agent env >>>" not in text:
                    continue
                cleaned = pattern.sub("\n", text).rstrip() + "\n"
                if cleaned != text:
                    rc_path.write_text(cleaned, encoding="utf-8")
            except Exception:
                pass
    if sys_name == "darwin":
        for k in ("VCAT_SERVER_URL", "ACQ_VCAT_AGENT_HOME", "ACQ_VCAT_AGENT_BIN", "ACQ_VCAT_AGENT_PYTHON"):
            try:
                subprocess.run(["launchctl", "unsetenv", k], check=False, capture_output=True)
            except Exception:
                pass


@dataclass
class ProfileRecord:
    profile_id: str
    server_url: str
    server_origin: str
    owner_user_id: str = ""
    node_id: str = ""
    node_name: str = ""
    pinned_version: str = ""
    pinned_sha256: str = ""
    runtime_key: str = ""
    is_legacy_runtime: bool = False
    created_at: str = ""
    updated_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "profile_id": self.profile_id,
            "server_url": self.server_url,
            "server_origin": self.server_origin,
            "owner_user_id": self.owner_user_id,
            "node_id": self.node_id,
            "node_name": self.node_name,
            "pinned_version": self.pinned_version,
            "pinned_sha256": self.pinned_sha256,
            "runtime_key": self.runtime_key,
            "is_legacy_runtime": self.is_legacy_runtime,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ProfileRecord":
        srv = str(data.get("server_url") or "").strip().rstrip("/")
        origin = str(data.get("server_origin") or normalize_origin(srv)).strip()
        return cls(
            profile_id=str(data.get("profile_id") or "").strip(),
            server_url=srv,
            server_origin=origin,
            owner_user_id=str(data.get("owner_user_id") or "").strip(),
            node_id=str(data.get("node_id") or "").strip(),
            node_name=str(data.get("node_name") or "").strip(),
            pinned_version=str(data.get("pinned_version") or "").strip(),
            pinned_sha256=str(data.get("pinned_sha256") or "").strip().lower(),
            runtime_key=str(data.get("runtime_key") or "").strip(),
            is_legacy_runtime=bool(data.get("is_legacy_runtime", False)),
            created_at=str(data.get("created_at") or "").strip(),
            updated_at=str(data.get("updated_at") or "").strip(),
        )


@dataclass
class ManagedWorker:
    worker_id: str
    runtime_key: str
    version: str
    sha256: str
    script_path: Path
    control_port: int
    control_token: str
    is_legacy: bool = False
    proc: subprocess.Popen | None = None
    inproc_host: Any = None
    mounted_profiles: dict[str, int] = field(default_factory=dict)  # profile_id -> internal_port

    def is_alive(self) -> bool:
        if self.inproc_host is not None:
            return not self.inproc_host._stop_event.is_set()
        return self.proc is not None and self.proc.poll() is None

    @property
    def pid(self) -> int:
        if self.inproc_host is not None:
            return os.getpid()
        return int(self.proc.pid) if self.proc is not None else 0


class RuntimeManager:
    """Manages version-isolated Runtime scripts under `root_dir/runtimes/<ver>-<sha12>/`."""

    def __init__(self, root_dir: Path, *, bundled_script_path: Path | None = None) -> None:
        self.root_dir = Path(root_dir).expanduser()
        self.runtimes_dir = self.root_dir / "runtimes"
        self.runtimes_dir.mkdir(parents=True, exist_ok=True)
        self.bundled_script_path = (
            Path(bundled_script_path).resolve()
            if bundled_script_path is not None
            else Path(_bundled_agent.__file__).resolve()
        )
        self.bundled_version = str(getattr(_bundled_agent, "AGENT_VERSION", "3.9.0"))
        self.bundled_sha256 = self._compute_file_sha(self.bundled_script_path)
        self.bundled_runtime_key = self.make_runtime_key(self.bundled_version, self.bundled_sha256)

    @staticmethod
    def _compute_file_sha(path: Path) -> str:
        try:
            return hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError:
            return hashlib.sha256(b"bundled").hexdigest()

    @staticmethod
    def make_runtime_key(version: str, sha256: str) -> str:
        ver = re.sub(r"[^a-zA-Z0-9._-]+", "_", (version or "unknown").strip()) or "unknown"
        short_sha = re.sub(r"[^a-f0-9]+", "", (sha256 or "").strip().lower())[:12] or "bundled"
        return f"{ver}-{short_sha}"

    @staticmethod
    def supports_worker_mode(script_path: Path) -> bool:
        try:
            text = script_path.read_text(encoding="utf-8", errors="ignore")
            return "--worker-mode" in text and "MultiProfileWorkerHost" in text
        except OSError:
            return False

    def resolve_cached_script(self, version: str, sha256: str) -> tuple[str, Path, bool] | None:
        clean_sha = (sha256 or "").strip().lower()
        clean_ver = (version or "").strip()
        if clean_sha and clean_sha == self.bundled_sha256 and self.bundled_script_path.is_file():
            return self.bundled_runtime_key, self.bundled_script_path, True
        if not clean_sha and (not clean_ver or clean_ver == self.bundled_version) and self.bundled_script_path.is_file():
            return self.bundled_runtime_key, self.bundled_script_path, True

        if clean_ver and clean_sha:
            key = self.make_runtime_key(clean_ver, clean_sha)
            script = self.runtimes_dir / key / "vcat_agent.py"
            if script.is_file():
                actual = self._compute_file_sha(script)
                if actual == clean_sha:
                    self._touch_meta(script.parent, version=clean_ver, sha256=clean_sha, runtime_key=key)
                    return key, script, False

        # Fallback: scan by exact sha256 match
        if clean_sha and self.runtimes_dir.is_dir():
            for child in self.runtimes_dir.iterdir():
                script = child / "vcat_agent.py"
                if script.is_file() and self._compute_file_sha(script) == clean_sha:
                    ver = clean_ver or _extract_version_from_code(script.read_text(encoding="utf-8", errors="ignore")) or "unknown"
                    self._touch_meta(child, version=ver, sha256=clean_sha, runtime_key=child.name)
                    return child.name, script, False
        return None

    def _touch_meta(self, rt_dir: Path, *, version: str, sha256: str, runtime_key: str, source_server: str = "") -> None:
        meta_path = rt_dir / "meta.json"
        meta: dict[str, Any] = {}
        if meta_path.is_file():
            try:
                loaded = json.loads(meta_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    meta = loaded
            except Exception:
                meta = {}
        now_iso = datetime.now(timezone.utc).isoformat()
        meta.setdefault("downloaded_at", now_iso)
        meta["version"] = version
        meta["sha256"] = sha256
        meta["runtime_key"] = runtime_key
        if source_server:
            meta["source_server"] = source_server
        meta["last_used_at"] = now_iso
        try:
            meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass

    def store_runtime_code(
        self,
        *,
        version: str,
        sha256: str,
        code_bytes: bytes,
        source_server: str = "",
    ) -> tuple[str, Path]:
        if len(code_bytes) < 512:
            raise ValueError("Runtime 脚本内容过短")
        actual_sha = hashlib.sha256(code_bytes).hexdigest()
        expected_sha = (sha256 or "").strip().lower()
        if expected_sha and actual_sha != expected_sha:
            raise ValueError(f"Runtime SHA-256 校验失败: expected={expected_sha[:12]} actual={actual_sha[:12]}")
        source_text = code_bytes.decode("utf-8")
        if hasattr(_bundled_agent, "_validate_upgrade_script_compatibility"):
            _bundled_agent._validate_upgrade_script_compatibility(code_bytes)
        else:
            compile(source_text, "vcat_agent.py", "exec")
        resolved_ver = (version or "").strip() or _extract_version_from_code(source_text) or self.bundled_version
        key = self.make_runtime_key(resolved_ver, actual_sha)
        rt_dir = self.runtimes_dir / key
        rt_dir.mkdir(parents=True, exist_ok=True)
        script = rt_dir / "vcat_agent.py"
        if not script.is_file() or self._compute_file_sha(script) != actual_sha:
            tmp = rt_dir / f".vcat_agent_{secrets.token_hex(4)}.tmp"
            try:
                tmp.write_bytes(code_bytes)
                try:
                    os.chmod(tmp, 0o755)
                except OSError:
                    pass
                os.replace(tmp, script)
            except Exception:
                try:
                    if tmp.exists():
                        tmp.unlink()
                except OSError:
                    pass
                raise
        self._touch_meta(rt_dir, version=resolved_ver, sha256=actual_sha, runtime_key=key, source_server=source_server)
        return key, script

    def remove_runtime(self, runtime_key: str) -> bool:
        """Delete a broken or conflicting cached runtime directory (never touches bundled script)."""
        clean_key = (runtime_key or "").strip()
        if not clean_key or clean_key == self.bundled_runtime_key:
            return False
        rt_dir = (self.runtimes_dir / clean_key).resolve()
        try:
            if not str(rt_dir).startswith(str(self.runtimes_dir.resolve())):
                return False
            if rt_dir.is_dir():
                shutil.rmtree(rt_dir, ignore_errors=True)
                return not rt_dir.exists()
        except OSError:
            pass
        return False

    def ensure_runtime(
        self,
        *,
        version: str = "",
        sha256: str = "",
        server_url: str = "",
        node_secret: str = "",
        http_client: httpx.Client | None = None,
    ) -> tuple[str, str, str, Path]:
        """Ensure the exact `(version, sha256)` runtime script exists locally.

        Returns `(runtime_key, resolved_version, resolved_sha256, script_path)`.
        """
        cached = self.resolve_cached_script(version, sha256)
        if cached is not None:
            key, script, is_bundled = cached
            actual_sha = self.bundled_sha256 if is_bundled else self._compute_file_sha(script)
            resolved_ver = version or (self.bundled_version if is_bundled else _extract_version_from_code(script.read_text(encoding="utf-8", errors="ignore")))
            return key, resolved_ver or self.bundled_version, actual_sha, script

        if server_url and node_secret:
            headers = {"Authorization": f"Bearer {node_secret}"}
            if http_client is not None:
                resp = http_client.get("/internal/agents/package", headers=headers)
            else:
                with httpx.Client(base_url=server_url, timeout=30.0, follow_redirects=False, trust_env=False) as c:
                    resp = c.get("/internal/agents/package", headers=headers)
            if resp.status_code == 200 and len(resp.content) >= 512:
                header_sha = (resp.headers.get("X-Package-Sha256") or "").strip().lower()
                header_ver = (resp.headers.get("X-Agent-Version") or "").strip()
                target_sha = (sha256 or header_sha).strip().lower()
                target_ver = (version or header_ver).strip()
                key, script = self.store_runtime_code(
                    version=target_ver,
                    sha256=target_sha,
                    code_bytes=resp.content,
                    source_server=server_url,
                )
                actual_sha = self._compute_file_sha(script)
                resolved_ver = target_ver or _extract_version_from_code(resp.content.decode("utf-8")) or self.bundled_version
                return key, resolved_ver, actual_sha, script

        # Fallback to bundled runtime if server does not expose /internal/agents/package
        return self.bundled_runtime_key, self.bundled_version, self.bundled_sha256, self.bundled_script_path

    def list_cached_runtimes(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        if not self.runtimes_dir.is_dir():
            return items
        for child in sorted(self.runtimes_dir.iterdir()):
            script = child / "vcat_agent.py"
            if not script.is_file():
                continue
            meta: dict[str, Any] = {}
            meta_file = child / "meta.json"
            if meta_file.is_file():
                try:
                    meta = json.loads(meta_file.read_text(encoding="utf-8"))
                except Exception:
                    meta = {}
            items.append(
                {
                    "runtime_key": child.name,
                    "version": str(meta.get("version") or ""),
                    "sha256": str(meta.get("sha256") or ""),
                    "last_used_at": str(meta.get("last_used_at") or ""),
                    "size_bytes": script.stat().st_size,
                    "path": str(child),
                }
            )
        return items

    def prune_unused(self, active_runtime_keys: set[str], *, keep_recent: int = 5) -> list[str]:
        cached = self.list_cached_runtimes()
        unused = [item for item in cached if item["runtime_key"] not in active_runtime_keys]
        unused.sort(key=lambda x: x.get("last_used_at") or "", reverse=True)
        removed: list[str] = []
        for item in unused[max(0, int(keep_recent)) :]:
            try:
                shutil.rmtree(item["path"], ignore_errors=True)
                removed.append(item["runtime_key"])
            except Exception:
                pass
        return removed


class ShellSupervisor:
    """Single-app multi-profile & version-isolated local execution supervisor."""

    def __init__(
        self,
        *,
        root_dir: Path | None = None,
        gateway_port: int | None = None,
        bundled_script_path: Path | None = None,
        use_subprocess_workers: bool = True,
        poll_wait: float | None = None,
        vcat_home: Path | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        self.root_dir = (
            Path(root_dir).expanduser()
            if root_dir is not None
            else Path(os.environ.get("VCAT_STATE_DIR") or (Path.home() / ".acquisition-vcat-agent")).expanduser()
        )
        self.root_dir.mkdir(parents=True, exist_ok=True)
        self.shared_dir = self.root_dir / "shared"
        self.shared_dir.mkdir(parents=True, exist_ok=True)
        self.profiles_dir = self.root_dir / "profiles"
        self.profiles_dir.mkdir(parents=True, exist_ok=True)
        self.logs_dir = self.root_dir / "logs"
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        self.shared_mcp_env_path = self.shared_dir / "mcp.env"
        self.write_lock_path = self.shared_dir / "vcat_write.lock"
        self.shell_state_path = self.root_dir / "shell_state.json"

        self.logger = logger or self._init_logger()
        self.runtime_mgr = RuntimeManager(self.root_dir, bundled_script_path=bundled_script_path)
        self.use_subprocess_workers = bool(use_subprocess_workers)
        self.poll_wait = float(poll_wait) if poll_wait is not None else float(os.environ.get("VCAT_POLL_WAIT", "25"))
        self._vcat_home = vcat_home
        self.machine_id = _bundled_agent.resolve_machine_id(self.root_dir)
        self.shell_token_path = self.root_dir / ".shell_token"
        self.shell_internal_token = secrets.token_urlsafe(24)
        try:
            self.shell_token_path.write_text(self.shell_internal_token, encoding="utf-8")
            os.chmod(self.shell_token_path, 0o600)
        except OSError:
            pass

        self._lock = threading.RLock()
        self._profiles: dict[str, ProfileRecord] = {}
        self._workers: dict[str, ManagedWorker] = {}
        self._profile_worker_map: dict[str, str] = {}  # profile_id -> worker_id
        self._previous_healthy_runtime: dict[str, tuple[str, str, str]] = {}  # profile_id -> (ver, sha, runtime_key)
        self._runtime_crash_times: dict[str, list[float]] = {}
        self._blocked_runtimes: set[str] = set()
        self._stop_event = threading.Event()
        self._gateway_srv: ThreadingHTTPServer | None = None
        self._watchdog_thread: threading.Thread | None = None
        self._lock_fh: Any = None

        # Determine gateway port from explicit arg, shell_state.json, or default 18899
        saved_state = self._load_shell_state()
        if gateway_port is not None:
            self.gateway_port = int(gateway_port)
        elif saved_state.get("gateway_port"):
            self.gateway_port = int(saved_state["gateway_port"])
        else:
            self.gateway_port = int(os.environ.get("VCAT_LOCAL_PORT", str(DEFAULT_GATEWAY_PORT)))

        self.mcp_url = DEFAULT_MCP_URL
        self.mcp_token = ""
        self._load_shared_mcp()
        self.migrate_legacy_if_needed()
        self._load_profiles_from_disk()
        cleanup_legacy_host_env_pollution()

    def _init_logger(self) -> logging.Logger:
        logger = logging.getLogger(f"acq_shell_supervisor.{id(self)}")
        logger.setLevel(logging.INFO)
        if not logger.handlers:
            fh = RotatingFileHandler(
                self.logs_dir / "shell.log",
                maxBytes=5 * 1024 * 1024,
                backupCount=3,
                encoding="utf-8",
            )
            fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
            logger.addHandler(fh)
        return logger

    def _load_shell_state(self) -> dict[str, Any]:
        if not self.shell_state_path.is_file():
            return {}
        try:
            data = json.loads(self.shell_state_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save_shell_state(self) -> None:
        payload = {
            "shell_version": SHELL_VERSION,
            "gateway_port": self.gateway_port,
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "profile_ids": sorted(self._profiles.keys()),
        }
        tmp = self.root_dir / f".shell_state.{secrets.token_hex(4)}.tmp"
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.shell_state_path)

    def _load_shared_mcp(self) -> None:
        env = _read_env_dict(self.shared_mcp_env_path)
        if not env:
            # Fallback read from legacy vcat_agent.env on first boot
            legacy_env = _read_env_dict(self.root_dir / "vcat_agent.env")
            if legacy_env.get("VCAT_MCP_TOKEN") or legacy_env.get("VCAT_MCP_URL"):
                env = {
                    "VCAT_MCP_URL": legacy_env.get("VCAT_MCP_URL") or DEFAULT_MCP_URL,
                    "VCAT_MCP_TOKEN": legacy_env.get("VCAT_MCP_TOKEN") or "",
                }
                _write_env_dict(self.shared_mcp_env_path, env)
        self.mcp_url = (env.get("VCAT_MCP_URL") or os.environ.get("VCAT_MCP_URL") or DEFAULT_MCP_URL).strip()
        self.mcp_token = (env.get("VCAT_MCP_TOKEN") or os.environ.get("VCAT_MCP_TOKEN") or "").strip()

    def _save_shared_mcp(self) -> None:
        _write_env_dict(
            self.shared_mcp_env_path,
            {
                "VCAT_MCP_URL": self.mcp_url or DEFAULT_MCP_URL,
                "VCAT_MCP_TOKEN": self.mcp_token or "",
            },
        )

    def migrate_legacy_if_needed(self) -> bool:
        """Idempotently migrate a single-slot legacy `~/.acquisition-vcat-agent` into `profiles/`."""
        legacy_creds_path = self.root_dir / "node_credentials.json"
        if not legacy_creds_path.is_file():
            return False
        existing_profiles = [p for p in self.profiles_dir.iterdir() if p.is_dir() and (p / "profile.json").is_file()]
        if existing_profiles:
            return False
        try:
            creds = json.loads(legacy_creds_path.read_text(encoding="utf-8"))
        except Exception:
            return False
        legacy_env = _read_env_dict(self.root_dir / "vcat_agent.env")
        server_url = (legacy_env.get("VCAT_SERVER_URL") or "").strip().rstrip("/")
        origin = normalize_origin(server_url)
        if not origin or not creds.get("node_secret"):
            return False

        # Preserve shared MCP config
        if legacy_env.get("VCAT_MCP_TOKEN") and not self.mcp_token:
            self.mcp_token = legacy_env["VCAT_MCP_TOKEN"].strip()
            self.mcp_url = (legacy_env.get("VCAT_MCP_URL") or DEFAULT_MCP_URL).strip()
            self._save_shared_mcp()

        owner_uid = str(creds.get("owner_user_id") or "").strip()
        profile_id = make_profile_id(server_url, owner_uid)
        pdir = self.profiles_dir / profile_id
        pdir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(legacy_creds_path, pdir / "node_credentials.json")
        try:
            os.chmod(pdir / "node_credentials.json", 0o600)
        except OSError:
            pass

        now_iso = datetime.now(timezone.utc).isoformat()
        rec = ProfileRecord(
            profile_id=profile_id,
            server_url=server_url,
            server_origin=origin,
            owner_user_id=owner_uid,
            node_id=str(creds.get("node_id") or "").strip(),
            node_name=str(creds.get("node_name") or legacy_env.get("VCAT_NODE_NAME") or "").strip(),
            pinned_version=self.runtime_mgr.bundled_version,
            pinned_sha256=self.runtime_mgr.bundled_sha256,
            runtime_key=self.runtime_mgr.bundled_runtime_key,
            is_legacy_runtime=False,
            created_at=now_iso,
            updated_at=now_iso,
        )
        self._write_profile_record(rec)
        # Keep a backup of the legacy credentials file so migration never runs twice
        bak = self.root_dir / "node_credentials.json.migrated.bak"
        try:
            shutil.move(str(legacy_creds_path), str(bak))
        except OSError:
            pass
        self.logger.info("已自动迁移存量单实例配置到 Profile[%s] (server=%s)", profile_id, server_url)
        return True

    def profile_dir(self, profile_id: str) -> Path:
        return self.profiles_dir / profile_id

    def _write_profile_record(self, rec: ProfileRecord) -> None:
        pdir = self.profile_dir(rec.profile_id)
        pdir.mkdir(parents=True, exist_ok=True)
        pfile = pdir / "profile.json"
        tmp = pdir / f".profile.{secrets.token_hex(4)}.tmp"
        tmp.write_text(json.dumps(rec.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, pfile)

    def _load_profiles_from_disk(self) -> None:
        with self._lock:
            self._profiles.clear()
            if not self.profiles_dir.is_dir():
                return
            for child in sorted(self.profiles_dir.iterdir()):
                pfile = child / "profile.json"
                if not pfile.is_file():
                    continue
                try:
                    data = json.loads(pfile.read_text(encoding="utf-8"))
                    rec = ProfileRecord.from_dict(data)
                    if not rec.profile_id:
                        rec.profile_id = child.name
                    if rec.server_origin:
                        self._profiles[rec.profile_id] = rec
                except Exception as exc:
                    self.logger.warning("读取 Profile[%s] 失败: %s", child.name, exc)

    def list_profiles(self) -> list[dict[str, Any]]:
        with self._lock:
            recs = list(self._profiles.values())
            workers = dict(self._workers)
            pmap = dict(self._profile_worker_map)
        out: list[dict[str, Any]] = []
        for rec in recs:
            wid = pmap.get(rec.profile_id, "")
            w = workers.get(wid)
            out.append(
                {
                    **rec.to_dict(),
                    "worker_id": wid or None,
                    "worker_alive": bool(w and w.is_alive()),
                    "worker_pid": w.pid if w else None,
                    "worker_version": w.version if w else rec.pinned_version,
                }
            )
        return out

    def list_workers(self) -> list[dict[str, Any]]:
        with self._lock:
            workers = list(self._workers.values())
        return [
            {
                "worker_id": w.worker_id,
                "runtime_key": w.runtime_key,
                "version": w.version,
                "sha256": w.sha256,
                "pid": w.pid,
                "alive": w.is_alive(),
                "is_legacy": w.is_legacy,
                "control_port": w.control_port,
                "mounted_profiles": sorted(w.mounted_profiles.keys()),
            }
            for w in workers
        ]

    def _build_worker_command(
        self,
        *,
        script_path: Path,
        runtime_key: str,
        control_port: int,
        control_token: str,
    ) -> list[str]:
        base_args = [
            "--worker-mode",
            "--runtime-key",
            runtime_key,
            "--control-port",
            str(control_port),
            "--control-token",
            control_token,
            "--shell-callback-url",
            f"http://127.0.0.1:{self.gateway_port}",
            "--shell-callback-token",
            self.shell_internal_token,
            "--shared-root",
            str(self.root_dir),
        ]
        if getattr(sys, "frozen", False):
            return [sys.executable, "--exec-worker-script", str(script_path), *base_args]
        return [sys.executable, str(script_path), *base_args]

    def _build_legacy_command(
        self,
        *,
        script_path: Path,
        profile_dir: Path,
        server_url: str,
        internal_port: int,
        node_name: str,
    ) -> list[str]:
        env_path = profile_dir / "vcat_agent.env"
        _write_env_dict(
            env_path,
            {
                "VCAT_SERVER_URL": server_url,
                "VCAT_MCP_URL": self.mcp_url or DEFAULT_MCP_URL,
                "VCAT_MCP_TOKEN": self.mcp_token or "",
                "VCAT_LOCAL_PORT": str(internal_port),
                "VCAT_STATE_DIR": str(profile_dir),
                "VCAT_NODE_NAME": node_name or "",
                "VCAT_MACHINE_ID": self.machine_id,
                "ACQ_SKIP_USER_ENV": "1",
            },
        )
        base_args = [
            "--env-file",
            str(env_path),
            "--state-dir",
            str(profile_dir),
            "--local-port",
            str(internal_port),
            "--poll-wait",
            str(self.poll_wait),
        ]
        if getattr(sys, "frozen", False):
            return [sys.executable, "--exec-worker-script", str(script_path), *base_args]
        return [sys.executable, str(script_path), *base_args]

    def _wait_worker_ready(self, worker: ManagedWorker, timeout_sec: float = 10.0) -> bool:
        deadline = time.monotonic() + timeout_sec
        url = (
            f"http://127.0.0.1:{worker.control_port}/health"
            if worker.is_legacy
            else f"http://127.0.0.1:{worker.control_port}/_worker/status"
        )
        headers = {} if worker.is_legacy else {"X-Worker-Token": worker.control_token}
        while time.monotonic() < deadline:
            if not worker.is_alive():
                return False
            try:
                with httpx.Client(timeout=1.5, trust_env=False) as c:
                    r = c.get(url, headers=headers)
                    if r.status_code == 200:
                        return True
            except Exception:
                pass
            time.sleep(0.15)
        return False

    def _start_worker(
        self,
        *,
        worker_id: str,
        runtime_key: str,
        version: str,
        sha256: str,
        script_path: Path,
        is_legacy: bool = False,
        legacy_profile: ProfileRecord | None = None,
    ) -> ManagedWorker:
        control_port = _pick_free_loopback_port()
        control_token = secrets.token_urlsafe(24)

        if not self.use_subprocess_workers and not is_legacy and script_path.resolve() == self.runtime_mgr.bundled_script_path.resolve():
            host = _bundled_agent.MultiProfileWorkerHost(
                runtime_key=runtime_key,
                control_port=control_port,
                control_token=control_token,
                shell_callback_url=f"http://127.0.0.1:{self.gateway_port}",
                shell_callback_token=self.shell_internal_token,
                shared_root=self.root_dir,
            )
            t = threading.Thread(target=host.serve_forever, daemon=True, name=f"inproc-worker-{runtime_key[:16]}")
            t.start()
            worker = ManagedWorker(
                worker_id=worker_id,
                runtime_key=runtime_key,
                version=version,
                sha256=sha256,
                script_path=script_path,
                control_port=control_port,
                control_token=control_token,
                is_legacy=False,
                inproc_host=host,
            )
        else:
            env = os.environ.copy()
            env["ACQ_SKIP_USER_ENV"] = "1"
            env["ACQ_VCAT_HOT_UPGRADE_ENABLED"] = "1"
            env["VCAT_WRITE_LOCK_PATH"] = str(self.write_lock_path)
            if is_legacy and legacy_profile is not None:
                cmd = self._build_legacy_command(
                    script_path=script_path,
                    profile_dir=self.profile_dir(legacy_profile.profile_id),
                    server_url=legacy_profile.server_url,
                    internal_port=control_port,
                    node_name=legacy_profile.node_name,
                )
            else:
                cmd = self._build_worker_command(
                    script_path=script_path,
                    runtime_key=runtime_key,
                    control_port=control_port,
                    control_token=control_token,
                )
            safe_wid = re.sub(r"[^a-zA-Z0-9._-]+", "_", worker_id)
            stderr_log_path = self.logs_dir / f"worker-{safe_wid}.stderr.log"
            stderr_log = open(stderr_log_path, "a", encoding="utf-8")
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=stderr_log,
                env=env,
                creationflags=creationflags,
            )
            stderr_log.close()
            worker = ManagedWorker(
                worker_id=worker_id,
                runtime_key=runtime_key,
                version=version,
                sha256=sha256,
                script_path=script_path,
                control_port=control_port,
                control_token=control_token,
                is_legacy=is_legacy,
                proc=proc,
            )

        if not self._wait_worker_ready(worker, timeout_sec=10.0):
            exited_rc = worker.proc.poll() if worker.proc is not None else None
            self._stop_worker_instance(worker)
            if exited_rc is not None:
                raise RuntimeError(f"Worker[{worker_id}] (v{version}) 启动崩溃退出 (exit={exited_rc})")
            raise RuntimeError(f"Worker[{worker_id}] (v{version}) 启动探活超时")

        self.logger.info(
            "Worker 已就绪 | worker_id=%s | version=%s | pid=%d | port=%d | legacy=%s",
            worker.worker_id,
            worker.version,
            worker.pid,
            worker.control_port,
            worker.is_legacy,
        )
        return worker

    def _stop_worker_instance(self, worker: ManagedWorker) -> None:
        if worker.inproc_host is not None:
            try:
                worker.inproc_host.shutdown()
            except Exception:
                pass
            return
        if not worker.is_legacy:
            try:
                with httpx.Client(timeout=2.0, trust_env=False) as c:
                    c.post(
                        f"http://127.0.0.1:{worker.control_port}/_worker/shutdown",
                        headers={"X-Worker-Token": worker.control_token},
                        json={},
                    )
            except Exception:
                pass
        if worker.proc is not None and worker.proc.poll() is None:
            try:
                worker.proc.terminate()
                worker.proc.wait(timeout=3.0)
            except Exception:
                try:
                    worker.proc.kill()
                except Exception:
                    pass

    def _ensure_worker_for_profile(
        self,
        rec: ProfileRecord,
        script_path: Path,
    ) -> ManagedWorker:
        supports_multi = self.runtime_mgr.supports_worker_mode(script_path)
        is_legacy = not supports_multi
        worker_id = f"legacy:{rec.profile_id}" if is_legacy else rec.runtime_key

        with self._lock:
            existing = self._workers.get(worker_id)
            if existing is not None and existing.is_alive():
                return existing
            if existing is not None:
                self._workers.pop(worker_id, None)

        worker = self._start_worker(
            worker_id=worker_id,
            runtime_key=rec.runtime_key,
            version=rec.pinned_version or self.runtime_mgr.bundled_version,
            sha256=rec.pinned_sha256 or self.runtime_mgr.bundled_sha256,
            script_path=script_path,
            is_legacy=is_legacy,
            legacy_profile=rec if is_legacy else None,
        )
        with self._lock:
            self._workers[worker_id] = worker
        return worker

    def mount_profile(self, rec: ProfileRecord) -> dict[str, Any]:
        """Ensure Profile's pinned Runtime Worker is running and mount the Profile into it."""
        cached = self.runtime_mgr.resolve_cached_script(rec.pinned_version, rec.pinned_sha256)
        if cached is not None:
            rt_key, script_path, _ = cached
            rec.runtime_key = rt_key
        else:
            creds_file = self.profile_dir(rec.profile_id) / "node_credentials.json"
            node_secret = ""
            if creds_file.is_file():
                try:
                    node_secret = str(json.loads(creds_file.read_text(encoding="utf-8")).get("node_secret") or "")
                except Exception:
                    pass
            rt_key, ver, sha, script_path = self.runtime_mgr.ensure_runtime(
                version=rec.pinned_version,
                sha256=rec.pinned_sha256,
                server_url=rec.server_url,
                node_secret=node_secret,
            )
            rec.runtime_key = rt_key
            rec.pinned_version = ver
            rec.pinned_sha256 = sha

        def _mount_on_script(target_rec: ProfileRecord, target_script: Path) -> tuple[ManagedWorker, int, dict[str, Any]]:
            w = self._ensure_worker_for_profile(target_rec, target_script)
            target_rec.is_legacy_runtime = w.is_legacy
            if w.is_legacy:
                port = w.control_port
                h: dict[str, Any] = {}
                try:
                    with httpx.Client(timeout=3.0, trust_env=False) as c:
                        r = c.get(f"http://127.0.0.1:{port}/health")
                        if r.status_code == 200:
                            h = r.json()
                except Exception:
                    pass
                return w, port, h
            with httpx.Client(timeout=10.0, trust_env=False) as c:
                r = c.post(
                    f"http://127.0.0.1:{w.control_port}/_worker/profiles/mount",
                    headers={"X-Worker-Token": w.control_token},
                    json={
                        "profile_id": target_rec.profile_id,
                        "profile_dir": str(self.profile_dir(target_rec.profile_id)),
                        "server_url": target_rec.server_url,
                        "mcp_url": self.mcp_url or DEFAULT_MCP_URL,
                        "mcp_token": self.mcp_token or "",
                        "node_name": target_rec.node_name,
                        "owner_user_id": target_rec.owner_user_id,
                        "machine_id": self.machine_id,
                        "gateway_port": self.gateway_port,
                        "poll_wait": self.poll_wait,
                        "write_lock_path": str(self.write_lock_path),
                    },
                )
                r.raise_for_status()
                body = r.json()
                return w, int(body["internal_port"]), body.get("health") or {}

        is_bundled_script = script_path.resolve() == self.runtime_mgr.bundled_script_path.resolve()
        try:
            worker, internal_port, health = _mount_on_script(rec, script_path)
        except Exception as exc:
            if is_bundled_script:
                raise
            failed_key = rec.runtime_key
            with self._lock:
                still_in_use = any(
                    w.is_alive() and w.runtime_key == failed_key and bool(w.mounted_profiles)
                    for w in self._workers.values()
                )
            removed = False if still_in_use else self.runtime_mgr.remove_runtime(failed_key)
            self.logger.warning(
                "Profile[%s] 缓存 Runtime[%s] 启动/挂载失败 (%s)，已%s并回退内置版本 v%s",
                rec.profile_id,
                failed_key,
                exc,
                "自动清理冲突缓存" if removed else "跳过清理（其他 Profile 使用中）",
                self.runtime_mgr.bundled_version,
            )
            rec.runtime_key = self.runtime_mgr.bundled_runtime_key
            rec.pinned_version = self.runtime_mgr.bundled_version
            rec.pinned_sha256 = self.runtime_mgr.bundled_sha256
            worker, internal_port, health = _mount_on_script(rec, self.runtime_mgr.bundled_script_path)

        with self._lock:
            worker.mounted_profiles[rec.profile_id] = internal_port
            self._profile_worker_map[rec.profile_id] = worker.worker_id
            self._profiles[rec.profile_id] = rec
            self._write_profile_record(rec)
            self._save_shell_state()

        return {
            "ok": True,
            "profile_id": rec.profile_id,
            "worker_id": worker.worker_id,
            "runtime_key": rec.runtime_key,
            "version": worker.version,
            "internal_port": internal_port,
            "health": health,
        }

    def migrate_profile(
        self,
        profile_id: str,
        *,
        version: str,
        sha256: str,
        runtime_path: str = "",
    ) -> dict[str, Any]:
        """Atomically migrate ONE profile to a target `(version, sha256)` Worker without affecting others."""
        with self._lock:
            rec = self._profiles.get(profile_id)
            old_wid = self._profile_worker_map.get(profile_id)
            old_worker = self._workers.get(old_wid) if old_wid else None
        if rec is None:
            raise ValueError(f"Profile 不存在: {profile_id}")

        target_sha = (sha256 or "").strip().lower()
        target_ver = (version or "").strip()
        if runtime_path and Path(runtime_path).is_file():
            script_path = Path(runtime_path).resolve()
            actual_sha = self.runtime_mgr._compute_file_sha(script_path)
            if target_sha and actual_sha != target_sha:
                raise ValueError("迁移目标 Runtime SHA-256 不匹配")
            target_sha = actual_sha
            target_key = self.runtime_mgr.make_runtime_key(target_ver, target_sha)
        else:
            creds_file = self.profile_dir(profile_id) / "node_credentials.json"
            secret = ""
            if creds_file.is_file():
                try:
                    secret = str(json.loads(creds_file.read_text(encoding="utf-8")).get("node_secret") or "")
                except Exception:
                    pass
            target_key, target_ver, target_sha, script_path = self.runtime_mgr.ensure_runtime(
                version=target_ver,
                sha256=target_sha,
                server_url=rec.server_url,
                node_secret=secret,
            )

        if old_worker is not None and not old_worker.is_legacy and old_worker.runtime_key == target_key and old_worker.is_alive():
            return {"ok": True, "profile_id": profile_id, "unchanged": True, "runtime_key": target_key}

        # 1. Start/verify target worker BEFORE touching old worker (zero-downtime rollback on failure)
        updated_rec = ProfileRecord.from_dict(rec.to_dict())
        updated_rec.pinned_version = target_ver
        updated_rec.pinned_sha256 = target_sha
        updated_rec.runtime_key = target_key
        updated_rec.updated_at = datetime.now(timezone.utc).isoformat()

        # Mount on target worker first; on failure, auto-clean broken cached runtime while keeping old worker alive
        target_worker: ManagedWorker | None = None
        is_target_bundled = script_path.resolve() == self.runtime_mgr.bundled_script_path.resolve()
        try:
            target_worker = self._ensure_worker_for_profile(updated_rec, script_path)
            updated_rec.is_legacy_runtime = target_worker.is_legacy
            if target_worker.is_legacy:
                new_internal_port = target_worker.control_port
            else:
                with httpx.Client(timeout=10.0, trust_env=False) as c:
                    r = c.post(
                        f"http://127.0.0.1:{target_worker.control_port}/_worker/profiles/mount",
                        headers={"X-Worker-Token": target_worker.control_token},
                        json={
                            "profile_id": updated_rec.profile_id,
                            "profile_dir": str(self.profile_dir(updated_rec.profile_id)),
                            "server_url": updated_rec.server_url,
                            "mcp_url": self.mcp_url or DEFAULT_MCP_URL,
                            "mcp_token": self.mcp_token or "",
                            "node_name": updated_rec.node_name,
                            "owner_user_id": updated_rec.owner_user_id,
                            "machine_id": self.machine_id,
                            "gateway_port": self.gateway_port,
                            "poll_wait": self.poll_wait,
                            "write_lock_path": str(self.write_lock_path),
                        },
                    )
                    r.raise_for_status()
                    new_internal_port = int(r.json()["internal_port"])
        except Exception as exc:
            if target_worker is not None:
                stop_orphan = False
                with self._lock:
                    if not target_worker.mounted_profiles:
                        self._workers.pop(target_worker.worker_id, None)
                        stop_orphan = True
                if stop_orphan:
                    self._stop_worker_instance(target_worker)
            if not is_target_bundled:
                with self._lock:
                    still_in_use = any(
                        w.is_alive() and w.runtime_key == target_key and bool(w.mounted_profiles)
                        for w in self._workers.values()
                    )
                if not still_in_use:
                    removed = self.runtime_mgr.remove_runtime(target_key)
                    if removed:
                        self.logger.warning(
                            "Profile[%s] 迁移至 Runtime[%s] 失败 (%s)，已自动清理损坏的目标缓存并保留原 Worker",
                            profile_id,
                            target_key,
                            exc,
                        )
            raise

        # 2. Switch routing pointer to new worker (recording previous healthy runtime for rollback)
        with self._lock:
            if old_worker is not None and old_worker.runtime_key != target_key:
                self._previous_healthy_runtime[profile_id] = (
                    rec.pinned_version or old_worker.version,
                    rec.pinned_sha256 or old_worker.sha256,
                    old_worker.runtime_key,
                )
            self._blocked_runtimes.discard(target_key)
            target_worker.mounted_profiles[profile_id] = new_internal_port
            self._profile_worker_map[profile_id] = target_worker.worker_id
            self._profiles[profile_id] = updated_rec
            self._write_profile_record(updated_rec)
            self._save_shell_state()

        # 3. Unmount from old worker; stop old worker only when 0 profiles remain mounted
        if old_worker is not None and old_worker.worker_id != target_worker.worker_id:
            self._detach_profile_from_worker(profile_id, old_worker)

        active_keys = {w.runtime_key for w in self._workers.values() if w.is_alive()}
        self.runtime_mgr.prune_unused(active_keys, keep_recent=5)
        self.logger.info(
            "Profile[%s] 已平滑迁移至 Worker[%s] (v%s)",
            profile_id,
            target_worker.worker_id,
            target_ver,
        )
        return {
            "ok": True,
            "profile_id": profile_id,
            "runtime_key": target_key,
            "version": target_ver,
            "worker_id": target_worker.worker_id,
        }

    def _detach_profile_from_worker(self, profile_id: str, worker: ManagedWorker) -> None:
        should_stop = False
        if worker.is_legacy:
            with self._lock:
                worker.mounted_profiles.pop(profile_id, None)
                if not worker.mounted_profiles:
                    self._workers.pop(worker.worker_id, None)
                    should_stop = True
        else:
            try:
                with httpx.Client(timeout=5.0, trust_env=False) as c:
                    c.post(
                        f"http://127.0.0.1:{worker.control_port}/_worker/profiles/unmount",
                        headers={"X-Worker-Token": worker.control_token},
                        json={"profile_id": profile_id},
                    )
            except Exception:
                pass
            with self._lock:
                worker.mounted_profiles.pop(profile_id, None)
                if not worker.mounted_profiles:
                    self._workers.pop(worker.worker_id, None)
                    should_stop = True
        if should_stop:
            self._stop_worker_instance(worker)

    def unbind_profile(self, profile_id: str) -> dict[str, Any]:
        with self._lock:
            rec = self._profiles.pop(profile_id, None)
            wid = self._profile_worker_map.pop(profile_id, None)
            worker = self._workers.get(wid) if wid else None
        if worker is not None:
            self._detach_profile_from_worker(profile_id, worker)
        pdir = self.profile_dir(profile_id)
        for fname in ("node_credentials.json", "profile.json"):
            fp = pdir / fname
            if fp.is_file():
                try:
                    fp.unlink()
                except OSError:
                    pass
        self._save_shell_state()
        return {"ok": True, "profile_id": profile_id, "removed": rec is not None}

    def update_shared_mcp_token(self, mcp_token: str, mcp_url: str = "") -> dict[str, Any]:
        clean_token = (mcp_token or "").strip()
        if clean_token:
            self.mcp_token = clean_token
        if (mcp_url or "").strip():
            self.mcp_url = mcp_url.strip()
        self._save_shared_mcp()
        with self._lock:
            workers = list(self._workers.values())
        notified = 0
        for w in workers:
            if not w.is_alive() or w.is_legacy:
                continue
            try:
                with httpx.Client(timeout=5.0, trust_env=False) as c:
                    r = c.post(
                        f"http://127.0.0.1:{w.control_port}/_worker/shared/mcp-token",
                        headers={"X-Worker-Token": w.control_token},
                        json={"mcp_token": self.mcp_token, "mcp_url": self.mcp_url},
                    )
                    if r.status_code == 200:
                        notified += 1
            except Exception:
                pass
        return {"ok": True, "workers_notified": notified}

    def pair_profile(
        self,
        *,
        server_url: str,
        pair_code: str,
        node_name: str = "",
        mcp_token: str = "",
        owner_user_id: str = "",
        replace_node_id: str = "",
        http_client: httpx.Client | None = None,
    ) -> dict[str, Any]:
        clean_server = _bundled_agent._normalize_server_url(server_url)
        origin = normalize_origin(clean_server)
        clean_code = (pair_code or "").strip()
        if not clean_code:
            raise ValueError("缺少一次性配对码 (pair_code)")
        resolved_name = (node_name or _bundled_agent.detect_device_name()).strip()[:80]

        reg_body: dict[str, Any] = {
            "pair_code": clean_code,
            "node_name": resolved_name,
            "vcat_version": "3.1.0",
            "agent_version": self.runtime_mgr.bundled_version,
            "supports_self_upgrade": True,
            "supports_self_uninstall": True,
            "install_kind": _bundled_agent.detect_install_kind(),
            "local_port": self.gateway_port,
            "hostname": _bundled_agent.detect_device_name(),
            "os_platform": platform.system().lower(),
            "arch": platform.machine().lower(),
            "machine_id": self.machine_id,
        }
        if (replace_node_id or "").strip():
            reg_body["replace_node_id"] = replace_node_id.strip()

        if http_client is not None:
            resp = http_client.post("/internal/agents/register", json=reg_body)
        else:
            with httpx.Client(base_url=clean_server, timeout=20.0, follow_redirects=False, trust_env=False) as c:
                resp = c.post("/internal/agents/register", json=reg_body)
        _bundled_agent._raise_for_status(resp)
        reg = resp.json()

        resolved_owner = str(reg.get("owner_user_id") or owner_user_id or "").strip()
        node_id = str(reg["node_id"]).strip()
        node_secret = str(reg["node_secret"]).strip()
        final_name = str(reg.get("node_name") or resolved_name).strip()
        expected_ver = str(reg.get("expected_agent_version") or "").strip()
        expected_sha = str(reg.get("package_sha256") or "").strip().lower()

        if (mcp_token or "").strip():
            self.update_shared_mcp_token(mcp_token.strip())

        profile_id = make_profile_id(clean_server, resolved_owner)
        # If an earlier migrated "default" profile existed for same origin+node_id, clean it up cleanly
        default_pid = make_profile_id(clean_server, "")
        if resolved_owner and default_pid != profile_id:
            with self._lock:
                old_default = self._profiles.get(default_pid)
            if old_default is not None and (not old_default.node_id or old_default.node_id == node_id):
                self.unbind_profile(default_pid)

        pdir = self.profile_dir(profile_id)
        pdir.mkdir(parents=True, exist_ok=True)
        creds_path = pdir / "node_credentials.json"
        creds_payload = {
            "node_id": node_id,
            "node_secret": node_secret,
            "node_name": final_name,
            "configured_node_name": resolved_name,
            "owner_user_id": resolved_owner,
        }
        creds_path.write_text(json.dumps(creds_payload, ensure_ascii=False), encoding="utf-8")
        try:
            os.chmod(creds_path, 0o600)
        except OSError:
            pass

        # Align Runtime version with target server (same version reuses existing Worker; different isolates)
        rt_key, resolved_ver, resolved_sha, _script = self.runtime_mgr.ensure_runtime(
            version=expected_ver,
            sha256=expected_sha,
            server_url=clean_server,
            node_secret=node_secret,
            http_client=http_client,
        )

        now_iso = datetime.now(timezone.utc).isoformat()
        with self._lock:
            prev_rec = self._profiles.get(profile_id)
            old_wid = self._profile_worker_map.get(profile_id)
            old_worker = self._workers.get(old_wid) if old_wid else None

        rec = ProfileRecord(
            profile_id=profile_id,
            server_url=clean_server,
            server_origin=origin,
            owner_user_id=resolved_owner,
            node_id=node_id,
            node_name=final_name,
            pinned_version=resolved_ver,
            pinned_sha256=resolved_sha,
            runtime_key=rt_key,
            created_at=prev_rec.created_at if prev_rec else now_iso,
            updated_at=now_iso,
        )
        mount_res = self.mount_profile(rec)

        # Detach from previous worker if runtime version changed during re-pair
        if old_worker is not None and old_worker.worker_id != mount_res["worker_id"]:
            self._detach_profile_from_worker(profile_id, old_worker)

        health = self.get_health_for_request(
            origin=origin,
            user_id=resolved_owner,
            node_id=node_id,
        )
        return {
            "ok": True,
            "profile_id": profile_id,
            "node_id": node_id,
            "node_name": final_name,
            "owner_user_id": resolved_owner,
            "machine_id": self.machine_id,
            "reused": bool(reg.get("reused")),
            "server_url": clean_server,
            "runtime_key": rt_key,
            "agent_version": resolved_ver,
            "worker_id": mount_res["worker_id"],
            "health": health,
        }

    def resolve_profile(
        self,
        *,
        origin: str = "",
        user_id: str = "",
        node_id: str = "",
    ) -> ProfileRecord | None:
        clean_origin = normalize_origin(origin)
        clean_uid = (user_id or "").strip()
        clean_nid = (node_id or "").strip()

        with self._lock:
            recs = list(self._profiles.values())

        # 1. Exact node_id match (enforcing origin isolation when origin is provided)
        if clean_nid:
            for r in recs:
                if r.node_id == clean_nid:
                    if clean_origin and r.server_origin != clean_origin:
                        return None
                    if clean_uid and r.owner_user_id and r.owner_user_id != clean_uid:
                        return None
                    return r

        # 2. Exact (origin, user_id) match
        if clean_origin:
            origin_matches = [r for r in recs if r.server_origin == clean_origin]
            if not origin_matches:
                return None
            if clean_uid:
                for r in origin_matches:
                    if r.owner_user_id == clean_uid:
                        return r
                # Migrated legacy profile without owner_user_id yet: allow match only if single unknown-owner row
                unknown_owner = [r for r in origin_matches if not r.owner_user_id]
                if len(unknown_owner) == 1 and len(origin_matches) == 1:
                    return unknown_owner[0]
                return None
            # Legacy frontend without ?user_id=: return most recently updated profile for this origin
            origin_matches.sort(key=lambda x: x.updated_at or "", reverse=True)
            return origin_matches[0]

        # 3. Direct loopback call without Origin (e.g. curl http://127.0.0.1:18899/health)
        if clean_uid:
            for r in recs:
                if r.owner_user_id == clean_uid:
                    return r
            return None
        if len(recs) == 1:
            return recs[0]
        return None

    def _other_profiles_summary(self, exclude_profile_id: str = "") -> list[dict[str, Any]]:
        summary: list[dict[str, Any]] = []
        with self._lock:
            recs = list(self._profiles.values())
            workers = dict(self._workers)
            pmap = dict(self._profile_worker_map)
        for r in recs:
            if r.profile_id == exclude_profile_id:
                continue
            w = workers.get(pmap.get(r.profile_id, ""))
            summary.append(
                {
                    "profile_id": r.profile_id,
                    "server_origin": r.server_origin,
                    "server_url": r.server_url,
                    "owner_user_id": r.owner_user_id or None,
                    "node_id": r.node_id or None,
                    "node_name": r.node_name or None,
                    "agent_version": (w.version if w else r.pinned_version) or None,
                    "online": bool(w and w.is_alive()),
                }
            )
        return summary

    def _probe_shared_vcat_status(self) -> dict[str, Any]:
        host, port = _bundled_agent._parse_mcp_host_port(self.mcp_url or DEFAULT_MCP_URL)
        port_open = _bundled_agent._probe_tcp_port(host, port, timeout=0.35)
        token_configured = bool((self.mcp_token or "").strip())
        vcat_info = _bundled_agent.inspect_local_vcat(
            self.mcp_url or DEFAULT_MCP_URL,
            mcp_ready=(port_open and token_configured),
            mcp_port_open=port_open,
            mcp_token_configured=token_configured,
            mcp_error=None if (port_open and token_configured) else (
                "未配置本机发布端服务令牌 (VCAT_MCP_TOKEN)" if not token_configured else f"本机发布端 ({host}:{port}) 未启动或未开启 MCP 服务"
            ),
            vcat_home=self._vcat_home,
        )
        return {
            "mcp_port_open": port_open,
            "mcp_token_configured": token_configured,
            "mcp_ready": bool(port_open and token_configured),
            "mcp_error": None if (port_open and token_configured) else vcat_info.get("status_message"),
            "vcat": vcat_info,
        }

    def get_internal_port(self, profile_id: str) -> int | None:
        with self._lock:
            wid = self._profile_worker_map.get(profile_id)
            if not wid:
                return None
            w = self._workers.get(wid)
            if not w or not w.is_alive():
                return None
            return w.mounted_profiles.get(profile_id)

    def get_health_for_request(
        self,
        *,
        origin: str = "",
        user_id: str = "",
        node_id: str = "",
    ) -> dict[str, Any]:
        rec = self.resolve_profile(origin=origin, user_id=user_id, node_id=node_id)
        others = self._other_profiles_summary(exclude_profile_id=rec.profile_id if rec else "")
        if rec is None:
            vcat_shared = self._probe_shared_vcat_status()
            return {
                "agent_online": True,
                "gateway_mode": "multi_profile",
                "shell_version": SHELL_VERSION,
                "paired": False,
                "credentials_invalid": False,
                "agent_version": self.runtime_mgr.bundled_version,
                "mode": "client_local",
                "install_kind": _bundled_agent.detect_install_kind(),
                "daemon_installed": _bundled_agent.detect_daemon_installed(self.root_dir),
                "supports_self_upgrade": True,
                "supports_gui_hot_upgrade": True,
                "supports_self_uninstall": True,
                "supports_port_change": True,
                "state_dir_hash": _bundled_agent._state_dir_hash(self.root_dir),
                "machine_id": self.machine_id,
                "node_id": None,
                "node_name": None,
                "owner_user_id": None,
                "server_url": None,
                "local_port": self.gateway_port,
                "mcp_ready": vcat_shared["mcp_ready"],
                "mcp_port_open": vcat_shared["mcp_port_open"],
                "mcp_token_configured": vcat_shared["mcp_token_configured"],
                "mcp_error": vcat_shared["mcp_error"],
                "mcp_tool_count": 0,
                "vcat": vcat_shared["vcat"],
                "os_platform": platform.system().lower(),
                "arch": platform.machine().lower(),
                "hostname": _bundled_agent.detect_device_name(),
                "pid": os.getpid(),
                "other_profiles_count": len(others),
                "other_profiles": others,
            }

        internal_port = self.get_internal_port(rec.profile_id)
        snap: dict[str, Any] = {}
        if internal_port:
            try:
                with httpx.Client(timeout=2.5, trust_env=False) as c:
                    r = c.get(f"http://127.0.0.1:{internal_port}/health")
                    if r.status_code == 200:
                        snap = r.json()
            except Exception:
                snap = {}

        # Sync newly learned owner_user_id from heartbeat back to profile.json
        learned_owner = str(snap.get("owner_user_id") or "").strip()
        if learned_owner and not rec.owner_user_id:
            rec.owner_user_id = learned_owner
            self._write_profile_record(rec)

        return {
            **snap,
            "agent_online": True,
            "gateway_mode": "multi_profile",
            "shell_version": SHELL_VERSION,
            "profile_id": rec.profile_id,
            "runtime_key": rec.runtime_key,
            "owner_user_id": rec.owner_user_id or learned_owner or None,
            "node_id": snap.get("node_id") or rec.node_id or None,
            "node_name": snap.get("node_name") or rec.node_name or None,
            "server_url": rec.server_url,
            "agent_version": snap.get("agent_version") or rec.pinned_version or self.runtime_mgr.bundled_version,
            "local_port": self.gateway_port,
            "other_profiles_count": len(others),
            "other_profiles": others,
        }

    def handle_protocol_url(self, raw_url: str) -> dict[str, Any]:
        parsed = _bundled_agent.parse_protocol_url(raw_url)
        action = parsed["action"]
        params = parsed["params"]
        server_url = params.get("server") or params.get("server_url") or ""
        if action == "pair":
            return self.pair_profile(
                server_url=server_url,
                pair_code=params.get("code") or params.get("pair_code") or "",
                node_name=params.get("name") or params.get("node_name") or "",
                mcp_token=params.get("mcp_token") or "",
                owner_user_id=params.get("user_id") or "",
                replace_node_id=params.get("replace_node_id") or params.get("node_id") or "",
            )
        if action == "repair":
            sub = (params.get("action") or ("rebind_pair" if params.get("code") else "reconnect_heartbeat")).strip()
            if sub == "rebind_pair" and params.get("code"):
                return self.pair_profile(
                    server_url=server_url,
                    pair_code=params.get("code") or "",
                    node_name=params.get("name") or "",
                    mcp_token=params.get("mcp_token") or "",
                    owner_user_id=params.get("user_id") or "",
                    replace_node_id=params.get("replace_node_id") or params.get("node_id") or "",
                )
            if sub == "update_mcp_token" and params.get("mcp_token"):
                return self.update_shared_mcp_token(params.get("mcp_token") or "")
            rec = self.resolve_profile(
                origin=server_url,
                user_id=params.get("user_id") or "",
                node_id=params.get("node_id") or "",
            )
            if rec is not None:
                iport = self.get_internal_port(rec.profile_id)
                if iport:
                    ticket = _bundled_agent.sign_local_self_ticket(self.profile_dir(rec.profile_id))
                    headers = {"Content-Type": "application/json"}
                    if ticket:
                        headers["X-Local-Ticket"] = ticket
                    with httpx.Client(timeout=10.0, trust_env=False) as c:
                        r = c.post(
                            f"http://127.0.0.1:{iport}/local/repair",
                            headers=headers,
                            json={"action": sub, "server_url": server_url},
                        )
                        return r.json() if r.status_code < 500 else {"ok": False, "status": r.status_code}
            return {"ok": True, "action": sub, "health": self.get_health_for_request(origin=server_url)}
        if action in ("start", "change-port", "change_port"):
            launch_id = params.get("launch_id") or ""
            launch_token = params.get("launch_token") or ""
            if launch_id and launch_token and server_url:
                rec = self.resolve_profile(origin=server_url, user_id=params.get("user_id") or "")
                _bundled_agent.report_launch_status(
                    server_url,
                    launch_id=launch_id,
                    launch_token=launch_token,
                    status="started",
                    message=f"多环境统一网关已在端口 {self.gateway_port} 就绪",
                    requested_port=self.gateway_port,
                    active_port=self.gateway_port,
                    node_id=rec.node_id if rec else None,
                    node_name=rec.node_name if rec else None,
                )
            return {"ok": True, "action": action, "gateway_port": self.gateway_port}
        if action == "uninstall":
            _bundled_agent.schedule_detached_uninstall(self.root_dir, delay_sec=1.2)
            threading.Thread(target=self.stop, daemon=True).start()
            return {"ok": True, "action": "uninstall"}
        return {"ok": True, "action": action, "gateway_port": self.gateway_port}

    def _build_status_html(self) -> str:
        profiles = self.list_profiles()
        workers = self.list_workers()
        p_rows = []
        for p in profiles:
            badge = "🟢 在线" if p["worker_alive"] else "🔴 离线"
            p_rows.append(
                f"<tr><td>{html.escape(badge)}</td>"
                f"<td><code>{html.escape(str(p.get('server_origin') or ''))}</code></td>"
                f"<td>{html.escape(str(p.get('node_name') or '-'))}</td>"
                f"<td><code>{html.escape(str(p.get('owner_user_id') or '-'))}</code></td>"
                f"<td><strong>v{html.escape(str(p.get('worker_version') or '-'))}</strong></td>"
                f"<td><code>{html.escape(str(p.get('worker_pid') or '-'))}</code></td></tr>"
            )
        w_rows = []
        for w in workers:
            w_rows.append(
                f"<li><code>{html.escape(w['worker_id'])}</code> · v{html.escape(w['version'])} · "
                f"PID={w['pid']} · Profiles={len(w['mounted_profiles'])}</li>"
            )
        return (
            "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'/>"
            "<title>获客空间本机执行端 · 多环境隔离控制台</title>"
            "<style>body{font-family:-apple-system,BlinkMacSystemFont,sans-serif;max-width:860px;margin:28px auto;padding:0 16px;color:#0f172a}"
            "table{width:100%;border-collapse:collapse;margin-top:12px}th,td{border:1px solid #e2e8f0;padding:8px 10px;text-align:left;font-size:13px}"
            "th{background:#f8fafc}code{background:#f1f5f9;padding:2px 5px;border-radius:4px}</style></head><body>"
            f"<h2>获客空间本机执行端（多环境 / 多账号 / 版本隔离网关）</h2>"
            f"<p>外壳版本：<strong>v{html.escape(SHELL_VERSION)}</strong> · 统一网关：<code>127.0.0.1:{self.gateway_port}</code> · "
            f"小V猫令牌：{'已配置' if self.mcp_token else '未配置'}</p>"
            "<h3>已配对环境与账号（Profiles）</h3>"
            + (
                "<table><thead><tr><th>状态</th><th>服务端环境</th><th>节点名</th><th>账号 ID</th><th>运行版本</th><th>Worker PID</th></tr></thead>"
                f"<tbody>{''.join(p_rows)}</tbody></table>"
                if p_rows
                else "<p>暂无已配对环境，请前往获客空间网页点击「一键配对本机」。</p>"
            )
            + "<h3>运行中版本 Worker 进程</h3>"
            + (f"<ul>{''.join(w_rows)}</ul>" if w_rows else "<p>暂无活跃 Worker 进程。</p>")
            + "</body></html>"
        )

    def _start_gateway_server(self) -> ThreadingHTTPServer:
        sup = self

        class GatewayHandler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def _cors_origin(self) -> str:
                raw = (self.headers.get("Origin") or "").strip()
                if raw and _bundled_agent._is_valid_http_origin(raw):
                    return raw
                return ""

            def _write_cors(self, origin: str) -> None:
                if origin:
                    self.send_header("Access-Control-Allow-Origin", origin)
                    self.send_header("Vary", "Origin")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Local-Ticket, Authorization")
                self.send_header("Access-Control-Allow-Private-Network", "true")

            def _send_json(self, code: int, payload: dict[str, Any]) -> None:
                raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self._write_cors(self._cors_origin())
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                try:
                    self.wfile.write(raw)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def _read_json(self) -> dict[str, Any]:
                length = int(self.headers.get("Content-Length") or "0")
                if length <= 0:
                    return {}
                raw = self.rfile.read(min(length, 4 * 1024 * 1024))
                data = json.loads(raw.decode("utf-8")) if raw else {}
                return data if isinstance(data, dict) else {}

            def _extract_node_id_from_ticket(self, ticket: str) -> str:
                parts = (ticket or "").strip().split(".")
                if len(parts) >= 3 and parts[0]:
                    return parts[0]
                return ""

            def _proxy_to_profile(self, rec: ProfileRecord, method: str, raw_body: bytes | None = None) -> None:
                internal_port = sup.get_internal_port(rec.profile_id)
                if not internal_port:
                    self._send_json(503, {"detail": f"环境 {rec.server_origin} 的执行 Worker 正在启动中，请稍后重试"})
                    return
                fwd_headers: dict[str, str] = {}
                for h_name in ("Origin", "Content-Type", "X-Local-Ticket", "Range", "Accept"):
                    val = self.headers.get(h_name)
                    if val:
                        fwd_headers[h_name] = val
                target_url = f"http://127.0.0.1:{internal_port}{self.path}"
                try:
                    with httpx.Client(timeout=60.0, trust_env=False) as c:
                        with c.stream(method, target_url, headers=fwd_headers, content=raw_body) as resp:
                            self.send_response(resp.status_code)
                            sent_cors = False
                            for k, v in resp.headers.items():
                                kl = k.lower()
                                if kl in ("transfer-encoding", "connection", "keep-alive", "content-encoding"):
                                    continue
                                if kl == "access-control-allow-origin":
                                    sent_cors = True
                                self.send_header(k, v)
                            if not sent_cors:
                                self._write_cors(self._cors_origin())
                            self.end_headers()
                            for chunk in resp.iter_bytes(chunk_size=65536):
                                if chunk:
                                    self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    pass
                except Exception as exc:
                    self._send_json(502, {"detail": f"转发至本机执行端 Worker 失败: {exc}"})

            def do_OPTIONS(self) -> None:
                self.send_response(204)
                self._write_cors(self._cors_origin())
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self) -> None:
                parsed = urlparse(self.path)
                qs = parse_qs(parsed.query)
                if parsed.path == "/":
                    body = sup._build_status_html().encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                if parsed.path == "/health":
                    origin = (self.headers.get("Origin") or (qs.get("server_url") or [""])[0]).strip()
                    user_id = (qs.get("user_id") or [""])[0].strip()
                    node_id = (qs.get("node_id") or [""])[0].strip()
                    snap = sup.get_health_for_request(origin=origin, user_id=user_id, node_id=node_id)
                    self._send_json(200, snap)
                    return

                if parsed.path == "/local/profiles":
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "shell_version": SHELL_VERSION,
                            "gateway_port": sup.gateway_port,
                            "profiles": sup.list_profiles(),
                            "workers": sup.list_workers(),
                        },
                    )
                    return

                origin = (self.headers.get("Origin") or "").strip()
                ticket = (self.headers.get("X-Local-Ticket") or (qs.get("ticket") or [""])[0]).strip()
                node_id = (qs.get("node_id") or [""])[0].strip() or self._extract_node_id_from_ticket(ticket)
                user_id = (qs.get("user_id") or [""])[0].strip()
                rec = sup.resolve_profile(origin=origin, user_id=user_id, node_id=node_id)
                if rec is None:
                    self._send_json(404, {"detail": "未找到当前环境或账号对应的本机执行端 Profile"})
                    return
                self._proxy_to_profile(rec, "GET")

            def do_POST(self) -> None:
                parsed = urlparse(self.path)
                qs = parse_qs(parsed.query)
                if parsed.path == "/_internal/profile-upgrade":
                    tok = (self.headers.get("X-Shell-Token") or "").strip()
                    if not hmac.compare_digest(tok, sup.shell_internal_token):
                        self._send_json(401, {"detail": "invalid shell token"})
                        return
                    try:
                        body = self._read_json()
                        res = sup.migrate_profile(
                            str(body.get("profile_id") or ""),
                            version=str(body.get("version") or ""),
                            sha256=str(body.get("sha256") or ""),
                            runtime_path=str(body.get("runtime_path") or ""),
                        )
                        self._send_json(200, res)
                    except Exception as exc:
                        self._send_json(422, {"detail": str(exc)})
                    return

                if parsed.path == "/_internal/protocol":
                    if (self.headers.get("Origin") or "").strip():
                        self._send_json(403, {"detail": "forbidden browser origin"})
                        return
                    tok = (self.headers.get("X-Shell-Token") or "").strip()
                    if not tok or not hmac.compare_digest(tok, sup.shell_internal_token):
                        self._send_json(401, {"detail": "invalid shell token"})
                        return
                    try:
                        body = self._read_json()
                        res = sup.handle_protocol_url(str(body.get("url") or ""))
                        self._send_json(200, res)
                    except Exception as exc:
                        self._send_json(422, {"detail": str(exc)})
                    return

                if parsed.path == "/local/pair":
                    raw_origin = (self.headers.get("Origin") or "").strip()
                    try:
                        body = self._read_json()
                    except Exception:
                        self._send_json(400, {"detail": "请求 JSON 格式无效"})
                        return
                    target_server = str(body.get("server_url") or raw_origin or "").strip()
                    if raw_origin and normalize_origin(raw_origin) != normalize_origin(target_server):
                        self._send_json(403, {"detail": "配对请求的 Origin 与目标服务端地址不一致，已拒绝"})
                        return
                    try:
                        res = sup.pair_profile(
                            server_url=target_server,
                            pair_code=str(body.get("pair_code") or ""),
                            node_name=str(body.get("node_name") or ""),
                            mcp_token=str(body.get("mcp_token") or ""),
                            owner_user_id=str(body.get("user_id") or body.get("owner_user_id") or ""),
                            replace_node_id=str(body.get("replace_node_id") or ""),
                        )
                        self._send_json(200, res)
                    except httpx.HTTPStatusError as exc:
                        detail = f"配对注册失败 (HTTP {exc.response.status_code})"
                        try:
                            j = exc.response.json()
                            if isinstance(j, dict) and j.get("detail"):
                                detail = str(j["detail"])
                        except Exception:
                            pass
                        self._send_json(exc.response.status_code, {"detail": detail})
                    except Exception as exc:
                        self._send_json(422, {"detail": str(exc)})
                    return

                if parsed.path == "/local/repair":
                    raw_origin = (self.headers.get("Origin") or "").strip()
                    try:
                        raw_bytes = self.rfile.read(min(int(self.headers.get("Content-Length") or "0"), 4 * 1024 * 1024))
                        body = json.loads(raw_bytes.decode("utf-8")) if raw_bytes else {}
                        if not isinstance(body, dict):
                            body = {}
                    except Exception:
                        self._send_json(400, {"detail": "请求 JSON 格式无效"})
                        return
                    action = str(body.get("action") or "reconnect_heartbeat").strip()
                    target_server = str(body.get("server_url") or raw_origin or "").strip()
                    user_id = str(body.get("user_id") or (qs.get("user_id") or [""])[0] or "").strip()
                    if action == "update_mcp_token":
                        tok = str(body.get("mcp_token") or "").strip()
                        if not tok:
                            self._send_json(422, {"detail": "请先粘贴本机发布端服务令牌 (VCAT_MCP_TOKEN)"})
                            return
                        sup.update_shared_mcp_token(tok)
                        snap = sup.get_health_for_request(origin=target_server, user_id=user_id)
                        self._send_json(200, {"ok": True, "actions_done": ["已更新本机共享发布端服务令牌并同步至全部环境"], "diagnose": snap})
                        return
                    if action == "rebind_pair" and body.get("pair_code"):
                        try:
                            res = sup.pair_profile(
                                server_url=target_server,
                                pair_code=str(body.get("pair_code") or ""),
                                node_name=str(body.get("node_name") or ""),
                                mcp_token=str(body.get("mcp_token") or ""),
                                owner_user_id=user_id,
                                replace_node_id=str(body.get("replace_node_id") or ""),
                            )
                            self._send_json(200, {"ok": True, **res, "diagnose": res.get("health")})
                        except Exception as exc:
                            self._send_json(422, {"detail": str(exc)})
                        return
                    if action == "unbind_profile":
                        pid = str(body.get("profile_id") or "").strip()
                        if not pid:
                            rec = sup.resolve_profile(origin=target_server, user_id=user_id)
                            pid = rec.profile_id if rec else ""
                        if not pid:
                            self._send_json(404, {"detail": "未找到要解绑的环境 Profile"})
                            return
                        self._send_json(200, sup.unbind_profile(pid))
                        return
                    ticket = (self.headers.get("X-Local-Ticket") or "").strip()
                    node_id = str(body.get("node_id") or "").strip() or self._extract_node_id_from_ticket(ticket)
                    rec = sup.resolve_profile(origin=target_server, user_id=user_id, node_id=node_id)
                    if rec is None:
                        self._send_json(404, {"detail": "未找到当前环境或账号对应的本机执行端 Profile，请先配对"})
                        return
                    self._proxy_to_profile(rec, "POST", raw_body=raw_bytes)
                    return

                if parsed.path == "/local/uninstall":
                    _bundled_agent.schedule_detached_uninstall(sup.root_dir, delay_sec=1.2)
                    threading.Thread(target=sup.stop, daemon=True).start()
                    self._send_json(200, {"ok": True, "uninstalling": True})
                    return

                if parsed.path == "/_internal/shutdown":
                    if (self.headers.get("Origin") or "").strip():
                        self._send_json(403, {"detail": "forbidden browser origin"})
                        return
                    tok = (self.headers.get("X-Shell-Token") or "").strip()
                    if not tok or not hmac.compare_digest(tok, sup.shell_internal_token):
                        self._send_json(401, {"detail": "invalid shell token"})
                        return
                    threading.Thread(target=sup.stop, daemon=True).start()
                    self._send_json(200, {"ok": True, "shutting_down": True})
                    return

                # Proxy all remaining profile-scoped POST routes (/local/diagnose, /local/workshop/*, /local/workbuddy/*, /local/files/*)
                raw_origin = (self.headers.get("Origin") or "").strip()
                length = int(self.headers.get("Content-Length") or "0")
                raw_bytes = self.rfile.read(min(length, 16 * 1024 * 1024)) if length > 0 else b""
                ticket = (self.headers.get("X-Local-Ticket") or (qs.get("ticket") or [""])[0]).strip()
                node_id = (qs.get("node_id") or [""])[0].strip() or self._extract_node_id_from_ticket(ticket)
                user_id = (qs.get("user_id") or [""])[0].strip()
                rec = sup.resolve_profile(origin=raw_origin, user_id=user_id, node_id=node_id)
                if rec is None:
                    self._send_json(404, {"detail": "未找到当前环境或账号对应的本机执行端 Profile"})
                    return
                self._proxy_to_profile(rec, "POST", raw_body=raw_bytes)

        srv = ThreadingHTTPServer(("127.0.0.1", self.gateway_port), GatewayHandler)
        self.gateway_port = int(srv.server_address[1])
        t = threading.Thread(target=srv.serve_forever, daemon=True, name="shell-gateway-http")
        t.start()
        return srv

    def _record_worker_crash_and_should_rollback(self, runtime_key: str, *, window_sec: float = 45.0, threshold: int = 2) -> bool:
        """Return True when a non-bundled runtime repeatedly crashes within `window_sec`, triggering auto-rollback."""
        if not runtime_key or runtime_key == self.runtime_mgr.bundled_runtime_key:
            return False
        now_m = time.monotonic()
        with self._lock:
            hist = [ts for ts in self._runtime_crash_times.get(runtime_key, []) if (now_m - ts) <= window_sec]
            hist.append(now_m)
            self._runtime_crash_times[runtime_key] = hist
            if len(hist) >= threshold:
                self._blocked_runtimes.add(runtime_key)
                return True
        return False

    def _rollback_profile_to_healthy(self, rec: ProfileRecord, broken_runtime_key: str) -> None:
        with self._lock:
            prev = self._previous_healthy_runtime.get(rec.profile_id)
        if prev and prev[2] and prev[2] != broken_runtime_key and prev[2] not in self._blocked_runtimes:
            fb_ver, fb_sha, fb_key = prev
        else:
            fb_ver = self.runtime_mgr.bundled_version
            fb_sha = self.runtime_mgr.bundled_sha256
            fb_key = self.runtime_mgr.bundled_runtime_key
        rec.pinned_version = fb_ver
        rec.pinned_sha256 = fb_sha
        rec.runtime_key = fb_key
        rec.updated_at = datetime.now(timezone.utc).isoformat()
        try:
            self.runtime_mgr.remove_runtime(broken_runtime_key)
        except Exception:
            pass
        self.logger.warning(
            "Worker Runtime[%s] 短时间内连续崩溃，已自动熔断并回滚 Profile[%s] 至安全版本 v%s (%s)",
            broken_runtime_key,
            rec.profile_id,
            fb_ver,
            fb_key,
        )
        self.mount_profile(rec)

    def _watchdog_loop(self) -> None:
        while not self._stop_event.is_set():
            self._stop_event.wait(timeout=5.0)
            if self._stop_event.is_set():
                break
            with self._lock:
                dead_workers = [w for w in self._workers.values() if not w.is_alive()]
                recs = dict(self._profiles)
            for w in dead_workers:
                affected = list(w.mounted_profiles.keys())
                should_rollback = self._record_worker_crash_and_should_rollback(w.runtime_key)
                self.logger.warning(
                    "检测到 Worker[%s] (v%s) 异常退出，正在%s并恢复 %d 个 Profile",
                    w.worker_id,
                    w.version,
                    "自动熔断回滚" if should_rollback else "隔离重启",
                    len(affected),
                )
                with self._lock:
                    self._workers.pop(w.worker_id, None)
                for pid in affected:
                    rec = recs.get(pid)
                    if rec is not None:
                        try:
                            if should_rollback:
                                self._rollback_profile_to_healthy(rec, w.runtime_key)
                            else:
                                self.mount_profile(rec)
                        except Exception as exc:
                            self.logger.warning("恢复 Profile[%s] 失败: %s", pid, exc)

    def start(self, *, handle_url: str = "", acquire_lock: bool = True) -> int:
        if acquire_lock:
            self._lock_fh = _bundled_agent.acquire_instance_lock(self.root_dir)
        self._gateway_srv = self._start_gateway_server()
        self._save_shell_state()

        # Boot all persisted profiles into their respective versioned Workers
        with self._lock:
            initial_profiles = list(self._profiles.values())
        for rec in initial_profiles:
            try:
                self.mount_profile(rec)
            except Exception as exc:
                self.logger.warning("启动 Profile[%s] 失败: %s", rec.profile_id, exc)

        if handle_url:
            try:
                self.handle_protocol_url(handle_url)
            except Exception as exc:
                self.logger.warning("处理协议唤起 URL 失败: %s", exc)

        self._watchdog_thread = threading.Thread(target=self._watchdog_loop, daemon=True, name="shell-worker-watchdog")
        self._watchdog_thread.start()
        self.logger.info(
            "ShellSupervisor 已启动 | shell=v%s | gateway=127.0.0.1:%d | profiles=%d | workers=%d",
            SHELL_VERSION,
            self.gateway_port,
            len(self._profiles),
            len(self._workers),
        )
        return self.gateway_port

    def stop(self) -> None:
        self._stop_event.set()
        with self._lock:
            workers = list(self._workers.values())
            self._workers.clear()
            self._profile_worker_map.clear()
        for w in workers:
            self._stop_worker_instance(w)
        srv = self._gateway_srv
        if srv is not None:
            try:
                srv.shutdown()
                srv.server_close()
            except Exception:
                pass
            self._gateway_srv = None
        if self._lock_fh is not None:
            try:
                self._lock_fh.close()
            except Exception:
                pass
            self._lock_fh = None


def forward_protocol_url_to_shell(
    raw_url: str,
    *,
    gateway_port: int = DEFAULT_GATEWAY_PORT,
    root_dir: Path | None = None,
) -> bool:
    """If the multi-profile shell gateway is already listening on gateway_port, forward deep-link URL."""
    base_dir = (
        Path(root_dir).expanduser()
        if root_dir is not None
        else Path(os.environ.get("VCAT_STATE_DIR") or (Path.home() / ".acquisition-vcat-agent")).expanduser()
    )
    tok_file = base_dir / ".shell_token"
    shell_tok = ""
    if tok_file.is_file():
        try:
            shell_tok = tok_file.read_text(encoding="utf-8").strip()
        except OSError:
            shell_tok = ""
    if not shell_tok:
        return False
    try:
        with httpx.Client(timeout=8.0, trust_env=False) as c:
            r = c.get(f"http://127.0.0.1:{int(gateway_port)}/health")
            if r.status_code != 200:
                return False
            data = r.json()
            if data.get("gateway_mode") != "multi_profile":
                return False
            r2 = c.post(
                f"http://127.0.0.1:{int(gateway_port)}/_internal/protocol",
                headers={"X-Shell-Token": shell_tok},
                json={"url": raw_url},
            )
            return r2.status_code < 400
    except Exception:
        return False
