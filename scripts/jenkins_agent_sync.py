#!/usr/bin/env python3
"""Server-side Jenkins Agent sync: GitHub Actions -> Tencent COS -> local manifest refresh -> online node hot-upgrade.

Never downloads large .pkg/.exe binaries to the server disk:
1. Computes deterministic 16-char source_hash across tracked executor/packaging paths at the target commit.
2. Checks whether Tencent COS already holds matching manifest.json and valid installer objects (HEAD check).
3. If missing or forced, queries/triggers GitHub Actions via https://api.github.com (with retries) and waits for success.
4. Pulls ONLY the tiny manifest.json from Tencent COS, HEAD-verifies all installers on COS, removes stale local binaries,
   and atomically writes manifest.json + workshop_cos_manifest.json.
5. Optionally calls the local backend API to trigger internal_self_upgrade for currently online vcat_agent nodes.
6. Emits `AGENT_SYNC_OK <commit>` on verified completion.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import hmac
import http.client
import http.cookiejar
import json
import os
from pathlib import Path
import pwd
import grp
import re
import subprocess
import sys
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlparse
import urllib.request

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
DEFAULT_BUCKET = "huokekongjian-lite-1303033034"
DEFAULT_REGION = "ap-beijing"


def log(msg: str) -> None:
    ts = datetime.now(timezone.utc).strftime("%H:%M:%S")
    print(f"[{ts}] {msg}", flush=True)


def parse_env_or_systemd_file(path: Path, _seen: set[Path] | None = None) -> dict[str, str]:
    """Parse KEY=VALUE .env files or systemd drop-in files with Environment= / EnvironmentFile= lines."""
    out: dict[str, str] = {}
    if not path or not path.is_file():
        return out
    seen = set(_seen or set())
    resolved = path.resolve()
    if resolved in seen:
        return out
    seen.add(resolved)
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("["):
            continue
        if line.startswith("EnvironmentFile="):
            ref = line[len("EnvironmentFile="):].strip().lstrip("-").strip().strip('"').strip("'")
            if ref:
                out.update(parse_env_or_systemd_file(Path(ref), seen))
            continue
        if line.startswith("Environment="):
            rest = line[len("Environment="):].strip()
            if len(rest) >= 2 and rest[0] == rest[-1] and rest[0] in ("'", '"'):
                rest = rest[1:-1]
            if "=" in rest:
                k, v = rest.split("=", 1)
                out[k.strip()] = v.strip().strip('"').strip("'")
            continue
        if "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def compute_source_hash(repo_dir: Path, commit: str) -> str:
    """Compute deterministic 16-char SHA-256 fingerprint matching build-agent-installers.yml."""
    res = subprocess.run(
        ["git", "-c", "safe.directory=*", "-C", str(repo_dir), "ls-tree", "-r", commit, "--", *TRACKED_INSTALLER_PATHS],
        capture_output=True,
        text=True,
        timeout=20,
    )
    if res.returncode != 0:
        detail = (res.stderr or res.stdout or "").strip()[:240]
        raise RuntimeError(f"无法读取提交 {commit} 的 executor 源码树：{detail}")
    entries: list[tuple[str, str]] = []
    for line in res.stdout.splitlines():
        if not line.strip():
            continue
        meta, rel_path = line.split("\t", 1)
        parts = meta.split()
        if len(parts) >= 3 and parts[1] == "blob":
            entries.append((rel_path, parts[2]))
    if not entries:
        raise RuntimeError(f"提交 {commit} 中未找到客户端打包源码")
    entries.sort(key=lambda item: item[0])
    return hashlib.sha256("\n".join(f"{p}:{b}" for p, b in entries).encode("utf-8")).hexdigest()[:16]


class MinimalCosClient:
    """Zero-dependency Tencent COS V5 reader (GET small manifest / HEAD binary verification)."""

    def __init__(self, *, bucket: str, region: str, secret_id: str, secret_key: str, endpoint: str = "") -> None:
        self.bucket = bucket.strip()
        self.region = region.strip() or DEFAULT_REGION
        self.secret_id = secret_id.strip()
        self.secret_key = secret_key.strip()
        ep = endpoint.strip().rstrip("/") or f"https://{self.bucket}.cos.{self.region}.myqcloud.com"
        if "://" not in ep:
            ep = f"https://{ep}"
        parsed = urlparse(ep)
        self.scheme = parsed.scheme or "https"
        self.host = parsed.netloc
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def presign_url(self, method: str, object_key: str, *, expires_in: int = 180) -> str:
        uri = "/" + quote(object_key.lstrip("/"), safe="/")
        now_ts = int(time.time())
        kt = f"{now_ts - 60};{now_ts + max(60, int(expires_in))}"
        sign_key = hmac.new(self.secret_key.encode("utf-8"), kt.encode("utf-8"), hashlib.sha1).hexdigest()
        http_hdrs = f"host={quote(self.host, safe='')}"
        http_str = f"{method.lower()}\n{uri}\n\n{http_hdrs}\n"
        sts = f"sha1\n{kt}\n{hashlib.sha1(http_str.encode('utf-8')).hexdigest()}\n"
        sig = hmac.new(sign_key.encode("utf-8"), sts.encode("utf-8"), hashlib.sha1).hexdigest()
        qs = (
            f"q-sign-algorithm=sha1"
            f"&q-ak={quote(self.secret_id, safe='')}"
            f"&q-sign-time={quote(kt, safe='')}"
            f"&q-key-time={quote(kt, safe='')}"
            f"&q-header-list=host"
            f"&q-url-param-list="
            f"&q-signature={sig}"
        )
        return f"{self.scheme}://{self.host}{uri}?{qs}"

    def head_object(self, object_key: str, *, timeout: int = 15) -> dict[str, Any] | None:
        url = self.presign_url("HEAD", object_key)
        req = urllib.request.Request(url, method="HEAD")
        try:
            with self._opener.open(req, timeout=timeout) as resp:
                return {
                    "exists": True,
                    "object_key": object_key.lstrip("/"),
                    "size_bytes": int(resp.headers.get("Content-Length") or 0),
                    "etag": (resp.headers.get("ETag") or "").strip('"'),
                }
        except HTTPError as exc:
            if exc.code == 404:
                return None
            raise RuntimeError(f"COS HEAD {object_key} 失败 (HTTP {exc.code})") from exc

    def get_json(self, object_key: str, *, timeout: int = 20) -> dict[str, Any] | None:
        url = self.presign_url("GET", object_key)
        req = urllib.request.Request(url, method="GET")
        try:
            with self._opener.open(req, timeout=timeout) as resp:
                raw = resp.read(2 * 1024 * 1024)
        except HTTPError as exc:
            if exc.code == 404:
                return None
            raise RuntimeError(f"COS GET {object_key} 失败 (HTTP {exc.code})") from exc
        data = json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) else None


def resolve_cos_client(
    cos_env_file: Path | None,
    *,
    bucket_override: str = "",
    region_override: str = "",
    endpoint_override: str = "",
) -> MinimalCosClient:
    env_map: dict[str, str] = dict(os.environ)
    if cos_env_file and cos_env_file.is_file():
        env_map.update(parse_env_or_systemd_file(cos_env_file))
    dedicated_bucket = (
        bucket_override
        or env_map.get("AGENT_COS_BUCKET")
        or env_map.get("ACQ_AGENT_COS_BUCKET")
        or ""
    ).strip()
    bucket = (
        dedicated_bucket
        or env_map.get("WORKSHOP_OSS_BUCKET")
        or env_map.get("ACQ_COS_BUCKET")
        or env_map.get("COS_BUCKET")
        or DEFAULT_BUCKET
    ).strip()
    region = (
        region_override
        or env_map.get("AGENT_COS_REGION")
        or env_map.get("ACQ_AGENT_COS_REGION")
        or env_map.get("WORKSHOP_OSS_REGION")
        or env_map.get("ACQ_COS_REGION")
        or env_map.get("COS_REGION")
        or DEFAULT_REGION
    ).strip()
    endpoint = (
        endpoint_override
        or env_map.get("AGENT_COS_ENDPOINT")
        or env_map.get("ACQ_AGENT_COS_ENDPOINT")
        or (
            ""
            if dedicated_bucket
            else (
                env_map.get("WORKSHOP_OSS_ENDPOINT")
                or env_map.get("ACQ_COS_ENDPOINT")
                or env_map.get("COS_ENDPOINT")
                or ""
            )
        )
    ).strip()
    secret_id = (
        env_map.get("AGENT_COS_SECRET_ID")
        or env_map.get("ACQ_AGENT_COS_SECRET_ID")
        or env_map.get("WORKSHOP_OSS_ACCESS_KEY")
        or env_map.get("ACQ_COS_SECRET_ID")
        or env_map.get("COS_SECRET_ID")
        or ""
    ).strip()
    secret_key = (
        env_map.get("AGENT_COS_SECRET_KEY")
        or env_map.get("ACQ_AGENT_COS_SECRET_KEY")
        or env_map.get("WORKSHOP_OSS_SECRET_KEY")
        or env_map.get("ACQ_COS_SECRET_KEY")
        or env_map.get("COS_SECRET_KEY")
        or ""
    ).strip()
    if not secret_id or not secret_key:
        raise RuntimeError("缺少腾讯云 COS 凭据（检查 45-cos.conf 或 COS_SECRET_ID/COS_SECRET_KEY）")
    return MinimalCosClient(bucket=bucket, region=region, secret_id=secret_id, secret_key=secret_key, endpoint=endpoint)


def resolve_github_token(token_file: Path | None) -> str:
    for env_key in ("GITHUB_ACTIONS_TOKEN", "GH_TOKEN", "GITHUB_TOKEN"):
        val = (os.environ.get(env_key) or "").strip()
        if val:
            return val
    candidates: list[Path] = []
    if token_file:
        candidates.append(token_file)
    candidates.extend([
        Path("/etc/acquisition-jenkins/github-actions.token"),
        Path("/etc/acquisition-jenkins/github-promote.token"),
    ])
    for cand in candidates:
        if cand.is_file():
            raw = cand.read_text(encoding="utf-8").strip()
            if raw:
                return raw
    return ""


def github_api_request(
    method: str,
    path: str,
    *,
    token: str = "",
    payload: dict[str, Any] | None = None,
    timeout: int = 15,
    max_retries: int = 5,
) -> tuple[int, Any]:
    url = f"https://api.github.com{path}"
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "acquisition-space-jenkins-agent-sync",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    body = None
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    last_err: Exception | None = None
    for attempt in range(1, max(1, max_retries) + 1):
        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        try:
            with opener.open(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace").strip()
                return resp.status, (json.loads(raw) if raw else {})
        except HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")[:300]
            if exc.code in (429, 500, 502, 503, 504) and attempt < max_retries:
                time.sleep(min(15, attempt * 2))
                last_err = RuntimeError(f"GitHub API HTTP {exc.code}: {err_body}")
                continue
            raise RuntimeError(f"GitHub API {method} {path} 失败 (HTTP {exc.code}): {err_body}") from exc
        except (URLError, TimeoutError, OSError) as exc:
            last_err = exc
            if attempt < max_retries:
                time.sleep(min(15, attempt * 2))
                continue
            raise RuntimeError(f"GitHub API {method} {path} 网络异常: {exc}") from exc
    raise RuntimeError(f"GitHub API {method} {path} 失败: {last_err}")


def verify_cos_manifest(
    cos: MinimalCosClient,
    *,
    cos_prefix: str,
    expected_source_hash: str,
) -> dict[str, Any] | None:
    prefix = cos_prefix.strip("/")
    manifest = cos.get_json(f"{prefix}/manifest.json")
    if not manifest:
        return None
    remote_hash = str(manifest.get("source_hash") or "").strip()
    if expected_source_hash and remote_hash != expected_source_hash:
        return None
    installers = manifest.get("installers")
    if not isinstance(installers, dict):
        return None
    verified_items: dict[str, Any] = {}
    for os_key, default_fname in EXPECTED_PLATFORMS.items():
        item = installers.get(os_key)
        if not isinstance(item, dict):
            return None
        fname = str(item.get("filename") or default_fname)
        obj_key = str(item.get("cos_object_key") or f"{prefix}/{fname}").lstrip("/")
        head = cos.head_object(obj_key)
        if not head or int(head.get("size_bytes") or 0) <= 0:
            return None
        expected_size = int(item.get("size_bytes") or 0)
        actual_size = int(head["size_bytes"])
        if expected_size > 0 and actual_size != expected_size:
            return None
        verified_items[os_key] = {
            **item,
            "os_key": os_key,
            "filename": fname,
            "version": str(item.get("version") or manifest.get("version") or ""),
            "size_bytes": actual_size,
            "sha256": str(item.get("sha256") or ""),
            "cos_object_key": obj_key,
            "storage_mode": "oss",
        }
    return {
        **manifest,
        "storage_mode": "oss",
        "cos_prefix": prefix,
        "installers": verified_items,
    }


def find_or_trigger_actions_run(
    *,
    gh_repo: str,
    workflow_file: str,
    branch: str,
    commit: str,
    release_tag: str,
    token: str,
    force_build: bool = False,
    wait_timeout: int = 1080,
    max_cancelled_retries: int = 1,
) -> dict[str, Any]:
    list_path = f"/repos/{gh_repo}/actions/workflows/{workflow_file}/runs?branch={quote(branch, safe='')}&per_page=15"

    def _find_matching_run(*, created_after: str = "", exclude_ids: set[int] | None = None) -> dict[str, Any] | None:
        excluded = exclude_ids or set()
        _, data = github_api_request("GET", list_path, token=token)
        for run in (data.get("workflow_runs") or []):
            if not isinstance(run, dict):
                continue
            if int(run.get("id") or 0) in excluded:
                continue
            if str(run.get("head_sha") or "").strip() != commit:
                continue
            if created_after and str(run.get("created_at") or "") < created_after:
                continue
            status = str(run.get("status") or "")
            conclusion = str(run.get("conclusion") or "")
            if status in ("queued", "in_progress", "waiting", "pending", "requested"):
                return run
            if not force_build and status == "completed" and conclusion == "success":
                return run
        return None

    excluded_run_ids: set[int] = set()
    deadline = time.monotonic() + max(60, int(wait_timeout))
    for attempt in range(max(0, int(max_cancelled_retries)) + 1):
        run = None if (force_build or attempt > 0) else _find_matching_run(exclude_ids=excluded_run_ids)
        if run is None:
            if not token:
                raise RuntimeError("需要触发 GitHub Actions 构建，但服务器未配置 GitHub Token（/etc/acquisition-jenkins/github-actions.token）")
            trigger_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            dispatch_path = f"/repos/{gh_repo}/actions/workflows/{workflow_file}/dispatches"
            dispatch_payload: dict[str, Any] = {"ref": branch}
            if release_tag:
                dispatch_payload["inputs"] = {"release_tag": release_tag}
            log(f"Triggering GitHub Actions {workflow_file} on branch={branch} release_tag={release_tag or 'default'} (attempt {attempt + 1}) ...")
            github_api_request("POST", dispatch_path, token=token, payload=dispatch_payload)
            appear_deadline = min(deadline, time.monotonic() + 90)
            while time.monotonic() < appear_deadline:
                time.sleep(5)
                run = _find_matching_run(created_after=trigger_at, exclude_ids=excluded_run_ids) or _find_matching_run(exclude_ids=excluded_run_ids)
                if run is not None:
                    break
            if run is None:
                raise RuntimeError(f"已触发 GitHub Actions ({workflow_file})，但 90 秒内未检索到 commit {commit[:12]} 的执行记录")

        run_id = int(run["id"])
        excluded_run_ids.add(run_id)
        html_url = str(run.get("html_url") or "")
        log(f"Tracking GitHub Actions run #{run_id} ({run.get('status')}): {html_url}")
        while True:
            _, detail = github_api_request("GET", f"/repos/{gh_repo}/actions/runs/{run_id}", token=token)
            status = str(detail.get("status") or "")
            conclusion = str(detail.get("conclusion") or "")
            if status == "completed":
                if conclusion == "success":
                    log(f"GitHub Actions run #{run_id} succeeded.")
                    return detail
                if conclusion == "cancelled" and attempt < max_cancelled_retries and time.monotonic() < deadline - 60:
                    log(f"WARNING: GitHub Actions run #{run_id} was cancelled; retrying workflow dispatch ...")
                    break
                raise RuntimeError(f"GitHub Actions run #{run_id} 失败 (conclusion={conclusion}): {html_url}")
            if time.monotonic() >= deadline:
                raise RuntimeError(f"等待 GitHub Actions run #{run_id} 超时 ({wait_timeout}s): {html_url}")
            log(f"Waiting for GitHub Actions run #{run_id}: status={status} ...")
            time.sleep(10)

    raise RuntimeError(f"GitHub Actions ({workflow_file}) 多次重试后仍未成功。")


def write_server_cos_manifests(
    data_dir: Path,
    manifest: dict[str, Any],
    *,
    owner: str = "",
    prune_local_binaries: bool = True,
) -> dict[str, Any]:
    """Write ONLY tiny manifest.json & workshop_cos_manifest.json (zero large binaries on server disk)."""
    root = Path(data_dir).resolve() / "agent-installers"
    root.mkdir(parents=True, exist_ok=True)
    now_iso = datetime.now(timezone.utc).isoformat()

    cos_items: dict[str, Any] = {}
    for os_key, item in (manifest.get("installers") or {}).items():
        if not isinstance(item, dict):
            continue
        cos_items[os_key] = {
            "os_key": os_key,
            "filename": str(item.get("filename") or EXPECTED_PLATFORMS.get(os_key, "")),
            "version": str(item.get("version") or manifest.get("version") or ""),
            "size_bytes": int(item.get("size_bytes") or 0),
            "sha256": str(item.get("sha256") or ""),
            "cos_object_key": str(item.get("cos_object_key") or ""),
            "storage_mode": "oss",
            "synced_at": now_iso,
        }

    manifest_path = root / "manifest.json"
    tmp_manifest = root / ".manifest.json.tmp"
    tmp_manifest.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp_manifest, 0o644)
    os.replace(tmp_manifest, manifest_path)

    meta_doc = {
        "updated_at": now_iso,
        "source_hash": str(manifest.get("source_hash") or ""),
        "source_commit": str(manifest.get("source_commit") or ""),
        "cos_bucket": str(manifest.get("cos_bucket") or ""),
        "cos_region": str(manifest.get("cos_region") or ""),
        "cos_prefix": str(manifest.get("cos_prefix") or ""),
        "installers": cos_items,
    }
    meta_path = root / "workshop_cos_manifest.json"
    tmp_meta = root / ".workshop_cos_manifest.json.tmp"
    tmp_meta.write_text(json.dumps(meta_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp_meta, 0o644)
    os.replace(tmp_meta, meta_path)

    pruned: list[str] = []
    if prune_local_binaries:
        for fname in EXPECTED_PLATFORMS.values():
            bin_path = root / fname
            if bin_path.is_file():
                bin_path.unlink()
                pruned.append(fname)

    if owner and ":" in owner and os.geteuid() == 0:
        user_name, group_name = owner.split(":", 1)
        uid = pwd.getpwnam(user_name).pw_uid
        gid = grp.getgrnam(group_name).gr_gid
        for target in (root, manifest_path, meta_path):
            os.chown(target, uid, gid)

    return {
        "manifest_path": str(manifest_path),
        "cos_meta_path": str(meta_path),
        "pruned_local_binaries": pruned,
        "platforms": sorted(cos_items.keys()),
    }


def trigger_online_node_upgrades(
    *,
    server_url: str,
    admin_auth_file: Path | None,
    force_upgrade: bool = False,
    retry_attempts: int = 8,
    retry_delay: float = 2.0,
) -> dict[str, Any]:
    creds = parse_env_or_systemd_file(admin_auth_file) if admin_auth_file else {}
    username = (os.environ.get("ACQ_ADMIN_USERNAME") or creds.get("ADMIN_USERNAME") or "").strip()
    password = (os.environ.get("ACQ_ADMIN_PASSWORD") or creds.get("ADMIN_PASSWORD") or "").strip()
    if not username or not password:
        log("Skipping online node hot-upgrade: admin auth file not configured.")
        return {"skipped": True, "reason": "admin_auth_missing", "upgraded": [], "failed": []}

    base = server_url.rstrip("/")
    parsed_base = urlparse(base)
    is_loopback_http = parsed_base.scheme == "http" and (parsed_base.hostname or "").lower() in {
        "127.0.0.1",
        "localhost",
        "::1",
    }
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPCookieProcessor(jar),
    )

    def _call(method: str, path: str, payload: dict[str, Any] | None = None, timeout: int = 20) -> dict[str, Any]:
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Content-Type": "application/json"} if payload is not None else {}
        req = urllib.request.Request(base + path, data=body, headers=headers, method=method)
        with opener.open(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace") or "{}")

    def _is_transient_local_error(exc: Exception) -> bool:
        if isinstance(exc, HTTPError):
            return exc.code in (502, 503, 504)
        return isinstance(exc, (URLError, ConnectionError, TimeoutError, http.client.HTTPException))

    max_attempts = max(1, int(retry_attempts))
    base_delay = max(0.0, float(retry_delay))

    def _call_with_retry(
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        timeout: int = 20,
    ) -> dict[str, Any]:
        for attempt in range(1, max_attempts + 1):
            try:
                return _call(method, path, payload, timeout=timeout)
            except Exception as exc:
                if not _is_transient_local_error(exc) or attempt >= max_attempts:
                    raise
                delay = min(8.0, base_delay * attempt)
                log(
                    f"Local backend {method} {path} transient failure "
                    f"({attempt}/{max_attempts}): {exc}; retrying in {delay:.1f}s ..."
                )
                if delay > 0:
                    time.sleep(delay)
        raise RuntimeError(f"Unreachable retry state for {method} {path}")

    _call_with_retry("POST", "/api/auth/login", {"username": username, "password": password}, timeout=15)
    if is_loopback_http:
        # When the local backend enables SECURE_COOKIE=1 behind an HTTPS reverse proxy,
        # CookieJar stores the session cookie with secure=True and omits it on loopback
        # http://127.0.0.1 requests. Relax only on verified loopback HTTP.
        for cookie in jar:
            cookie.secure = False
    upgraded: list[dict[str, Any]] = []
    skipped_nodes: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    try:
        nodes_resp = _call_with_retry("GET", "/api/ops/nodes", timeout=15)
        nodes = nodes_resp.get("nodes") or []
        for node in nodes:
            if not isinstance(node, dict):
                continue
            node_id = str(node.get("id") or "")
            node_name = str(node.get("name") or node_id)
            eff_status = str(node.get("effective_status") or node.get("status") or "")
            if eff_status not in ("online", "mcp_error"):
                skipped_nodes.append({"id": node_id, "name": node_name, "reason": f"status={eff_status}"})
                continue
            if not node.get("supports_self_upgrade"):
                skipped_nodes.append({"id": node_id, "name": node_name, "reason": "self_upgrade_unsupported"})
                continue
            if not force_upgrade and not node.get("upgrade_available"):
                skipped_nodes.append({
                    "id": node_id,
                    "name": node_name,
                    "reason": f"up_to_date({node.get('agent_version') or 'unknown'})",
                })
                continue
            try:
                log(f"Triggering remote self-upgrade for online node {node_name} ({node_id}) ...")
                up_res = _call("POST", f"/api/ops/nodes/{node_id}/upgrade", {"restart": True}, timeout=60)
                upgraded.append({
                    "id": node_id,
                    "name": node_name,
                    "mode": up_res.get("mode"),
                    "target_version": up_res.get("target_version"),
                    "message": up_res.get("message"),
                })
                log(f"Node {node_name} upgrade response: mode={up_res.get('mode')} target={up_res.get('target_version')}")
            except Exception as exc:
                failed.append({"id": node_id, "name": node_name, "error": str(exc)[:240]})
                log(f"WARNING: Node {node_name} upgrade failed: {exc}")
    finally:
        try:
            _call("POST", "/api/auth/logout", {}, timeout=5)
        except Exception:
            pass

    return {"skipped": False, "upgraded": upgraded, "skipped_nodes": skipped_nodes, "failed": failed}


def run_agent_sync(
    *,
    commit: str,
    branch: str,
    repo_dir: Path,
    cos_prefix: str,
    data_dir: Path,
    gh_repo: str = DEFAULT_GH_REPO,
    workflow_file: str = DEFAULT_WORKFLOW_FILE,
    release_tag: str = "",
    cos_env_file: Path | None = None,
    cos_bucket: str = "",
    cos_region: str = "",
    cos_endpoint: str = "",
    github_token_file: Path | None = None,
    admin_auth_file: Path | None = None,
    server_url: str = "http://127.0.0.1:8787",
    owner: str = "acquisition-space:acquisition-space",
    wait_timeout: int = 1080,
    force_build: bool = False,
    upgrade_online_nodes: bool = True,
    force_upgrade_nodes: bool = False,
) -> dict[str, Any]:
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError(f"非法 commit SHA：{commit!r}")

    source_hash = compute_source_hash(repo_dir, commit)
    log(f"Resolved commit={commit[:12]} branch={branch} source_hash={source_hash} cos_prefix={cos_prefix}")

    cos = (
        resolve_cos_client(
            cos_env_file,
            bucket_override=cos_bucket,
            region_override=cos_region,
            endpoint_override=cos_endpoint,
        )
        if (cos_bucket or cos_region or cos_endpoint)
        else resolve_cos_client(cos_env_file)
    )
    resolved_bucket = str(getattr(cos, "bucket", "") or cos_bucket or "")
    resolved_region = str(getattr(cos, "region", "") or cos_region or "")
    if resolved_bucket:
        log(f"Target Agent COS bucket={resolved_bucket} region={resolved_region or DEFAULT_REGION}")
    manifest = None if force_build else verify_cos_manifest(cos, cos_prefix=cos_prefix, expected_source_hash=source_hash)
    actions_run_id = None
    if manifest is not None:
        log(f"COS already holds verified installers for source_hash={source_hash}; skipping GitHub Actions.")
    else:
        token = resolve_github_token(github_token_file)
        run_info = find_or_trigger_actions_run(
            gh_repo=gh_repo,
            workflow_file=workflow_file,
            branch=branch,
            commit=commit,
            release_tag=release_tag,
            token=token,
            force_build=force_build,
            wait_timeout=wait_timeout,
        )
        actions_run_id = run_info.get("id")
        # Give COS eventual consistency a short retry window right after Actions completes.
        for _ in range(6):
            manifest = verify_cos_manifest(cos, cos_prefix=cos_prefix, expected_source_hash=source_hash)
            if manifest is not None:
                break
            time.sleep(3)
        if manifest is None:
            raise RuntimeError(
                f"GitHub Actions run #{actions_run_id} 已成功，但 COS ({cos_prefix}/manifest.json) "
                f"仍未找到匹配的 source_hash={source_hash} 或三端安装包对象；请检查 GitHub Secrets (COS_SECRET_ID/COS_SECRET_KEY)。"
            )

    if resolved_bucket and not manifest.get("cos_bucket"):
        manifest = {**manifest, "cos_bucket": resolved_bucket, "cos_region": resolved_region or DEFAULT_REGION}
    write_res = write_server_cos_manifests(data_dir, manifest, owner=owner, prune_local_binaries=True)
    log(
        f"Updated server COS manifests ({', '.join(write_res['platforms'])}), "
        f"pruned local binaries={write_res['pruned_local_binaries']}."
    )

    upgrade_res: dict[str, Any] = {"skipped": True, "reason": "disabled"}
    if upgrade_online_nodes:
        upgrade_res = trigger_online_node_upgrades(
            server_url=server_url,
            admin_auth_file=admin_auth_file,
            force_upgrade=force_upgrade_nodes,
        )

    print(f"AGENT_SYNC_OK {commit}", flush=True)
    return {
        "ok": True,
        "commit": commit,
        "branch": branch,
        "source_hash": source_hash,
        "cos_prefix": cos_prefix,
        "actions_run_id": actions_run_id,
        "manifest": write_res,
        "node_upgrades": upgrade_res,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Jenkins server-side Agent COS manifest sync & online node upgrade.")
    parser.add_argument("--commit", default="")
    parser.add_argument("--socket-stdin", action="store_true", help="Read JSON request payload from stdin (systemd socket mode).")
    parser.add_argument("--branch", default="test")
    parser.add_argument("--repo-dir", required=True)
    parser.add_argument("--cos-prefix", default="workshop-test-agent-installers")
    parser.add_argument("--cos-bucket", default="", help="Optional dedicated COS bucket for Agent installers (overrides COS_BUCKET in cos-env-file).")
    parser.add_argument("--cos-region", default="", help="Optional dedicated COS region for Agent installers.")
    parser.add_argument("--cos-endpoint", default="", help="Optional dedicated COS endpoint for Agent installers.")
    parser.add_argument("--data-dir", default="/data/acquisition-space")
    parser.add_argument("--gh-repo", default=DEFAULT_GH_REPO)
    parser.add_argument("--workflow-file", default=DEFAULT_WORKFLOW_FILE)
    parser.add_argument("--release-tag", default="")
    parser.add_argument("--cos-env-file", default="/etc/systemd/system/acquisition-space.service.d/45-cos.conf")
    parser.add_argument("--github-token-file", default="/etc/acquisition-jenkins/github-actions.token")
    parser.add_argument("--admin-auth-file", default="/etc/acquisition-jenkins/admin-auth.env")
    parser.add_argument("--server-url", default="http://127.0.0.1:8787")
    parser.add_argument("--owner", default="acquisition-space:acquisition-space")
    parser.add_argument("--wait-timeout", type=int, default=1080)
    parser.add_argument("--force-build", action="store_true")
    parser.add_argument("--skip-node-upgrade", action="store_true")
    parser.add_argument("--force-upgrade-nodes", action="store_true")
    args = parser.parse_args(argv)

    commit = args.commit.strip()
    force_build = bool(args.force_build)
    upgrade_online_nodes = not bool(args.skip_node_upgrade)
    force_upgrade_nodes = bool(args.force_upgrade_nodes)
    repo_dir = Path(args.repo_dir)

    if args.socket_stdin:
        raw_in = sys.stdin.read().strip()
        if not raw_in:
            raise SystemExit("Empty socket request payload.")
        if raw_in.startswith("{"):
            req = json.loads(raw_in)
            commit = str(req.get("commit") or commit).strip()
            req_repo = str(req.get("repo_dir") or "").strip()
            if req_repo:
                cand = Path(req_repo).resolve()
                allowed_roots = (
                    Path("/var/lib/acquisition-deploy"),
                    Path("/var/lib/acquisition-jenkins/workspace"),
                )
                if any(cand == root or root in cand.parents for root in allowed_roots) and cand.is_dir():
                    repo_dir = cand
            if "force_build" in req:
                force_build = bool(req["force_build"])
            if "upgrade_online_nodes" in req:
                upgrade_online_nodes = bool(req["upgrade_online_nodes"])
            if "force_upgrade_nodes" in req:
                force_upgrade_nodes = bool(req["force_upgrade_nodes"])
        else:
            commit = raw_in.splitlines()[0].strip()

    if not commit:
        raise SystemExit("--commit is required")

    try:
        run_agent_sync(
            commit=commit,
            branch=args.branch.strip(),
            repo_dir=repo_dir,
            cos_prefix=args.cos_prefix.strip(),
            data_dir=Path(args.data_dir),
            gh_repo=args.gh_repo.strip(),
            workflow_file=args.workflow_file.strip(),
            release_tag=args.release_tag.strip(),
            cos_env_file=Path(args.cos_env_file) if args.cos_env_file else None,
            cos_bucket=args.cos_bucket.strip(),
            cos_region=args.cos_region.strip(),
            cos_endpoint=args.cos_endpoint.strip(),
            github_token_file=Path(args.github_token_file) if args.github_token_file else None,
            admin_auth_file=Path(args.admin_auth_file) if args.admin_auth_file else None,
            server_url=args.server_url.strip(),
            owner=args.owner.strip(),
            wait_timeout=args.wait_timeout,
            force_build=force_build,
            upgrade_online_nodes=upgrade_online_nodes,
            force_upgrade_nodes=force_upgrade_nodes,
        )
    except Exception as exc:
        log(f"ERROR: {exc}")
        raise
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
