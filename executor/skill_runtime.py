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

from datetime import datetime, timezone
import hashlib
import json
import mimetypes
import os
from pathlib import Path
import platform
import re
import secrets
import shutil
import subprocess
import tarfile
import threading
import time
from typing import Any, Callable

RUNNER_PROTOCOL_VERSION = "v1"

ALLOWED_ATOMIC_OPS = frozenset({
    "image.render_social_cards",
    "image.render_storyboard_frames",
    "render.html_snapshot",
    "render.html_frames",
    "media.assemble_video",
    "media.video_polish",
    "media.extract_audio",
    "media.probe",
    "asr.transcribe",
})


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
        "platform_key": plat_key,
        "cpu_cores": os.cpu_count() or 2,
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
            progress_cb("completed", 100, f"本机执行完成（耗时 {elapsed}s）")
            return {
                "job_id": job_id,
                "outputs": registered_outputs,
                "installed_packs": installed_delta,
                "metrics": {
                    "elapsed_sec": elapsed,
                    "step_count": len(steps),
                    "platform_key": current_platform_key(),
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
