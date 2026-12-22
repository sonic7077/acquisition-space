"""Server-hosted plugin pack catalog, Range download helper, and host pack bootstrapper.

Plugin packs live under `<data_dir>/plugin-packs/` mirroring `.data/agent-installers/`,
served directly from the backend server with Range resume + SHA-256 verification.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import re
import shutil
import tarfile
import threading
from typing import Any

from .demo_storage import get_workshop_cos_client
from ..operations.agent_installer import CURRENT_AGENT_VERSION, GUI_INSTALLER_SPECS, find_local_gui_installer

SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

# Concurrency guard so plugin downloads never starve normal API requests
PACK_DOWNLOAD_SEMAPHORE = threading.BoundedSemaphore(4)

STANDARD_PACK_SPECS: dict[str, dict[str, Any]] = {
    "pack-media-core": {
        "pack_id": "pack-media-core",
        "name": "音视频核心引擎（FFmpeg / FFprobe）",
        "description": "统一静态音视频编解码与探测引擎，用于本地视频合成、裁剪、封面抽取与质检。",
        "default_version": "1.0.0",
        "arch_scoped": True,
        "estimated_mb": 50,
        "tools": ["media.probe", "media.assemble_video", "media.video_polish"],
    },
    "pack-fonts-cjk": {
        "pack_id": "pack-fonts-cjk",
        "name": "基础无版权中文字体包",
        "description": "精选跨平台清晰中文字体，保证图文卡片与视频字幕排版不缺字、不变形。",
        "default_version": "1.0.0",
        "arch_scoped": False,
        "estimated_mb": 20,
        "tools": ["fonts.cjk"],
    },
    "pack-web-render": {
        "pack_id": "pack-web-render",
        "name": "统一网页动效渲染包（阶段二）",
        "description": "便携 Node 22 + 统一无头渲染适配层（优先复用本机 Chrome/Edge），供蓝书/FrameVideo/高定卡片使用。",
        "default_version": "1.0.0",
        "arch_scoped": True,
        "estimated_mb": 35,
        "tools": ["render.html_snapshot", "render.html_frames", "render.timeline_video"],
    },
    "pack-asr-local": {
        "pack_id": "pack-asr-local",
        "name": "本地语音转写包（阶段二）",
        "description": "whisper.cpp 静态二进制 + Silero VAD + 量化模型，用于本机视频逐字稿提取与字幕对齐。",
        "default_version": "1.0.0",
        "arch_scoped": True,
        "estimated_mb": 120,
        "tools": ["asr.transcribe", "asr.word_align"],
    },
}


def current_host_platform_key() -> str:
    sys_name = platform.system().lower()
    mach = platform.machine().lower()
    if sys_name == "darwin":
        return "macos_arm64" if mach in ("arm64", "aarch64") else "macos_x64"
    if sys_name.startswith("win"):
        return "windows_x64"
    return "linux_arm64" if mach in ("arm64", "aarch64") else "linux_x64"


def packs_root(data_dir: Path) -> Path:
    root = Path(data_dir).resolve() / "plugin-packs"
    root.mkdir(parents=True, exist_ok=True)
    return root


def catalog_path(data_dir: Path) -> Path:
    return packs_root(data_dir) / "catalog.json"


def _validate_segment(val: str, label: str) -> str:
    cleaned = str(val or "").strip()
    if not SAFE_SEGMENT_RE.match(cleaned) or ".." in cleaned:
        raise ValueError(f"{label} 格式无效")
    return cleaned


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(256 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def load_pack_catalog(data_dir: Path) -> dict[str, Any]:
    path = catalog_path(data_dir)
    raw: dict[str, Any] = {}
    if path.is_file():
        try:
            parsed = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                raw = parsed
        except (OSError, ValueError):
            raw = {}
    packs_map: dict[str, Any] = {}
    raw_packs = raw.get("packs") if isinstance(raw.get("packs"), dict) else {}
    for pack_id, spec in STANDARD_PACK_SPECS.items():
        saved = raw_packs.get(pack_id) if isinstance(raw_packs.get(pack_id), dict) else {}
        artifacts = saved.get("artifacts") if isinstance(saved.get("artifacts"), dict) else {}
        verified_artifacts: dict[str, Any] = {}
        for plat_key, art in artifacts.items():
            if not isinstance(art, dict):
                continue
            rel = str(art.get("relative_path") or "").strip()
            if not rel:
                continue
            full = (packs_root(data_dir) / rel).resolve()
            if not str(full).startswith(str(packs_root(data_dir))) or not full.is_file():
                continue
            ver = str(art.get("version") or spec["default_version"])
            verified_artifacts[plat_key] = {
                **art,
                "version": ver,
                "size_bytes": full.stat().st_size,
                "download_path": f"/internal/agents/plugin-packs/{pack_id}/{ver}/{plat_key}",
            }
        packs_map[pack_id] = {
            **spec,
            "latest_version": str(saved.get("latest_version") or spec["default_version"]),
            "artifacts": verified_artifacts,
            "ready": bool(verified_artifacts),
        }
    return {
        "schema_version": 1,
        "updated_at": raw.get("updated_at") or datetime.now(timezone.utc).isoformat(),
        "host_platform": current_host_platform_key(),
        "packs": packs_map,
    }


def save_pack_catalog(data_dir: Path, catalog: dict[str, Any]) -> dict[str, Any]:
    path = catalog_path(data_dir)
    catalog["updated_at"] = datetime.now(timezone.utc).isoformat()
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(catalog, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    return catalog


def resolve_pack_artifact(
    data_dir: Path,
    pack_id: str,
    version: str,
    platform_key: str,
) -> tuple[Path, dict[str, Any]] | None:
    p_id = _validate_segment(pack_id, "pack_id")
    ver = _validate_segment(version, "version")
    plat = _validate_segment(platform_key, "platform_key")
    catalog = load_pack_catalog(data_dir)
    pack = (catalog.get("packs") or {}).get(p_id)
    if not isinstance(pack, dict):
        return None
    artifacts = pack.get("artifacts") or {}
    art = artifacts.get(plat) or artifacts.get("noarch")
    if not isinstance(art, dict):
        return None
    if str(art.get("version") or "") != ver:
        return None
    rel = str(art.get("relative_path") or "").strip()
    if not rel:
        return None
    full = (packs_root(data_dir) / rel).resolve()
    if not str(full).startswith(str(packs_root(data_dir))) or not full.is_file():
        return None
    return full, art


def _find_host_ffmpeg_pair(data_dir: Path) -> tuple[Path | None, Path | None]:
    candidates_ffmpeg: list[Path] = []
    candidates_ffprobe: list[Path] = []
    # Prefer self-contained portable static ffmpeg (imageio_ffmpeg) first for maximum cross-machine portability
    try:
        import imageio_ffmpeg  # type: ignore

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and Path(exe).is_file():
            candidates_ffmpeg.append(Path(exe))
    except Exception:
        pass
    video_rt = Path(data_dir).resolve() / "video-runtime" / "bin"
    for name, bucket in (("ffmpeg", candidates_ffmpeg), ("ffprobe", candidates_ffprobe)):
        ext = ".exe" if os.name == "nt" else ""
        if (video_rt / f"{name}{ext}").is_file():
            bucket.append(video_rt / f"{name}{ext}")
        found = shutil.which(name)
        if found:
            bucket.append(Path(found))

    ffmpeg_path = next((p.resolve() for p in candidates_ffmpeg if p.is_file()), None)
    ffprobe_path = None
    for cand in candidates_ffprobe:
        try:
            resolved = cand.resolve()
            if not resolved.is_file():
                continue
            head = resolved.read_bytes()[:120]
            # Avoid packaging a virtualenv-bound python shim as a portable binary
            if b"PYAV_FFPROBE_SHIM" in head:
                continue
            ffprobe_path = resolved
            break
        except OSError:
            continue
    return ffmpeg_path, ffprobe_path


def _find_host_cjk_fonts(data_dir: Path) -> list[tuple[str, Path]]:
    candidates: list[tuple[str, Path]] = []
    project_root = Path(__file__).resolve().parents[3]
    search_paths = [
        ("NotoSansSC-Bold.otf", Path(data_dir).resolve() / "video-runtime" / "fonts" / "NotoSansSC-Bold.otf"),
        ("PingFang.ttc", Path("/System/Library/Fonts/PingFang.ttc")),
        ("HiraginoSansGB.ttc", Path("/System/Library/Fonts/Hiragino Sans GB.ttc")),
        ("STHeitiMedium.ttc", Path("/System/Library/Fonts/STHeiti Medium.ttc")),
        ("ArialUnicode.ttf", Path("/Library/Fonts/Arial Unicode.ttf")),
        ("msyh.ttc", Path("C:/Windows/Fonts/msyh.ttc")),
        ("simhei.ttf", Path("C:/Windows/Fonts/simhei.ttf")),
        ("NotoSansCJK.ttc", Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc")),
        ("NotoSansSC-Regular.otf", project_root / "scripts" / "lanshu_upstream" / "kits" / "v3-notebook" / "fix-56de.woff2"),
    ]
    seen_real: set[str] = set()
    for alias, p in search_paths:
        if p.is_file() and str(p.resolve()) not in seen_real and p.suffix.lower() in (".ttf", ".otf", ".ttc"):
            # Keep Stage 1 font pack lean (< 30MB total per font file)
            if p.stat().st_size <= 45 * 1024 * 1024:
                seen_real.add(str(p.resolve()))
                candidates.append((alias, p.resolve()))
                if len(candidates) >= 2:
                    break
    return candidates


def _add_json_to_tar(tar: tarfile.TarFile, arcname: str, payload: dict[str, Any]) -> None:
    raw = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    info = tarfile.TarInfo(name=arcname)
    info.size = len(raw)
    info.mode = 0o644
    tar.addfile(info, io.BytesIO(raw))


def _add_file_to_tar(tar: tarfile.TarFile, src: Path, arcname: str, *, executable: bool = False) -> None:
    info = tar.gettarinfo(str(src), arcname=arcname)
    info.mode = 0o755 if executable else 0o644
    with src.open("rb") as fh:
        tar.addfile(info, fh)


def bootstrap_host_packs(data_dir: Path, *, force: bool = False) -> dict[str, Any]:
    """Build Stage 1 plugin packs from the current host environment into `<data_dir>/plugin-packs/`.

    This allows immediate end-to-end verification of server-hosted Range download, SHA-256 verification,
    isolated plugin extraction, and local execution without external OSS/CDN dependencies.
    """
    root = packs_root(data_dir)
    catalog = load_pack_catalog(data_dir)
    plat_key = current_host_platform_key()
    built: list[dict[str, Any]] = []
    skipped: list[str] = []
    warnings: list[str] = []

    # 1. pack-media-core (ffmpeg + optional ffprobe)
    media_pack = catalog["packs"]["pack-media-core"]
    media_ver = media_pack["latest_version"]
    media_rel = f"pack-media-core/{media_ver}/pack-media-core-{media_ver}-{plat_key}.tar.gz"
    media_archive = root / media_rel
    if media_archive.is_file() and not force and plat_key in media_pack.get("artifacts", {}):
        skipped.append(f"pack-media-core@{media_ver} ({plat_key})")
    else:
        ffmpeg_bin, ffprobe_bin = _find_host_ffmpeg_pair(data_dir)
        if not ffmpeg_bin:
            warnings.append("当前服务器未检测到可用的 ffmpeg，暂无法自动生成 pack-media-core 插件包")
        else:
            media_archive.parent.mkdir(parents=True, exist_ok=True)
            ext = ".exe" if plat_key.startswith("win") else ""
            entries: dict[str, str] = {"ffmpeg": f"bin/ffmpeg{ext}"}
            if ffprobe_bin:
                entries["ffprobe"] = f"bin/ffprobe{ext}"
            manifest = {
                "pack_id": "pack-media-core",
                "version": media_ver,
                "platform": plat_key,
                "entries": entries,
                "requires": [],
                "conflicts": [],
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            tmp_archive = media_archive.with_suffix(".tar.gz.tmp")
            with tarfile.open(tmp_archive, "w:gz") as tar:
                _add_json_to_tar(tar, "manifest.json", manifest)
                _add_file_to_tar(tar, ffmpeg_bin, f"bin/ffmpeg{ext}", executable=True)
                if ffprobe_bin:
                    _add_file_to_tar(tar, ffprobe_bin, f"bin/ffprobe{ext}", executable=True)
            tmp_archive.replace(media_archive)
            digest = _sha256_file(media_archive)
            size_bytes = media_archive.stat().st_size
            art = {
                "version": media_ver,
                "platform": plat_key,
                "filename": media_archive.name,
                "relative_path": media_rel,
                "sha256": digest,
                "size_bytes": size_bytes,
                "download_path": f"/internal/agents/plugin-packs/pack-media-core/{media_ver}/{plat_key}",
                "built_from": str(ffmpeg_bin),
            }
            media_pack.setdefault("artifacts", {})[plat_key] = art
            media_pack["ready"] = True
            built.append({"pack_id": "pack-media-core", "version": media_ver, "platform": plat_key, "size_bytes": size_bytes, "sha256": digest})

    # 2. pack-fonts-cjk (noarch)
    fonts_pack = catalog["packs"]["pack-fonts-cjk"]
    fonts_ver = fonts_pack["latest_version"]
    fonts_rel = f"pack-fonts-cjk/{fonts_ver}/pack-fonts-cjk-{fonts_ver}-noarch.tar.gz"
    fonts_archive = root / fonts_rel
    if fonts_archive.is_file() and not force and "noarch" in fonts_pack.get("artifacts", {}):
        skipped.append(f"pack-fonts-cjk@{fonts_ver} (noarch)")
    else:
        font_files = _find_host_cjk_fonts(data_dir)
        if not font_files:
            warnings.append("当前服务器未检测到可打包的中文字体文件，暂无法自动生成 pack-fonts-cjk 插件包")
        else:
            fonts_archive.parent.mkdir(parents=True, exist_ok=True)
            entries_fonts = {alias: f"fonts/{alias}" for alias, _ in font_files}
            manifest = {
                "pack_id": "pack-fonts-cjk",
                "version": fonts_ver,
                "platform": "noarch",
                "entries": {"default_cjk": f"fonts/{font_files[0][0]}", **entries_fonts},
                "requires": [],
                "conflicts": [],
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            tmp_archive = fonts_archive.with_suffix(".tar.gz.tmp")
            with tarfile.open(tmp_archive, "w:gz") as tar:
                _add_json_to_tar(tar, "manifest.json", manifest)
                for alias, fpath in font_files:
                    _add_file_to_tar(tar, fpath, f"fonts/{alias}", executable=False)
            tmp_archive.replace(fonts_archive)
            digest = _sha256_file(fonts_archive)
            size_bytes = fonts_archive.stat().st_size
            art = {
                "version": fonts_ver,
                "platform": "noarch",
                "filename": fonts_archive.name,
                "relative_path": fonts_rel,
                "sha256": digest,
                "size_bytes": size_bytes,
                "download_path": f"/internal/agents/plugin-packs/pack-fonts-cjk/{fonts_ver}/noarch",
                "fonts": [alias for alias, _ in font_files],
            }
            fonts_pack.setdefault("artifacts", {})["noarch"] = art
            fonts_pack["ready"] = True
            built.append({"pack_id": "pack-fonts-cjk", "version": fonts_ver, "platform": "noarch", "size_bytes": size_bytes, "sha256": digest})

    # 3. pack-web-render (noarch lightweight headless Chrome/Edge rendering manifest & driver; reuses host >=120 browser)
    web_pack = catalog["packs"]["pack-web-render"]
    web_ver = web_pack["latest_version"]
    web_rel = f"pack-web-render/{web_ver}/pack-web-render-{web_ver}-noarch.tar.gz"
    web_archive = root / web_rel
    if web_archive.is_file() and not force and "noarch" in web_pack.get("artifacts", {}):
        skipped.append(f"pack-web-render@{web_ver} (noarch)")
    else:
        web_archive.parent.mkdir(parents=True, exist_ok=True)
        manifest = {
            "pack_id": "pack-web-render",
            "version": web_ver,
            "platform": "noarch",
            "min_browser_major": 120,
            "driver": "headless_chrome_cdp",
            "entries": {"driver_spec": "driver.json"},
            "requires": ["pack-fonts-cjk"],
            "conflicts": [],
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        driver_cfg = {
            "mode": "reuse_host_browser_first",
            "min_major": 120,
            "headless_flags": [
                "--headless=new",
                "--disable-gpu",
                "--hide-scrollbars",
                "--no-first-run",
                "--disable-extensions",
                "--disable-background-networking",
                "--virtual-time-budget=2500",
            ],
        }
        tmp_archive = web_archive.with_suffix(".tar.gz.tmp")
        with tarfile.open(tmp_archive, "w:gz") as tar:
            _add_json_to_tar(tar, "manifest.json", manifest)
            _add_json_to_tar(tar, "driver.json", driver_cfg)
        tmp_archive.replace(web_archive)
        digest = _sha256_file(web_archive)
        size_bytes = web_archive.stat().st_size
        art = {
            "version": web_ver,
            "platform": "noarch",
            "filename": web_archive.name,
            "relative_path": web_rel,
            "sha256": digest,
            "size_bytes": size_bytes,
            "download_path": f"/internal/agents/plugin-packs/pack-web-render/{web_ver}/noarch",
        }
        web_pack.setdefault("artifacts", {})["noarch"] = art
        web_pack["ready"] = True
        built.append({"pack_id": "pack-web-render", "version": web_ver, "platform": "noarch", "size_bytes": size_bytes, "sha256": digest})

    save_pack_catalog(data_dir, catalog)
    cos_sync = sync_packs_to_cos(data_dir)
    return {
        "ok": True,
        "host_platform": plat_key,
        "built": built,
        "skipped": skipped,
        "warnings": warnings,
        "cos_sync": cos_sync,
        "catalog": load_pack_catalog(data_dir),
    }


def sync_packs_to_cos(data_dir: Path, *, force: bool = False) -> dict[str, Any]:
    """Upload built plugin-pack archives to Tencent COS (`workshop-plugin-packs/`) for zero-server-bandwidth downloads."""
    cos = get_workshop_cos_client(data_dir)
    if cos is None:
        return {"ok": False, "cos_enabled": False, "uploaded": [], "skipped": []}
    catalog = load_pack_catalog(data_dir)
    root = packs_root(data_dir)
    uploaded: list[str] = []
    skipped: list[str] = []
    changed = False
    for pack_id, pack in (catalog.get("packs") or {}).items():
        for plat_key, art in (pack.get("artifacts") or {}).items():
            rel = str(art.get("relative_path") or "").strip()
            if not rel:
                continue
            fpath = (root / rel).resolve()
            if not fpath.is_file():
                continue
            ver = str(art.get("version") or pack.get("latest_version") or "1.0.0")
            obj_key = f"workshop-plugin-packs/{pack_id}/{ver}/{plat_key}/{fpath.name}"
            size_bytes = fpath.stat().st_size
            head = None if force else cos.head_object(obj_key)
            if head and head.get("size_bytes") == size_bytes:
                skipped.append(f"{pack_id}@{ver} ({plat_key})")
            else:
                cos.put_file(obj_key, fpath, content_type="application/gzip")
                uploaded.append(f"{pack_id}@{ver} ({plat_key})")
            if art.get("cos_object_key") != obj_key or art.get("storage_mode") != "oss":
                art["cos_object_key"] = obj_key
                art["storage_mode"] = "oss"
                art["cos_synced_at"] = datetime.now(timezone.utc).isoformat()
                changed = True
    if changed:
        save_pack_catalog(data_dir, catalog)
    return {"ok": True, "cos_enabled": True, "uploaded": uploaded, "skipped": skipped}


def _agent_installer_cos_meta_path(data_dir: Path) -> Path:
    root = Path(data_dir).resolve() / "agent-installers"
    root.mkdir(parents=True, exist_ok=True)
    return root / "workshop_cos_manifest.json"


def _find_workshop_agent_installer_file(data_dir: Path, os_key: str) -> Path | None:
    local = find_local_gui_installer(data_dir, os_key)
    if local is not None:
        return local
    spec = GUI_INSTALLER_SPECS.get(os_key)
    if not spec:
        return None
    repo_root = Path(__file__).resolve().parents[3]
    dist_candidate = repo_root / "executor" / "dist" / spec["filename"]
    if dist_candidate.is_file():
        return dist_candidate
    return None


def sync_agent_installers_to_cos(data_dir: Path, *, force: bool = False) -> dict[str, Any]:
    """Sync fused Agent installers to COS (`workshop-agent-installers/`) exclusively for the new admin menu."""
    cos = get_workshop_cos_client(data_dir)
    meta_path = _agent_installer_cos_meta_path(data_dir)
    saved: dict[str, Any] = {}
    if meta_path.is_file():
        try:
            saved = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            saved = {}
    items = dict(saved.get("installers") or {})
    uploaded: list[str] = []
    skipped: list[str] = []

    for os_key, spec in GUI_INSTALLER_SPECS.items():
        fname = spec["filename"]
        obj_key = f"workshop-agent-installers/{fname}"
        fpath = _find_workshop_agent_installer_file(data_dir, os_key)
        if fpath is not None:
            size_bytes = fpath.stat().st_size
            sha = _sha256_file(fpath)
            if cos is not None:
                head = None if force else cos.head_object(obj_key)
                if head and head.get("size_bytes") == size_bytes:
                    skipped.append(os_key)
                else:
                    cos.put_file(obj_key, fpath, content_type=spec["media_type"])
                    uploaded.append(os_key)
                items[os_key] = {
                    "os_key": os_key,
                    "filename": fname,
                    "version": CURRENT_AGENT_VERSION,
                    "size_bytes": size_bytes,
                    "sha256": sha,
                    "cos_object_key": obj_key,
                    "storage_mode": "oss",
                    "synced_at": datetime.now(timezone.utc).isoformat(),
                }
            else:
                items[os_key] = {
                    "os_key": os_key,
                    "filename": fname,
                    "version": CURRENT_AGENT_VERSION,
                    "size_bytes": size_bytes,
                    "sha256": sha,
                    "cos_object_key": "",
                    "storage_mode": "local_server",
                    "synced_at": datetime.now(timezone.utc).isoformat(),
                }
        elif cos is not None:
            # Even if server disk doesn't have the installer locally, check if COS already hosts it!
            head = cos.head_object(obj_key)
            if head:
                prev = items.get(os_key) or {}
                items[os_key] = {
                    "os_key": os_key,
                    "filename": fname,
                    "version": str(prev.get("version") or CURRENT_AGENT_VERSION),
                    "size_bytes": int(head.get("size_bytes") or prev.get("size_bytes") or 0),
                    "sha256": str(prev.get("sha256") or ""),
                    "cos_object_key": obj_key,
                    "storage_mode": "oss",
                    "synced_at": str(prev.get("synced_at") or datetime.now(timezone.utc).isoformat()),
                }
                skipped.append(os_key)

    out_doc = {"updated_at": datetime.now(timezone.utc).isoformat(), "installers": items}
    meta_path.write_text(json.dumps(out_doc, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ok": True, "cos_enabled": cos is not None, "uploaded": uploaded, "skipped": skipped, "installers": items}


def get_workshop_downloads_catalog(data_dir: Path) -> dict[str, Any]:
    """Return new-menu-only Agent installer & Plugin pack download catalog with COS direct URLs."""
    cos = get_workshop_cos_client(data_dir)
    meta_path = _agent_installer_cos_meta_path(data_dir)
    saved_inst: dict[str, Any] = {}
    if meta_path.is_file():
        try:
            saved_inst = (json.loads(meta_path.read_text(encoding="utf-8")) or {}).get("installers") or {}
        except Exception:
            saved_inst = {}

    installers: dict[str, Any] = {}
    for os_key, spec in GUI_INSTALLER_SPECS.items():
        fname = spec["filename"]
        meta = dict(saved_inst.get(os_key) or {})
        local_file = _find_workshop_agent_installer_file(data_dir, os_key)
        cos_key = str(meta.get("cos_object_key") or "")
        if cos is not None and not cos_key:
            probe_key = f"workshop-agent-installers/{fname}"
            head = cos.head_object(probe_key)
            if head:
                cos_key = probe_key
                meta["size_bytes"] = head.get("size_bytes")
        available = bool((cos is not None and cos_key) or local_file is not None)
        storage_mode = "oss" if (cos is not None and cos_key) else ("local_server" if local_file is not None else "unavailable")
        installers[os_key] = {
            "os_key": os_key,
            "filename": fname,
            "version": str(meta.get("version") or CURRENT_AGENT_VERSION),
            "available": available,
            "storage_mode": storage_mode,
            "cos_object_key": cos_key if storage_mode == "oss" else "",
            "size_bytes": meta.get("size_bytes") or (local_file.stat().st_size if local_file else None),
            "sha256": meta.get("sha256") or "",
            "download_url": f"/api/admin/local-workshop/downloads/agent?os={os_key}" if available else "",
            "direct_cos_url": cos.presign_get_url(cos_key, expires_in=3600, attachment_filename=fname) if (cos is not None and cos_key) else "",
        }

    pack_cat = load_pack_catalog(data_dir)
    for pack in (pack_cat.get("packs") or {}).values():
        for plat_key, art in (pack.get("artifacts") or {}).items():
            ck = str(art.get("cos_object_key") or "")
            if cos is not None and ck:
                art["storage_mode"] = "oss"
                art["direct_cos_url"] = cos.presign_get_url(ck, expires_in=3600, attachment_filename=art.get("filename"))
            else:
                art["storage_mode"] = "local_server"

    return {
        "cos": cos.describe() if cos is not None else {"storage_mode": "local_server", "cos_enabled": False},
        "installers": installers,
        "packs": pack_cat.get("packs") or {},
        "host_platform": pack_cat.get("host_platform") or current_host_platform_key(),
    }


def parse_range_header(range_header: str | None, total_size: int) -> tuple[int, int] | None:
    if not range_header or not range_header.strip().lower().startswith("bytes="):
        return None
    spec = range_header.strip()[6:].split(",", 1)[0].strip()
    if "-" not in spec:
        return None
    start_s, end_s = spec.split("-", 1)
    try:
        if start_s == "":
            suffix = int(end_s)
            if suffix <= 0:
                return None
            start = max(0, total_size - suffix)
            end = total_size - 1
        else:
            start = int(start_s)
            end = int(end_s) if end_s else (total_size - 1)
    except ValueError:
        return None
    if start < 0 or end < start or start >= total_size:
        return None
    return start, min(end, total_size - 1)
