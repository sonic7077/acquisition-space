#!/usr/bin/env python3
"""Deploy and restart ONLY acquisition-space-publish.service from a verified checkout."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import urllib.request

PUBLISH_BASE = Path(os.environ.get("PUBLISH_BASE_DIR", "/opt/acquisition-space-publish"))
RELEASES_DIR = PUBLISH_BASE / "releases"
CURRENT_LINK = PUBLISH_BASE / "current"
SERVICE_NAME = os.environ.get("PUBLISH_SYSTEMD_SERVICE", "acquisition-space-publish.service")
PUBLISH_HOST = os.environ.get("PUBLISH_SERVICE_HOST", "127.0.0.1").strip() or "127.0.0.1"
PUBLISH_PORT = os.environ.get("PUBLISH_SERVICE_PORT", "8011").strip() or "8011"
_PROBE_HOST = "127.0.0.1" if PUBLISH_HOST in ("0.0.0.0", "::") else PUBLISH_HOST
HEALTH_URL = os.environ.get("PUBLISH_HEALTH_URL", f"http://{_PROBE_HOST}:{PUBLISH_PORT}/healthz")
WORKSPACE = Path(os.environ.get("WORKSPACE", "")) if os.environ.get("WORKSPACE") else None
_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def run(cmd: list[str], *, cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess:
    print("+", " ".join(cmd), flush=True)
    return subprocess.run(cmd, cwd=str(cwd) if cwd else None, check=check)


def _sync_release_ownership(release_dir: Path) -> None:
    try:
        base_stat = PUBLISH_BASE.stat()
    except OSError:
        return
    uid, gid = base_stat.st_uid, base_stat.st_gid
    if uid == 0 and gid == 0:
        return
    for root, dirs, files in os.walk(release_dir):
        os.chown(root, uid, gid)
        for name in dirs:
            os.chown(os.path.join(root, name), uid, gid)
        for name in files:
            p = os.path.join(root, name)
            if not os.path.islink(p):
                os.chown(p, uid, gid)


ALLOWED_SOURCE_ROOTS = (
    Path("/var/lib/jenkins/workspace"),
    Path("/opt/acquisition-jenkins"),
)


def _validate_source_dir(candidate: Path) -> Path:
    resolved = candidate.resolve()
    if not any(resolved == root or root in resolved.parents for root in ALLOWED_SOURCE_ROOTS):
        raise ValueError(f"Source directory {resolved} is outside allowlisted workspace roots")
    return resolved


def main() -> int:
    if len(sys.argv) < 2 or not re.fullmatch(r"[0-9a-f]{40}", sys.argv[1]):
        print("Usage: request-publish-deploy.py <40-char-commit-sha> [--source-dir <path>]", file=sys.stderr)
        return 2
    commit = sys.argv[1]
    explicit_source: Path | None = None
    if len(sys.argv) >= 4 and sys.argv[2] == "--source-dir":
        explicit_source = Path(sys.argv[3]).resolve()
    source_dir = explicit_source or ((WORKSPACE / "source") if WORKSPACE else Path.cwd()).resolve()
    if os.geteuid() == 0:
        try:
            source_dir = _validate_source_dir(source_dir)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 4
    if not (source_dir / "backend" / "app" / "publish_service" / "main.py").is_file():
        print(f"Missing publish_service source under {source_dir}", file=sys.stderr)
        return 3

    # If invoked as unprivileged Jenkins user, escalate cleanly via configured sudo rule.
    if os.geteuid() != 0:
        system_python = os.environ.get("SYSTEM_PYTHON_BIN", "/usr/bin/python3").strip() or "/usr/bin/python3"
        sudo_cmd = [
            "sudo", "-n",
            system_python, str(Path(__file__).resolve()), commit,
            "--source-dir", str(source_dir),
        ]
        res = subprocess.run(sudo_cmd)
        return res.returncode

    RELEASES_DIR.mkdir(parents=True, exist_ok=True)
    release_dir = RELEASES_DIR / commit
    if release_dir.exists():
        shutil.rmtree(release_dir)

    archive_tar = RELEASES_DIR / f"{commit}.tar"
    run(["git", "-C", str(source_dir), "archive", "--format=tar", "-o", str(archive_tar), commit])
    release_dir.mkdir(parents=True, exist_ok=True)
    run(["tar", "--no-same-owner", "--no-same-permissions", "-xf", str(archive_tar), "-C", str(release_dir)])
    archive_tar.unlink(missing_ok=True)

    python_bin = (
        os.environ.get("ACQUISITION_PYTHON_BIN", "").strip()
        or shutil.which("python3.12")
        or shutil.which("python3")
        or sys.executable
    )
    uv_bin = os.environ.get("ACQUISITION_UV_BIN", "").strip() or shutil.which("uv") or "/usr/local/bin/uv"
    run([uv_bin, "sync", "--project", "backend", "--python", python_bin, "--locked"], cwd=release_dir)
    _sync_release_ownership(release_dir)

    # Atomic symlink switch without touching main Web service directory
    tmp_link = PUBLISH_BASE / ".current.next"
    tmp_link.unlink(missing_ok=True)
    tmp_link.symlink_to(release_dir)
    tmp_link.replace(CURRENT_LINK)

    # Prune older releases (keep latest 5)
    releases = sorted(RELEASES_DIR.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in releases[5:]:
        if old.is_dir() and old.resolve() != CURRENT_LINK.resolve():
            shutil.rmtree(old, ignore_errors=True)

    print(f"Restarting {SERVICE_NAME}", flush=True)
    run(["systemctl", "restart", SERVICE_NAME])

    for _ in range(30):
        try:
            with _NO_PROXY_OPENER.open(HEALTH_URL, timeout=2) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                if resp.status == 200 and data.get("status") == "ok":
                    print(f"PUBLISH_SERVICE_DEPLOY_OK {commit} health={data}", flush=True)
                    return 0
        except Exception:
            time.sleep(1)

    run(["systemctl", "status", "--no-pager", SERVICE_NAME], check=False)
    print(f"Publish service failed health check at {HEALTH_URL}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

