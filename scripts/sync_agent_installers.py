#!/usr/bin/env python3
"""Check executor source changes, trigger/wait GitHub Actions installer builds, and atomically sync to production."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time
from typing import Any

TRACKED_INSTALLER_PATHS: tuple[str, ...] = (
    "executor/vcat_agent.py",
    "executor/workbuddy_bridge.py",
    "executor/skill_runtime.py",
    "executor/desktop_app.py",
    "executor/packaging",
)

EXPECTED_PLATFORMS: dict[str, str] = {
    "macos_arm64": "AcquisitionAgent-macOS-arm64.pkg",
    "macos_x64": "AcquisitionAgent-macOS-x64.pkg",
    "windows_x64": "AcquisitionAgent-Windows-x64-Setup.exe",
}

DEFAULT_GH_REPO = "sonic7077/acquisition-space"
DEFAULT_WORKFLOW_FILE = "build-agent-installers.yml"
DEFAULT_RELEASE_TAG = "agent-installers-latest"
DEFAULT_SSH_HOST = "acquisition-space-prod"
DEFAULT_REMOTE_DIR = "/var/lib/acquisition-space/agent-installers"
DEFAULT_REMOTE_OWNER = "acquisition-space:acquisition-space"


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def compute_source_hash(repo_root: Path, commit: str = "HEAD") -> str:
    """Compute deterministic 16-char SHA-256 fingerprint across executor packaging sources at a Git commit."""
    res = subprocess.run(
        ["git", "-C", str(repo_root), "ls-tree", "-r", commit, "--", *TRACKED_INSTALLER_PATHS],
        capture_output=True,
        text=True,
        timeout=20,
    )
    if res.returncode != 0:
        detail = (res.stderr or res.stdout or "").strip()[:240]
        raise RuntimeError(f"无法读取提交 {commit} 的客户端源码树：{detail}")
    entries: list[tuple[str, str]] = []
    for line in res.stdout.splitlines():
        if not line.strip():
            continue
        meta, rel_path = line.split("\t", 1)
        parts = meta.split()
        if len(parts) >= 3 and parts[1] == "blob":
            entries.append((rel_path, parts[2]))
    if not entries:
        raise RuntimeError(f"提交 {commit} 中未找到客户端打包相关源码")
    entries.sort(key=lambda item: item[0])
    digest = hashlib.sha256(
        "\n".join(f"{path}:{blob}" for path, blob in entries).encode("utf-8")
    ).hexdigest()[:16]
    return digest


def resolve_commit_sha(repo_root: Path, ref: str = "origin/main") -> str:
    for candidate in (ref, "HEAD"):
        res = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "--verify", "--quiet", f"{candidate}^{{commit}}"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if res.returncode == 0 and len(res.stdout.strip()) == 40:
            return res.stdout.strip()
    raise RuntimeError(f"无法解析有效 Git 提交：{ref}")


def read_remote_installer_state(
    ssh_host: str,
    remote_dir: str = DEFAULT_REMOTE_DIR,
    timeout: int = 20,
) -> dict[str, Any]:
    """Read remote manifest.json and existing installer file sizes via SSH."""
    probe_py = (
        "import json, sys; from pathlib import Path; "
        "d = Path(sys.argv[1]); "
        "out = {'exists': d.is_dir(), 'manifest': None, 'files': {}}; "
        "m = d / 'manifest.json'; "
        "\n"
        "if d.is_dir():\n"
        "    for f in d.iterdir():\n"
        "        if f.is_file():\n"
        "            out['files'][f.name] = f.stat().st_size\n"
        "    if m.is_file():\n"
        "        try:\n"
        "            out['manifest'] = json.loads(m.read_text(encoding='utf-8'))\n"
        "        except Exception:\n"
        "            out['manifest'] = None\n"
        "print(json.dumps(out, ensure_ascii=False))\n"
    )
    remote_cmd = f"sudo -n python3 -c {shlex.quote(probe_py)} {shlex.quote(remote_dir)}"
    res = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", ssh_host, remote_cmd],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if res.returncode != 0:
        detail = (res.stderr or res.stdout or "").strip()[:300]
        return {
            "ok": False,
            "exists": False,
            "manifest": None,
            "files": {},
            "error": f"读取远端安装包状态失败：{detail}",
        }
    try:
        parsed = json.loads(res.stdout.strip() or "{}")
    except json.JSONDecodeError as exc:
        return {
            "ok": False,
            "exists": False,
            "manifest": None,
            "files": {},
            "error": f"解析远端安装包状态失败：{exc}",
        }
    return {
        "ok": True,
        "exists": bool(parsed.get("exists")),
        "manifest": parsed.get("manifest") if isinstance(parsed.get("manifest"), dict) else None,
        "files": parsed.get("files") if isinstance(parsed.get("files"), dict) else {},
    }


def needs_installer_sync(
    expected_hash: str,
    remote_state: dict[str, Any],
    required_platforms: tuple[str, ...] = tuple(EXPECTED_PLATFORMS.keys()),
) -> tuple[bool, str, list[str]]:
    """Determine whether remote server installers need rebuild/sync."""
    if not remote_state.get("ok"):
        return True, "remote_probe_failed", list(required_platforms)
    manifest = remote_state.get("manifest")
    files = remote_state.get("files") or {}
    if not isinstance(manifest, dict):
        return True, "remote_manifest_missing", list(required_platforms)
    installers = manifest.get("installers") if isinstance(manifest.get("installers"), dict) else {}
    missing: list[str] = []
    for plat in required_platforms:
        item = installers.get(plat)
        fname = (item.get("filename") if isinstance(item, dict) else None) or EXPECTED_PLATFORMS.get(plat)
        if not isinstance(item, dict) or not fname or int(files.get(fname, 0) or 0) <= 0:
            missing.append(plat)
    remote_hash = str(manifest.get("source_hash") or "").strip()
    if remote_hash != expected_hash:
        return True, "source_hash_changed" if remote_hash else "remote_source_hash_missing", missing
    if missing:
        return True, "missing_platform_files", missing
    return False, "up_to_date", []


def fetch_release_manifest(
    gh_repo: str = DEFAULT_GH_REPO,
    release_tag: str = DEFAULT_RELEASE_TAG,
    timeout: int = 30,
) -> dict[str, Any] | None:
    """Download manifest.json from the rolling GitHub Release."""
    res = subprocess.run(
        [
            "gh", "release", "download", release_tag,
            "-R", gh_repo,
            "-p", "manifest.json",
            "-O", "-",
        ],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if res.returncode != 0 or not res.stdout.strip():
        return None
    try:
        parsed = json.loads(res.stdout)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        return None


def find_matching_workflow_run(
    gh_repo: str = DEFAULT_GH_REPO,
    workflow_file: str = DEFAULT_WORKFLOW_FILE,
    commit: str = "",
    timeout: int = 25,
) -> dict[str, Any] | None:
    """Find latest GitHub Actions run for the given workflow and commit."""
    cmd = [
        "gh", "run", "list",
        "-R", gh_repo,
        "--workflow", workflow_file,
        "--limit", "5",
        "--json", "databaseId,status,conclusion,url,headSha,createdAt,event",
    ]
    if commit:
        cmd.extend(["--commit", commit])
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if res.returncode != 0 or not res.stdout.strip():
        return None
    try:
        runs = json.loads(res.stdout)
    except json.JSONDecodeError:
        return None
    if not isinstance(runs, list) or not runs:
        return None
    # Prefer active run or most recent successful run
    for r in runs:
        if isinstance(r, dict) and r.get("status") in ("queued", "in_progress", "waiting", "pending"):
            return r
    for r in runs:
        if isinstance(r, dict) and r.get("status") == "completed" and r.get("conclusion") == "success":
            return r
    return runs[0] if isinstance(runs[0], dict) else None


def get_workflow_run(
    gh_repo: str,
    run_id: int | str,
    timeout: int = 20,
) -> dict[str, Any] | None:
    res = subprocess.run(
        [
            "gh", "run", "view", str(run_id),
            "-R", gh_repo,
            "--json", "databaseId,status,conclusion,url,headSha,createdAt,updatedAt",
        ],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if res.returncode != 0 or not res.stdout.strip():
        return None
    try:
        parsed = json.loads(res.stdout)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        return None


def trigger_workflow_build(
    gh_repo: str = DEFAULT_GH_REPO,
    workflow_file: str = DEFAULT_WORKFLOW_FILE,
    ref: str = "main",
    release_tag: str = DEFAULT_RELEASE_TAG,
    timeout: int = 30,
) -> dict[str, Any]:
    res = subprocess.run(
        [
            "gh", "workflow", "run", workflow_file,
            "-R", gh_repo,
            "--ref", ref,
            "-f", f"release_tag={release_tag}",
        ],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if res.returncode != 0:
        detail = (res.stderr or res.stdout or "").strip()[:300]
        return {"ok": False, "error": f"触发 GitHub Actions 打包失败：{detail}"}
    return {"ok": True, "triggered": True, "ref": ref, "workflow": workflow_file, "releaseTag": release_tag}


def download_and_verify_installers(
    dest_dir: Path,
    *,
    expected_hash: str,
    gh_repo: str = DEFAULT_GH_REPO,
    release_tag: str = DEFAULT_RELEASE_TAG,
    run_id: int | str | None = None,
    timeout: int = 300,
) -> dict[str, Any]:
    """Download manifest + installer binaries from GitHub Release (fallback to Actions Artifact) and verify SHA-256."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    source = "github_release"
    dl = subprocess.run(
        [
            "gh", "release", "download", release_tag,
            "-R", gh_repo,
            "-D", str(dest_dir),
            "--clobber",
        ],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    manifest_path = dest_dir / "manifest.json"
    if dl.returncode != 0 or not manifest_path.is_file():
        if run_id:
            source = "github_artifact"
            dl_art = subprocess.run(
                [
                    "gh", "run", "download", str(run_id),
                    "-R", gh_repo,
                    "-n", "acquisition-agent-installers-bundle",
                    "-D", str(dest_dir),
                ],
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            if dl_art.returncode != 0 or not manifest_path.is_file():
                detail = (dl_art.stderr or dl_art.stdout or dl.stderr or "").strip()[:300]
                return {"ok": False, "error": f"下载云端构建产物失败：{detail}"}
        else:
            detail = (dl.stderr or dl.stdout or "").strip()[:300]
            return {"ok": False, "error": f"下载 Release 资产失败：{detail}"}

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return {"ok": False, "error": f"解析构建 manifest.json 失败：{exc}"}

    built_hash = str(manifest.get("source_hash") or "").strip()
    if expected_hash and built_hash and built_hash != expected_hash:
        return {
            "ok": False,
            "error": f"云端产物指纹不匹配（期望 {expected_hash}，实际 {built_hash}）",
            "actualSourceHash": built_hash,
        }

    installers = manifest.get("installers") if isinstance(manifest.get("installers"), dict) else {}
    verified_files: list[Path] = [manifest_path]
    verified_platforms: list[str] = []
    for os_key, meta in installers.items():
        if not isinstance(meta, dict):
            continue
        fname = str(meta.get("filename") or "").strip()
        if not fname:
            continue
        fpath = dest_dir / fname
        if not fpath.is_file():
            return {"ok": False, "error": f"产物缺失文件：{fname}"}
        actual_size = fpath.stat().st_size
        exp_size = meta.get("size_bytes")
        if exp_size is not None and int(exp_size) != actual_size:
            return {"ok": False, "error": f"文件大小校验失败：{fname}（期望 {exp_size}，实际 {actual_size}）"}
        exp_sha = str(meta.get("sha256") or "").strip().lower()
        if exp_sha:
            actual_sha = _file_sha256(fpath).lower()
            if actual_sha != exp_sha:
                return {"ok": False, "error": f"文件 SHA-256 校验失败：{fname}"}
        verified_files.append(fpath)
        verified_platforms.append(os_key)

    if not verified_platforms:
        return {"ok": False, "error": "manifest.json 未包含任何有效安装包"}

    missing_platforms = [p for p in EXPECTED_PLATFORMS if p not in verified_platforms]
    return {
        "ok": True,
        "source": source,
        "manifest": manifest,
        "files": verified_files,
        "platforms": verified_platforms,
        "missingPlatforms": missing_platforms,
    }


def upload_installers_atomic(
    files: list[Path],
    *,
    ssh_host: str = DEFAULT_SSH_HOST,
    remote_dir: str = DEFAULT_REMOTE_DIR,
    remote_owner: str = DEFAULT_REMOTE_OWNER,
    timeout: int = 300,
) -> dict[str, Any]:
    """Upload verified installers to a temp remote staging dir, then atomically swap into remote_dir."""
    stage_dir = f"/tmp/agent-installers-sync-{os.getpid()}-{int(time.time())}"
    mk = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", ssh_host, f"mkdir -p {shlex.quote(stage_dir)}"],
        capture_output=True,
        text=True,
        timeout=20,
    )
    if mk.returncode != 0:
        detail = (mk.stderr or mk.stdout or "").strip()[:300]
        return {"ok": False, "error": f"创建远端临时目录失败：{detail}"}

    try:
        scp_cmd = [
            "scp",
            "-o", "BatchMode=yes",
            "-o", "ConnectTimeout=10",
            *[str(p) for p in files],
            f"{ssh_host}:{stage_dir}/",
        ]
        scp_res = subprocess.run(scp_cmd, capture_output=True, text=True, timeout=timeout)
        if scp_res.returncode != 0:
            detail = (scp_res.stderr or scp_res.stdout or "").strip()[:300]
            return {"ok": False, "error": f"SCP 上传安装包失败：{detail}"}

        # Atomic-ish staging copy: install binaries first, manifest.json last so API sees consistent metadata
        non_manifest = [p.name for p in files if p.name != "manifest.json"]
        install_cmds = [
            f"sudo -n mkdir -p {shlex.quote(remote_dir)}",
        ]
        for name in non_manifest:
            src = shlex.quote(f"{stage_dir}/{name}")
            dst = shlex.quote(f"{remote_dir}/{name}")
            tmp_dst = shlex.quote(f"{remote_dir}/.{name}.tmp.{os.getpid()}")
            install_cmds.append(f"sudo -n cp -f {src} {tmp_dst} && sudo -n mv -f {tmp_dst} {dst}")
        if any(p.name == "manifest.json" for p in files):
            src_m = shlex.quote(f"{stage_dir}/manifest.json")
            dst_m = shlex.quote(f"{remote_dir}/manifest.json")
            tmp_m = shlex.quote(f"{remote_dir}/.manifest.json.tmp.{os.getpid()}")
            install_cmds.append(f"sudo -n cp -f {src_m} {tmp_m} && sudo -n mv -f {tmp_m} {dst_m}")
        install_cmds.append(f"sudo -n chown -R {shlex.quote(remote_owner)} {shlex.quote(remote_dir)}")
        install_cmds.append(f"sudo -n chmod 0755 {shlex.quote(remote_dir)}")
        install_cmds.append(f"sudo -n chmod 0644 {shlex.quote(remote_dir)}/*")
        remote_script = " && ".join(install_cmds)

        inst_res = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", ssh_host, remote_script],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if inst_res.returncode != 0:
            detail = (inst_res.stderr or inst_res.stdout or "").strip()[:300]
            return {"ok": False, "error": f"远端原子落盘安装包失败：{detail}"}
        return {"ok": True, "remoteDir": remote_dir, "uploadedCount": len(files)}
    finally:
        subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", ssh_host, f"rm -rf {shlex.quote(stage_dir)}"],
            capture_output=True,
            text=True,
            timeout=15,
        )


