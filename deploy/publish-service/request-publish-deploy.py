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
HEALTH_URL = os.environ.get("PUBLISH_HEALTH_URL", "http://127.0.0.1:8011/healthz")
WORKSPACE = Path(os.environ.get("WORKSPACE", ""))


def run(cmd: list[str], *, cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess:
    print("+", " ".join(cmd), flush=True)
    return subprocess.run(cmd, cwd=str(cwd) if cwd else None, check=check)


def main() -> int:
    if len(sys.argv) < 2 or not re.fullmatch(r"[0-9a-f]{40}", sys.argv[1]):
        print("Usage: request-publish-deploy.py <40-char-commit-sha>", file=sys.stderr)
        return 2
    commit = sys.argv[1]
    source_dir = (WORKSPACE / "source") if WORKSPACE else Path.cwd()
    if not (source_dir / "backend" / "app" / "publish_service" / "main.py").is_file():
        print(f"Missing publish_service source under {source_dir}", file=sys.stderr)
        return 3

    # If invoked as unprivileged Jenkins user, escalate cleanly via configured sudo rule.
    if os.geteuid() != 0 and os.environ.get("PUBLISH_DEPLOY_AS_ROOT") != "1":
        env_cmd = [
            "sudo", "-n",
            f"WORKSPACE={source_dir.parent}",
            "PUBLISH_DEPLOY_AS_ROOT=1",
            sys.executable, str(Path(__file__).resolve()), commit,
        ]
        res = subprocess.run(env_cmd)
        return res.returncode

    RELEASES_DIR.mkdir(parents=True, exist_ok=True)
    release_dir = RELEASES_DIR / commit
    if release_dir.exists():
        shutil.rmtree(release_dir)

    archive_tar = RELEASES_DIR / f"{commit}.tar"
    run(["git", "-C", str(source_dir), "archive", "--format=tar", "-o", str(archive_tar), commit])
    release_dir.mkdir(parents=True, exist_ok=True)
    run(["tar", "-xf", str(archive_tar), "-C", str(release_dir)])
    archive_tar.unlink(missing_ok=True)

    python_bin = os.environ.get(
        "ACQUISITION_PYTHON_BIN",
        "/opt/acquisition-space/tools/cpython-3.12.13-linux-x86_64-gnu/bin/python3.12",
    )
    uv_bin = shutil.which("uv") or "/usr/local/bin/uv"
    run([uv_bin, "sync", "--project", "backend", "--python", python_bin, "--locked"], cwd=release_dir)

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
            with urllib.request.urlopen(HEALTH_URL, timeout=2) as resp:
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