def prepare_sync(
    *,
    repo_root: Path,
    commit: str,
    branch: str = "main",
    ssh_host: str = DEFAULT_SSH_HOST,
    remote_dir: str = DEFAULT_REMOTE_DIR,
    gh_repo: str = DEFAULT_GH_REPO,
    workflow_file: str = DEFAULT_WORKFLOW_FILE,
    release_tag: str = DEFAULT_RELEASE_TAG,
    force: bool = False,
    required_platforms: tuple[str, ...] = tuple(EXPECTED_PLATFORMS.keys()),
) -> dict[str, Any]:
    """Phase 1 (fast, non-blocking): check diff against remote server and ensure a cloud build exists if needed."""
    started = time.monotonic()
    expected_hash = compute_source_hash(repo_root, commit)
    remote_state = read_remote_installer_state(ssh_host, remote_dir)
    need, reason, missing = needs_installer_sync(expected_hash, remote_state, required_platforms)
    if force:
        need = True
        reason = "forced"

    base: dict[str, Any] = {
        "ok": True,
        "commit": commit,
        "sourceHash": expected_hash,
        "remoteSourceHash": (remote_state.get("manifest") or {}).get("source_hash"),
        "reason": reason,
        "missingPlatforms": missing,
        "durationMs": int((time.monotonic() - started) * 1000),
    }
    if not need:
        return {**base, "needsSync": False, "status": "up_to_date"}

    # Check if rolling Release already has the matching source_hash & all required platforms
    rel_manifest = fetch_release_manifest(gh_repo, release_tag)
    if rel_manifest and str(rel_manifest.get("source_hash") or "").strip() == expected_hash:
        rel_inst = rel_manifest.get("installers") if isinstance(rel_manifest.get("installers"), dict) else {}
        if all(p in rel_inst for p in required_platforms):
            return {
                **base,
                "needsSync": True,
                "status": "release_ready",
                "durationMs": int((time.monotonic() - started) * 1000),
            }

    # Check if GitHub Actions already has a run for this commit
    existing_run = find_matching_workflow_run(gh_repo, workflow_file, commit)
    if existing_run:
        r_status = str(existing_run.get("status") or "")
        r_concl = str(existing_run.get("conclusion") or "")
        if r_status in ("queued", "in_progress", "waiting", "pending"):
            return {
                **base,
                "needsSync": True,
                "status": "build_in_progress",
                "runId": existing_run.get("databaseId"),
                "runUrl": existing_run.get("url"),
                "durationMs": int((time.monotonic() - started) * 1000),
            }
        if r_status == "completed" and r_concl == "success":
            return {
                **base,
                "needsSync": True,
                "status": "release_ready",
                "runId": existing_run.get("databaseId"),
                "runUrl": existing_run.get("url"),
                "durationMs": int((time.monotonic() - started) * 1000),
            }

    trig = trigger_workflow_build(gh_repo, workflow_file, ref=branch, release_tag=release_tag)
    if not trig.get("ok"):
        return {
            **base,
            "ok": False,
            "needsSync": True,
            "status": "trigger_failed",
            "error": trig.get("error"),
            "durationMs": int((time.monotonic() - started) * 1000),
        }
    return {
        **base,
        "needsSync": True,
        "status": "triggered",
        "durationMs": int((time.monotonic() - started) * 1000),
    }


def complete_sync(
    *,
    expected_hash: str,
    commit: str,
    run_id: int | str | None = None,
    ssh_host: str = DEFAULT_SSH_HOST,
    remote_dir: str = DEFAULT_REMOTE_DIR,
    remote_owner: str = DEFAULT_REMOTE_OWNER,
    gh_repo: str = DEFAULT_GH_REPO,
    workflow_file: str = DEFAULT_WORKFLOW_FILE,
    release_tag: str = DEFAULT_RELEASE_TAG,
    wait_timeout_sec: int = 480,
    poll_interval_sec: int = 10,
) -> dict[str, Any]:
    """Phase 2: wait for cloud build (if running), verify SHA-256, and atomically upload to remote server."""
    started = time.monotonic()
    deadline = started + max(0, int(wait_timeout_sec))
    active_run_id = run_id
    run_url = ""
    ready_to_download = False

    while True:
        # 1. Fast path: Release already updated with matching source_hash
        rel_manifest = fetch_release_manifest(gh_repo, release_tag)
        if rel_manifest and str(rel_manifest.get("source_hash") or "").strip() == expected_hash:
            ready_to_download = True
            break

        # 2. Check workflow run status
        run_info = (
            get_workflow_run(gh_repo, active_run_id)
            if active_run_id
            else find_matching_workflow_run(gh_repo, workflow_file, commit)
        )
        if run_info:
            active_run_id = run_info.get("databaseId") or active_run_id
            run_url = str(run_info.get("url") or run_url)
            st = str(run_info.get("status") or "")
            concl = str(run_info.get("conclusion") or "")
            if st == "completed":
                if concl == "success":
                    ready_to_download = True
                    break
                return {
                    "ok": False,
                    "status": "build_failed",
                    "sourceHash": expected_hash,
                    "runId": active_run_id,
                    "runUrl": run_url,
                    "conclusion": concl,
                    "error": f"GitHub Actions 云端打包未成功（conclusion={concl}）",
                    "durationMs": int((time.monotonic() - started) * 1000),
                }

        if time.monotonic() >= deadline:
            return {
                "ok": False,
                "status": "building_async",
                "sourceHash": expected_hash,
                "runId": active_run_id,
                "runUrl": run_url,
                "message": "云端三端打包仍在进行中，未阻塞主服务上线；构建完成后可单独执行 scripts/sync_agent_installers.py 同步。",
                "durationMs": int((time.monotonic() - started) * 1000),
            }
        time.sleep(max(1, int(poll_interval_sec)))

    if not ready_to_download:
        return {
            "ok": False,
            "status": "not_ready",
            "sourceHash": expected_hash,
            "runId": active_run_id,
            "runUrl": run_url,
            "durationMs": int((time.monotonic() - started) * 1000),
        }

    with tempfile.TemporaryDirectory(prefix="acq-installer-sync-") as tmp_root:
        dl = download_and_verify_installers(
            Path(tmp_root),
            expected_hash=expected_hash,
            gh_repo=gh_repo,
            release_tag=release_tag,
            run_id=active_run_id,
        )
        if not dl.get("ok"):
            return {
                "ok": False,
                "status": "download_failed",
                "sourceHash": expected_hash,
                "runId": active_run_id,
                "runUrl": run_url,
                "error": dl.get("error"),
                "durationMs": int((time.monotonic() - started) * 1000),
            }

        up = upload_installers_atomic(
            dl["files"],
            ssh_host=ssh_host,
            remote_dir=remote_dir,
            remote_owner=remote_owner,
        )
        if not up.get("ok"):
            return {
                "ok": False,
                "status": "upload_failed",
                "sourceHash": expected_hash,
                "runId": active_run_id,
                "runUrl": run_url,
                "error": up.get("error"),
                "durationMs": int((time.monotonic() - started) * 1000),
            }

        return {
            "ok": True,
            "status": "synced",
            "source": dl.get("source"),
            "sourceHash": expected_hash,
            "commit": commit,
            "runId": active_run_id,
            "runUrl": run_url,
            "platforms": dl.get("platforms") or [],
            "missingPlatforms": dl.get("missingPlatforms") or [],
            "remoteDir": remote_dir,
            "durationMs": int((time.monotonic() - started) * 1000),
        }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="获客空间本机执行端安装包自动检测、云端打包触发与原子同步工具")
    parser.add_argument("--phase", choices=("check", "prepare", "complete", "full"), default="full")
    parser.add_argument("--repo-root", default=str(Path(__file__).resolve().parent.parent))
    parser.add_argument("--ref", default="origin/main")
    parser.add_argument("--commit", default="")
    parser.add_argument("--branch", default="main")
    parser.add_argument("--ssh-host", default=DEFAULT_SSH_HOST)
    parser.add_argument("--remote-dir", default=DEFAULT_REMOTE_DIR)
    parser.add_argument("--remote-owner", default=DEFAULT_REMOTE_OWNER)
    parser.add_argument("--gh-repo", default=DEFAULT_GH_REPO)
    parser.add_argument("--workflow", default=DEFAULT_WORKFLOW_FILE)
    parser.add_argument("--release-tag", default=DEFAULT_RELEASE_TAG)
    parser.add_argument("--wait-timeout", type=int, default=480)
    parser.add_argument("--poll-interval", type=int, default=10)
    parser.add_argument("--run-id", default="")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args(argv)

    repo_root = Path(args.repo_root).expanduser().resolve()
    commit = args.commit.strip() or resolve_commit_sha(repo_root, args.ref)

    if args.phase == "check":
        expected_hash = compute_source_hash(repo_root, commit)
        remote_state = read_remote_installer_state(args.ssh_host, args.remote_dir)
        need, reason, missing = needs_installer_sync(expected_hash, remote_state)
        result = {
            "ok": True,
            "commit": commit,
            "sourceHash": expected_hash,
            "remoteSourceHash": (remote_state.get("manifest") or {}).get("source_hash"),
            "needsSync": need,
            "reason": reason,
            "missingPlatforms": missing,
            "remoteFiles": remote_state.get("files") or {},
        }
    elif args.phase == "prepare":
        result = prepare_sync(
            repo_root=repo_root,
            commit=commit,
            branch=args.branch,
            ssh_host=args.ssh_host,
            remote_dir=args.remote_dir,
            gh_repo=args.gh_repo,
            workflow_file=args.workflow,
            release_tag=args.release_tag,
            force=args.force,
        )
    elif args.phase == "complete":
        expected_hash = compute_source_hash(repo_root, commit)
        result = complete_sync(
            expected_hash=expected_hash,
            commit=commit,
            run_id=args.run_id or None,
            ssh_host=args.ssh_host,
            remote_dir=args.remote_dir,
            remote_owner=args.remote_owner,
            gh_repo=args.gh_repo,
            workflow_file=args.workflow,
            release_tag=args.release_tag,
            wait_timeout_sec=args.wait_timeout,
            poll_interval_sec=args.poll_interval,
        )
    else:
        prep = prepare_sync(
            repo_root=repo_root,
            commit=commit,
            branch=args.branch,
            ssh_host=args.ssh_host,
            remote_dir=args.remote_dir,
            gh_repo=args.gh_repo,
            workflow_file=args.workflow,
            release_tag=args.release_tag,
            force=args.force,
        )
        if not prep.get("needsSync"):
            result = prep
        elif not prep.get("ok"):
            result = prep
        else:
            comp = complete_sync(
                expected_hash=prep["sourceHash"],
                commit=commit,
                run_id=prep.get("runId") or args.run_id or None,
                ssh_host=args.ssh_host,
                remote_dir=args.remote_dir,
                remote_owner=args.remote_owner,
                gh_repo=args.gh_repo,
                workflow_file=args.workflow,
                release_tag=args.release_tag,
                wait_timeout_sec=args.wait_timeout,
                poll_interval_sec=args.poll_interval,
            )
            result = {**comp, "prepareStatus": prep.get("status"), "reason": prep.get("reason")}

    if args.as_json:
        print(json.dumps(result, ensure_ascii=False))
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
