"""Server-hosted plugin pack catalog, cross-platform builder, COS sync, Range download helper, and on-demand auto-ensure.

Plugin packs live under `<data_dir>/plugin-packs/` mirroring `.data/agent-installers/`,
served via Tencent COS 302 direct redirect when COS is enabled or directly from the backend
server with Range resume + SHA-256 verification.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import io
import json
import logging
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import tarfile
import tempfile
import threading
from typing import Any, Callable
import urllib.request
from urllib.parse import urlparse
import zipfile

from .demo_storage import get_agent_installer_cos_client, get_workshop_cos_client, workshop_cos_prefix
from ..operations.agent_installer import CURRENT_AGENT_VERSION, GUI_INSTALLER_SPECS, find_local_gui_installer

LOG = logging.getLogger("acquisition.local_workshop.packs")

SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

# Concurrency guard so plugin downloads never starve normal API requests
PACK_DOWNLOAD_SEMAPHORE = threading.BoundedSemaphore(4)

COS_PACK_CATALOG_KEY = "workshop-plugin-packs/catalog.json"


def _cos_pack_prefix() -> str:
    return workshop_cos_prefix("plugin-packs")


def _cos_pack_catalog_key() -> str:
    return f"{_cos_pack_prefix()}/catalog.json"


def _cos_installer_prefix() -> str:
    return workshop_cos_prefix("agent-installers")

DEFAULT_CLIENT_PLATFORMS: tuple[str, ...] = ("macos_arm64", "macos_x64", "windows_x64")
SUPPORTED_PACK_PLATFORMS: tuple[str, ...] = (
    "macos_arm64",
    "macos_x64",
    "windows_x64",
    "linux_x64",
    "linux_arm64",
)

# Pinned fallback wheel table mirrored from backend/uv.lock (imageio-ffmpeg==0.8.2)
# Used if uv.lock is absent in a packaged deployment.
FALLBACK_IMAGEIO_FFMPEG_WHEELS: dict[str, dict[str, str]] = {
    "macos_arm64": {
        "url": "https://files.pythonhosted.org/packages/dc/4d/6dd3d55215c69761ffcdd5042ac761cc8b70f2777f363e0e7850336523d0/imageio_ffmpeg-0.8.2-py3-none-macosx_12_0_arm64.whl",
        "sha256": "113f7c0b6ea4bbc67005ddb0d8b63ed27a35b01c13c79ea9c459442f627aa4f3",
    },
    "macos_x64": {
        "url": "https://files.pythonhosted.org/packages/9a/ba/3fec33193ac1ac28eb1a096d753955fa1db6cb09affc9eb935f3f6abbb2f/imageio_ffmpeg-0.8.2-py3-none-macosx_10_13_x86_64.whl",
        "sha256": "f9cbd6416cf0238f0e94167d91b3326b22d4588eeae1fd788c2e7cac9fc0c7c5",
    },
    "windows_x64": {
        "url": "https://files.pythonhosted.org/packages/d9/07/73b19acba7237928a8199c5526d9370b842bf51db457c4cbe835d7d2b9cd/imageio_ffmpeg-0.8.2-py3-none-win_amd64.whl",
        "sha256": "c5d528e1daa9c17c71d7a600c31e1a0983ca739a20dd014159b2b7431b0b1ea7",
    },
    "linux_x64": {
        "url": "https://files.pythonhosted.org/packages/5d/14/3b70aad546d18016d41ab45f41046ea0ab857a9b353fdf12f3f07a7a6f15/imageio_ffmpeg-0.8.2-py3-none-manylinux_2_28_x86_64.whl",
        "sha256": "4749aa8d7c46c0c194373e97d0dba0b8cee66cd1c4fcea84a91ac37d46f79dc1",
    },
    "linux_arm64": {
        "url": "https://files.pythonhosted.org/packages/1f/bb/215ed2738b3bc7ecfd2021d6017fcecfdd596615ff2ee4316e04ddd34868/imageio_ffmpeg-0.8.2-py3-none-manylinux_2_28_aarch64.whl",
        "sha256": "adc2265a001ea60b92b11898c01e47a4d1f3ff8443d7d5992c8e907dbfe8da92",
    },
}

DEFAULT_CHROME_SHELL_VERSION = "159.0.8154.112"
CFT_PLATFORM_MAP: dict[str, str] = {
    "macos_arm64": "mac-arm64",
    "macos_x64": "mac-x64",
    "windows_x64": "win64",
    "linux_x64": "linux64",
    "linux_arm64": "linux-arm64",
}

STANDARD_PACK_SPECS: dict[str, dict[str, Any]] = {
    "pack-media-core": {
        "pack_id": "pack-media-core",
        "name": "音视频核心引擎（FFmpeg / FFprobe）",
        "description": "统一静态音视频编解码与探测引擎，用于本地视频合成、裁剪、封面抽取与质检。",
        "default_version": "1.0.0",
        "arch_scoped": True,
        "buildable": True,
        "optional_only": False,
        "estimated_mb": 50,
        "tools": ["media.probe", "media.assemble_video", "media.video_polish", "media.extract_audio"],
    },
    "pack-fonts-cjk": {
        "pack_id": "pack-fonts-cjk",
        "name": "基础无版权中文字体包",
        "description": "精选跨平台清晰中文字体，保证图文卡片与视频字幕排版不缺字、不变形。",
        "default_version": "1.0.0",
        "arch_scoped": False,
        "buildable": True,
        "optional_only": False,
        "estimated_mb": 20,
        "tools": ["fonts.cjk"],
    },
    "pack-fonts-web": {
        "pack_id": "pack-fonts-web",
        "name": "网页动效与矢量视频共享字体包（Web Fonts）",
        "description": "统一打包 Noto Sans SC / Noto Serif SC / 得意黑及蓝书 10 套风格与导图手写 woff2 字体，客户端一次安装后供平涂矢量、思维导图、蓝书三引擎零流量共享。",
        "default_version": "1.0.0",
        "arch_scoped": False,
        "buildable": True,
        "optional_only": False,
        "estimated_mb": 45,
        "tools": ["fonts.web", "render.timeline_video"],
    },
    "pack-audio-assets": {
        "pack_id": "pack-audio-assets",
        "name": "端侧视频共享音效与 BGM 素材包（Audio Assets）",
        "description": "跨平台 noarch 共享音频素材包，内置平涂矢量公共 BGM（relax_science.m4a）及纯 Python 标准库拟真音效合成器，一次下载供厚客户端本机混音复用，免云端 FFmpeg 算力。",
        "default_version": "1.0.0",
        "arch_scoped": False,
        "buildable": True,
        "optional_only": False,
        "estimated_mb": 4,
        "tools": ["audio.sfx_mix", "render.timeline_video"],
    },
    "pack-web-render": {
        "pack_id": "pack-web-render",
        "name": "统一网页动效渲染包（阶段二）",
        "description": "统一无头渲染驱动配置、Markmap 纯浏览器端渲染脚本与签名引擎规则插件（跨平台 noarch，支持 plugin.run_signed 热更新与零 Node 导图渲染）。",
        "default_version": "1.3.0",
        "arch_scoped": False,
        "buildable": True,
        "optional_only": False,
        "estimated_mb": 1,
        "tools": ["render.html_snapshot", "render.html_frames", "render.timeline_video", "markmap.client_measure", "plugin.run_signed"],
    },
    "pack-browser-shell": {
        "pack_id": "pack-browser-shell",
        "name": "便携无头浏览器内核（chrome-headless-shell 兜底）",
        "description": "当裸机未安装 Chrome / Edge (>=120) 时按需从 COS 自动懒加载的独立无头浏览器内核；已装 Chrome/Edge 的机器零下载。",
        "default_version": "1.0.0",
        "arch_scoped": True,
        "buildable": True,
        "optional_only": False,
        "browser_fallback_only": True,
        "estimated_mb": 110,
        "tools": ["render.html_snapshot", "render.html_frames", "render.timeline_video"],
    },
    "pack-asr-local": {
        "pack_id": "pack-asr-local",
        "name": "本地语音转写与高精度逐字对齐包（可选增强）",
        "description": "whisper.cpp 静态二进制 + 量化语音模型（支持蓝书信息图端侧高精度逐字时间轴对齐与本地音视频转写；未安装时自动无缝降级为句级字宽插值，不阻塞执行）。",
        "default_version": "1.0.0",
        "arch_scoped": True,
        "buildable": True,
        "optional_only": True,
        "estimated_mb": 145,
        "tools": ["asr.transcribe", "asr.word_align"],
    },
    "pack-pixel-jaycen": {
        "pack_id": "pack-pixel-jaycen",
        "name": "Jaycen v5 像素精灵渲染灵魂包（noarch）",
        "description": "跨平台 noarch 纯 Python 像素动画引擎签名包，完整打包 scripts/jaycen_upstream、content_objects 及 pixel_jaycen_entry 签名入口，支持 plugin.run_signed 热更新与原版画质本地渲染。",
        "default_version": "1.1.1",
        "arch_scoped": False,
        "buildable": True,
        "optional_only": False,
        "estimated_mb": 9,
        "tools": ["render.pixel_video", "plugin.run_signed"],
    },
}

_ENSURE_LOCKS_GUARD = threading.Lock()
_ENSURE_LOCKS: dict[tuple[str, str, str], threading.Lock] = {}


def _get_ensure_lock(data_dir: Path, pack_id: str, plat_key: str) -> threading.Lock:
    key = (str(Path(data_dir).resolve()), pack_id, plat_key)
    with _ENSURE_LOCKS_GUARD:
        lk = _ENSURE_LOCKS.get(key)
        if lk is None:
            lk = threading.Lock()
            _ENSURE_LOCKS[key] = lk
        return lk


def _default_allow_remote_fetch() -> bool:
    raw = os.getenv("WORKSHOP_PACK_ALLOW_REMOTE_FETCH")
    if raw is not None and raw.strip() != "":
        return raw.strip().lower() not in ("0", "false", "no", "off")
    # Avoid unexpected network calls during offline pytest runs unless explicitly enabled
    if os.getenv("PYTEST_CURRENT_TEST"):
        return False
    return True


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


def _parse_uv_lock_imageio_ffmpeg_wheels() -> dict[str, dict[str, str]]:
    """Parse locked multi-platform imageio-ffmpeg wheels from backend/uv.lock (with built-in fallback)."""
    wheels: dict[str, dict[str, str]] = {k: dict(v) for k, v in FALLBACK_IMAGEIO_FFMPEG_WHEELS.items()}
    lock_path = Path(__file__).resolve().parents[3] / "backend" / "uv.lock"
    if not lock_path.is_file():
        return wheels
    try:
        text = lock_path.read_text(encoding="utf-8")
    except OSError:
        return wheels

    pkg_match = re.search(
        r'name\s*=\s*"imageio-ffmpeg".*?wheels\s*=\s*\[(.*?)\]',
        text,
        flags=re.S,
    )
    if not pkg_match:
        return wheels

    block = pkg_match.group(1)
    for m in re.finditer(r'url\s*=\s*"([^"]+)".*?hash\s*=\s*"sha256:([0-9a-fA-F]{64})"', block):
        url, sha = m.group(1), m.group(2).lower()
        fname = url.rsplit("/", 1)[-1].lower()
        plat: str | None = None
        if "macosx" in fname and "arm64" in fname:
            plat = "macos_arm64"
        elif "macosx" in fname and ("x86_64" in fname or "intel" in fname):
            plat = "macos_x64"
        elif "win_amd64" in fname:
            plat = "windows_x64"
        elif "manylinux" in fname and "x86_64" in fname:
            plat = "linux_x64"
        elif "manylinux" in fname and ("aarch64" in fname or "arm64" in fname):
            plat = "linux_arm64"
        if plat:
            wheels[plat] = {"url": url, "sha256": sha}
    return wheels


DEFAULT_PYPI_PACKAGE_MIRRORS: tuple[str, ...] = (
    "https://mirrors.cloud.tencent.com/pypi",
    "https://mirrors.aliyun.com/pypi",
)


def _candidate_wheel_urls(url: str) -> list[str]:
    """Build ordered mirror URLs (explicit override -> fast domestic mirrors -> original PyPI URL)."""
    parsed = urlparse(url)
    path = parsed.path or ""
    urls: list[str] = []
    explicit_mirror = str(os.getenv("WORKSHOP_PYPI_WHEEL_MIRROR") or "").strip().rstrip("/")
    if explicit_mirror and path:
        urls.append(f"{explicit_mirror}{path}")
    if parsed.scheme in ("http", "https") and path.startswith("/packages/"):
        for m in DEFAULT_PYPI_PACKAGE_MIRRORS:
            cand = f"{m.rstrip('/')}{path}"
            if cand not in urls:
                urls.append(cand)
    if url not in urls:
        urls.append(url)
    return urls


def _rewrite_wheel_url_for_mirror(url: str) -> str:
    return _candidate_wheel_urls(url)[0]


def _download_wheel_to_path(url: str, dest: Path, *, timeout: int = 180) -> None:
    last_err: Exception | None = None
    candidates = _candidate_wheel_urls(url)
    per_try_timeout = max(25, min(int(timeout), 90)) if len(candidates) > 1 else int(timeout)
    for idx, eff_url in enumerate(candidates):
        try:
            req = urllib.request.Request(eff_url, headers={"User-Agent": "acquisition-space-pack-builder/1.0"})
            with urllib.request.urlopen(req, timeout=per_try_timeout) as resp, dest.open("wb") as fh:
                while True:
                    chunk = resp.read(256 * 1024)
                    if not chunk:
                        break
                    fh.write(chunk)
            if dest.is_file() and dest.stat().st_size > 0:
                return
        except Exception as exc:
            last_err = exc
            dest.unlink(missing_ok=True)
            LOG.warning("Wheel mirror attempt %d/%d failed (%s): %s", idx + 1, len(candidates), eff_url, exc)
    if last_err is not None:
        raise last_err
    raise RuntimeError(f"下载 wheel 失败: {url}")


def _extract_ffmpeg_from_wheel(wheel_path: Path, target_dir: Path, *, plat_key: str) -> Path:
    ext = ".exe" if plat_key.startswith("win") else ""
    with zipfile.ZipFile(wheel_path, "r") as zf:
        candidates: list[str] = []
        for name in zf.namelist():
            norm = name.replace("\\", "/")
            if norm.endswith("/"):
                continue
            low = norm.lower()
            if "imageio_ffmpeg/binaries/" not in low:
                continue
            base = norm.rsplit("/", 1)[-1]
            low_base = base.lower()
            if not low_base.startswith("ffmpeg"):
                continue
            if low_base.endswith((".py", ".md", ".txt", ".json", ".pyc")):
                continue
            if ext and not low_base.endswith(".exe"):
                continue
            candidates.append(norm)
        if not candidates:
            raise RuntimeError(f"Wheel {wheel_path.name} 中未找到静态 ffmpeg 二进制文件")
        # Pick largest matching binary entry
        best = max(candidates, key=lambda n: zf.getinfo(n).file_size)
        out_bin = target_dir / f"ffmpeg{ext}"
        with zf.open(best, "r") as src_fh, out_bin.open("wb") as dst_fh:
            shutil.copyfileobj(src_fh, dst_fh)
        if not ext:
            out_bin.chmod(0o755)
        return out_bin


def _semver_tuple(ver: str) -> tuple[int, ...]:
    nums = [int(x) for x in re.findall(r"\d+", str(ver or "0"))]
    return tuple(nums) if nums else (0,)


def _extract_installed_pack_versions(installed_packs: dict[str, Any] | None, pack_id: str) -> list[str]:
    if not isinstance(installed_packs, dict) or pack_id not in installed_packs:
        return []
    entry = installed_packs.get(pack_id)
    found: list[str] = []
    if isinstance(entry, str) and entry.strip():
        found.append(entry.strip())
    elif isinstance(entry, dict):
        ver = str(entry.get("version") or "").strip()
        if ver:
            found.append(ver)
        for v in entry.get("versions") or []:
            sv = str(v or "").strip()
            if sv and sv not in found:
                found.append(sv)
    elif isinstance(entry, (list, tuple)):
        for v in entry:
            sv = str(v or "").strip()
            if sv and sv not in found:
                found.append(sv)
    return found


def _version_satisfies_spec(ver: str, version_spec: str | None) -> bool:
    spec = str(version_spec or "").strip()
    if not spec or spec == "*":
        return True
    sv = _semver_tuple(ver)
    if spec.startswith("^"):
        want = _semver_tuple(spec[1:])
        return len(sv) > 0 and len(want) > 0 and sv[0] == want[0] and sv >= want
    if spec.startswith(">="):
        return sv >= _semver_tuple(spec[2:])
    return sv == _semver_tuple(spec)


def installed_pack_satisfies(
    installed_packs: dict[str, Any] | None,
    pack_id: str,
    *,
    target_version: str | None = None,
    version_spec: str | None = None,
) -> bool:
    """Return True iff the thick client already has an installed version of `pack_id`
    that satisfies `version_spec` and is at least `target_version` (triggering auto-upgrade
    whenever a newer COS hot-update pack such as 1.1.0 -> 1.1.1 is published).
    """
    if not isinstance(installed_packs, dict) or pack_id not in installed_packs:
        return False
    versions = _extract_installed_pack_versions(installed_packs, pack_id)
    if not versions:
        # Legacy test payloads may use `{pack_id: {}}` without version string
        return not target_version and not version_spec
    target_t = _semver_tuple(target_version) if target_version else None
    for v in versions:
        if not _version_satisfies_spec(v, version_spec):
            continue
        if target_t is not None and _semver_tuple(v) < target_t:
            continue
        return True
    return False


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

    cos_client = get_workshop_cos_client(data_dir)
    packs_map: dict[str, Any] = {}
    raw_packs = raw.get("packs") if isinstance(raw.get("packs"), dict) else {}
    for pack_id, spec in STANDARD_PACK_SPECS.items():
        saved = raw_packs.get(pack_id) if isinstance(raw_packs.get(pack_id), dict) else {}
        artifacts = saved.get("artifacts") if isinstance(saved.get("artifacts"), dict) else {}
        verified_artifacts: dict[str, Any] = {}
        for plat_key, art in artifacts.items():
            if not isinstance(art, dict):
                continue
            ver = str(art.get("version") or spec["default_version"])
            rel = str(art.get("relative_path") or "").strip()
            full: Path | None = None
            if rel:
                cand = (packs_root(data_dir) / rel).resolve()
                if str(cand).startswith(str(packs_root(data_dir))) and cand.is_file():
                    full = cand
            cos_key = str(art.get("cos_object_key") or "").strip()
            has_cos_meta = bool(cos_client is not None and cos_key and art.get("sha256") and int(art.get("size_bytes") or 0) > 0)
            if full is None and not has_cos_meta:
                continue
            verified_artifacts[plat_key] = {
                **art,
                "version": ver,
                "size_bytes": full.stat().st_size if full is not None else int(art.get("size_bytes") or 0),
                "download_path": f"/internal/agents/plugin-packs/{pack_id}/{ver}/{plat_key}",
                "storage_mode": "oss" if (cos_client is not None and cos_key) else "local_server",
            }
        saved_ver = str(saved.get("latest_version") or "").strip()
        default_ver = str(spec["default_version"])
        eff_latest = saved_ver if (saved_ver and _semver_tuple(saved_ver) >= _semver_tuple(default_ver)) else default_ver
        packs_map[pack_id] = {
            **spec,
            "latest_version": eff_latest,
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
) -> tuple[Path | None, dict[str, Any]] | None:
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
    full: Path | None = None
    if rel:
        cand = (packs_root(data_dir) / rel).resolve()
        if str(cand).startswith(str(packs_root(data_dir))) and cand.is_file():
            full = cand
    if full is not None:
        return full, art
    cos_client = get_workshop_cos_client(data_dir)
    cos_key = str(art.get("cos_object_key") or "").strip()
    if cos_client is not None and cos_key:
        return None, art
    return None


def hydrate_catalog_from_cos(
    data_dir: Path,
    *,
    pack_id: str | None = None,
    platform_key: str | None = None,
) -> dict[str, Any]:
    """Pull remote COS catalog.json or probe deterministic COS pack keys to restore local catalog metadata."""
    cos = get_workshop_cos_client(data_dir)
    catalog = load_pack_catalog(data_dir)
    if cos is None:
        return catalog

    changed = False
    # 1. Try remote catalog.json first (zero large-file downloads!)
    remote_raw = cos.get_object_bytes(_cos_pack_catalog_key(), timeout=15, max_bytes=2 * 1024 * 1024)
    if remote_raw:
        try:
            remote_doc = json.loads(remote_raw.decode("utf-8"))
            remote_packs = remote_doc.get("packs") if isinstance(remote_doc, dict) else None
            if isinstance(remote_packs, dict):
                for pid, rpack in remote_packs.items():
                    if pid not in catalog["packs"] or not isinstance(rpack, dict):
                        continue
                    target_arts = catalog["packs"][pid].setdefault("artifacts", {})
                    for pk, rart in (rpack.get("artifacts") or {}).items():
                        if not isinstance(rart, dict):
                            continue
                        if pk in target_arts and target_arts[pk].get("sha256"):
                            cur_v = _semver_tuple(str(target_arts[pk].get("version") or "0"))
                            rem_v = _semver_tuple(str(rart.get("version") or "0"))
                            if cur_v >= rem_v:
                                continue
                        ck = str(rart.get("cos_object_key") or "").strip()
                        if ck and rart.get("sha256") and int(rart.get("size_bytes") or 0) > 0:
                            ver = str(rart.get("version") or catalog["packs"][pid]["latest_version"])
                            target_arts[pk] = {
                                **rart,
                                "version": ver,
                                "platform": pk,
                                "cos_object_key": ck,
                                "storage_mode": "oss",
                                "download_path": f"/internal/agents/plugin-packs/{pid}/{ver}/{pk}",
                            }
                            catalog["packs"][pid]["ready"] = True
                            changed = True
        except Exception as exc:
            LOG.warning("Failed to parse remote COS pack catalog: %s", exc)

    # 2. If a specific pack_id is requested and still missing, probe deterministic COS object key
    if pack_id and pack_id in catalog["packs"]:
        spec = STANDARD_PACK_SPECS[pack_id]
        pack_entry = catalog["packs"][pack_id]
        ver = str(pack_entry.get("latest_version") or spec["default_version"])
        eff_plat = "noarch" if not spec.get("arch_scoped", True) else str(platform_key or current_host_platform_key())
        existing_art = (pack_entry.get("artifacts") or {}).get(eff_plat)
        need_probe = (
            not isinstance(existing_art, dict)
            or not existing_art.get("sha256")
            or _semver_tuple(str(existing_art.get("version") or "0")) < _semver_tuple(ver)
        )
        if need_probe:
            fname = f"{pack_id}-{ver}-{eff_plat}.tar.gz"
            rel = f"{pack_id}/{ver}/{fname}"
            obj_key = f"{_cos_pack_prefix()}/{pack_id}/{ver}/{eff_plat}/{fname}"
            head = cos.head_object(obj_key)
            if head and int(head.get("size_bytes") or 0) > 0:
                # Hash inside temporary dir and immediately discard so server disk never retains tarballs
                with tempfile.TemporaryDirectory(prefix="cos-probe-") as td:
                    tmp_dest = Path(td) / fname
                    if cos.download_to_file(obj_key, tmp_dest):
                        digest = _sha256_file(tmp_dest)
                        size_bytes = tmp_dest.stat().st_size
                        pack_entry.setdefault("artifacts", {})[eff_plat] = {
                            "version": ver,
                            "platform": eff_plat,
                            "filename": fname,
                            "relative_path": rel,
                            "sha256": digest,
                            "size_bytes": size_bytes,
                            "download_path": f"/internal/agents/plugin-packs/{pack_id}/{ver}/{eff_plat}",
                            "cos_object_key": obj_key,
                            "storage_mode": "oss",
                            "cos_synced_at": datetime.now(timezone.utc).isoformat(),
                            "hydrated_from_cos": True,
                        }
                        pack_entry["ready"] = True
                        changed = True

    if changed:
        save_pack_catalog(data_dir, catalog)
        try:
            _upload_catalog_json_to_cos(cos, catalog)
        except Exception as exc:
            LOG.warning("Failed to upload hydrated catalog.json to COS: %s", exc)
    return load_pack_catalog(data_dir)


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
    search_paths = [
        ("NotoSansSC-Bold.otf", Path(data_dir).resolve() / "video-runtime" / "fonts" / "NotoSansSC-Bold.otf"),
        ("NotoSansCJK-Regular.ttc", Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc")),
        ("NotoSansCJK-Bold.ttc", Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc")),
        ("NotoSansCJK-Regular.ttc", Path("/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc")),
        ("PingFang.ttc", Path("/System/Library/Fonts/PingFang.ttc")),
        ("HiraginoSansGB.ttc", Path("/System/Library/Fonts/Hiragino Sans GB.ttc")),
        ("STHeitiLight.ttc", Path("/System/Library/Fonts/STHeiti Light.ttc")),
        ("STHeitiMedium.ttc", Path("/System/Library/Fonts/STHeiti Medium.ttc")),
        ("ArialUnicode.ttf", Path("/Library/Fonts/Arial Unicode.ttf")),
        ("Songti.ttc", Path("/System/Library/Fonts/Supplemental/Songti.ttc")),
        ("msyh.ttc", Path("C:/Windows/Fonts/msyh.ttc")),
        ("simhei.ttf", Path("C:/Windows/Fonts/simhei.ttf")),
    ]
    seen_real: set[str] = set()
    for alias, p in search_paths:
        if p.is_file() and str(p.resolve()) not in seen_real and p.suffix.lower() in (".ttf", ".otf", ".ttc"):
            if p.stat().st_size <= 45 * 1024 * 1024:
                seen_real.add(str(p.resolve()))
                candidates.append((alias, p.resolve()))
                if len(candidates) >= 2:
                    return candidates

    # Fallback: query fontconfig (`fc-list :lang=zh`) on Linux/macOS when static paths found nothing
    if not candidates and shutil.which("fc-list"):
        try:
            proc = subprocess.run(
                ["fc-list", ":lang=zh", "file"],
                capture_output=True,
                text=True,
                timeout=8,
                check=False,
            )
            if proc.returncode == 0:
                for line in (proc.stdout or "").splitlines():
                    raw_path = line.split(":", 1)[0].strip()
                    if not raw_path:
                        continue
                    fp = Path(raw_path)
                    if not fp.is_file() or fp.suffix.lower() not in (".ttf", ".otf", ".ttc"):
                        continue
                    real_s = str(fp.resolve())
                    if real_s in seen_real or fp.stat().st_size > 45 * 1024 * 1024:
                        continue
                    seen_real.add(real_s)
                    candidates.append((fp.name, fp.resolve()))
                    if len(candidates) >= 2:
                        break
        except Exception:
            pass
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


def _test_pack_cache_dir() -> Path | None:
    raw = str(os.environ.get("ACQUISITION_TEST_PACK_CACHE_DIR") or "").strip()
    if not raw:
        return None
    return Path(raw)


def _link_or_copy_file(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists() or dst.is_symlink():
        dst.unlink(missing_ok=True)
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def _source_file_sig(path: Path | None) -> list[Any] | None:
    if path is None:
        return None
    try:
        resolved = path.resolve()
        st = resolved.stat()
        return [str(resolved), st.st_size, st.st_mtime_ns]
    except OSError:
        return [str(path)]


def _materialize_tar_gz(
    *,
    cache_identity: dict[str, Any] | None,
    target_archive: Path,
    write_tar: Callable[[tarfile.TarFile], None],
) -> tuple[str, int]:
    """构建标准 .tar.gz 插件包；若启用测试共享只读缓存且命中源指纹，则硬链接复用。"""
    cache_dir = _test_pack_cache_dir() if cache_identity is not None else None
    if cache_dir is None:
        target_archive.parent.mkdir(parents=True, exist_ok=True)
        tmp_archive = target_archive.with_suffix(".tar.gz.tmp")
        with tarfile.open(tmp_archive, "w:gz") as tar:
            write_tar(tar)
        tmp_archive.replace(target_archive)
        return _sha256_file(target_archive), target_archive.stat().st_size

    key = hashlib.sha256(
        json.dumps(cache_identity, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()[:24]
    archives_dir = cache_dir / "archives"
    locks_dir = cache_dir / "locks"
    archives_dir.mkdir(parents=True, exist_ok=True)
    locks_dir.mkdir(parents=True, exist_ok=True)
    cached_archive = archives_dir / f"{key}.tar.gz"
    cached_meta = archives_dir / f"{key}.json"
    lock_path = locks_dir / f"{key}.lock"

    try:
        import fcntl
    except ImportError:
        fcntl = None

    with lock_path.open("a+") as lock_fh:
        if fcntl is not None:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        try:
            if cached_archive.is_file() and cached_meta.is_file():
                try:
                    meta = json.loads(cached_meta.read_text(encoding="utf-8"))
                    digest = str(meta.get("sha256") or "")
                    size_bytes = int(meta.get("size_bytes") or 0)
                    if digest and size_bytes > 0 and cached_archive.stat().st_size == size_bytes:
                        _link_or_copy_file(cached_archive, target_archive)
                        return digest, size_bytes
                except (OSError, ValueError):
                    pass

            tmp_cached = archives_dir / f"{key}.{os.getpid()}.tmp.tar.gz"
            with tarfile.open(tmp_cached, "w:gz", compresslevel=1) as tar:
                write_tar(tar)
            digest = _sha256_file(tmp_cached)
            size_bytes = tmp_cached.stat().st_size
            try:
                os.chmod(tmp_cached, 0o444)
            except OSError:
                pass
            tmp_cached.replace(cached_archive)
            tmp_meta = archives_dir / f"{key}.{os.getpid()}.tmp.json"
            tmp_meta.write_text(
                json.dumps({"sha256": digest, "size_bytes": size_bytes}, ensure_ascii=False),
                encoding="utf-8",
            )
            tmp_meta.replace(cached_meta)
            _link_or_copy_file(cached_archive, target_archive)
            return digest, size_bytes
        finally:
            if fcntl is not None:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)


def _build_media_core_for_platform(
    data_dir: Path,
    catalog: dict[str, Any],
    plat_key: str,
    *,
    force: bool = False,
    allow_remote_fetch: bool | None = None,
    wheel_fetcher: Callable[[str, Path], None] | None = None,
) -> tuple[str, dict[str, Any] | str]:
    """Build pack-media-core for a single platform (host local or cross-platform imageio-ffmpeg wheel).

    Returns ("built", built_info) | ("skipped", label) | ("warning", msg).
    """
    plat = _validate_segment(plat_key, "platform_key")
    root = packs_root(data_dir)
    media_pack = catalog["packs"]["pack-media-core"]
    media_ver = media_pack["latest_version"]
    media_rel = f"pack-media-core/{media_ver}/pack-media-core-{media_ver}-{plat}.tar.gz"
    media_archive = root / media_rel

    existing_art = (media_pack.get("artifacts") or {}).get(plat)
    if not force and existing_art and (media_archive.is_file() or existing_art.get("cos_object_key")):
        return "skipped", f"pack-media-core@{media_ver} ({plat})"

    host_plat = current_host_platform_key()
    eff_remote = _default_allow_remote_fetch() if allow_remote_fetch is None else bool(allow_remote_fetch)
    ffmpeg_bin: Path | None = None
    ffprobe_bin: Path | None = None
    built_from = ""
    temp_dir: Path | None = None

    try:
        if plat == host_plat:
            ffmpeg_bin, ffprobe_bin = _find_host_ffmpeg_pair(data_dir)
            if ffmpeg_bin:
                built_from = str(ffmpeg_bin)

        if ffmpeg_bin is None:
            if not eff_remote and wheel_fetcher is None:
                if plat == host_plat:
                    return "warning", "当前服务器未检测到可用的 ffmpeg，暂无法自动生成 pack-media-core 插件包"
                return "warning", f"当前环境未开启跨平台远程拉取，暂跳过构建 pack-media-core ({plat})"

            wheels = _parse_uv_lock_imageio_ffmpeg_wheels()
            w_spec = wheels.get(plat)
            if not w_spec:
                return "warning", f"暂无适配平台 {plat} 的 imageio-ffmpeg 静态 wheel 清单"

            temp_dir = Path(tempfile.mkdtemp(prefix=f"pack-media-{plat}-"))
            wheel_url = w_spec["url"]
            expected_sha = w_spec["sha256"].lower()
            wheel_name = wheel_url.rsplit("/", 1)[-1] or f"imageio_ffmpeg-{plat}.whl"
            wheel_path = temp_dir / wheel_name

            fetcher = wheel_fetcher or _download_wheel_to_path
            fetcher(wheel_url, wheel_path)
            if not wheel_path.is_file():
                raise RuntimeError(f"下载 wheel 失败：文件未落盘 ({wheel_name})")
            actual_sha = _sha256_file(wheel_path)
            if expected_sha and actual_sha.lower() != expected_sha:
                raise RuntimeError(
                    f"跨平台 wheel ({wheel_name}) SHA-256 校验失败: expected={expected_sha[:12]} actual={actual_sha[:12]}"
                )
            ffmpeg_bin = _extract_ffmpeg_from_wheel(wheel_path, temp_dir, plat_key=plat)
            built_from = f"wheel:{wheel_name}"

        media_archive.parent.mkdir(parents=True, exist_ok=True)
        ext = ".exe" if plat.startswith("win") else ""
        entries: dict[str, str] = {"ffmpeg": f"bin/ffmpeg{ext}"}
        if ffprobe_bin:
            entries["ffprobe"] = f"bin/ffprobe{ext}"
        manifest = {
            "pack_id": "pack-media-core",
            "version": media_ver,
            "platform": plat,
            "entries": entries,
            "requires": [],
            "conflicts": [],
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        cache_identity = None
        if plat == host_plat and wheel_fetcher is None and temp_dir is None:
            cache_identity = {
                "pack_id": "pack-media-core",
                "version": media_ver,
                "platform": plat,
                "entries": entries,
                "ffmpeg": _source_file_sig(ffmpeg_bin),
                "ffprobe": _source_file_sig(ffprobe_bin),
            }

        def _write_media_tar(tar: tarfile.TarFile) -> None:
            _add_json_to_tar(tar, "manifest.json", manifest)
            _add_file_to_tar(tar, ffmpeg_bin, f"bin/ffmpeg{ext}", executable=True)
            if ffprobe_bin:
                _add_file_to_tar(tar, ffprobe_bin, f"bin/ffprobe{ext}", executable=True)

        digest, size_bytes = _materialize_tar_gz(
            cache_identity=cache_identity,
            target_archive=media_archive,
            write_tar=_write_media_tar,
        )
        art = {
            "version": media_ver,
            "platform": plat,
            "filename": media_archive.name,
            "relative_path": media_rel,
            "sha256": digest,
            "size_bytes": size_bytes,
            "download_path": f"/internal/agents/plugin-packs/pack-media-core/{media_ver}/{plat}",
            "built_from": built_from,
        }
        media_pack.setdefault("artifacts", {})[plat] = art
        media_pack["ready"] = True
        return "built", {
            "pack_id": "pack-media-core",
            "version": media_ver,
            "platform": plat,
            "size_bytes": size_bytes,
            "sha256": digest,
        }
    except Exception as exc:
        LOG.warning("Failed to build pack-media-core for %s: %s", plat, exc)
        return "warning", f"构建 pack-media-core ({plat}) 失败: {exc}"
    finally:
        if temp_dir is not None:
            shutil.rmtree(temp_dir, ignore_errors=True)


def _build_fonts_cjk(
    data_dir: Path,
    catalog: dict[str, Any],
    *,
    force: bool = False,
) -> tuple[str, dict[str, Any] | str]:
    root = packs_root(data_dir)
    fonts_pack = catalog["packs"]["pack-fonts-cjk"]
    fonts_ver = fonts_pack["latest_version"]
    fonts_rel = f"pack-fonts-cjk/{fonts_ver}/pack-fonts-cjk-{fonts_ver}-noarch.tar.gz"
    fonts_archive = root / fonts_rel
    existing_art = (fonts_pack.get("artifacts") or {}).get("noarch")
    if not force and existing_art and (fonts_archive.is_file() or existing_art.get("cos_object_key")):
        return "skipped", f"pack-fonts-cjk@{fonts_ver} (noarch)"

    font_files = _find_host_cjk_fonts(data_dir)
    if not font_files:
        return "warning", "当前服务器未检测到可打包的中文字体文件，暂无法自动生成 pack-fonts-cjk 插件包"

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
    cache_identity = {
        "pack_id": "pack-fonts-cjk",
        "version": fonts_ver,
        "platform": "noarch",
        "fonts": [[alias, _source_file_sig(fpath)] for alias, fpath in font_files],
    }

    def _write_fonts_tar(tar: tarfile.TarFile) -> None:
        _add_json_to_tar(tar, "manifest.json", manifest)
        for alias, fpath in font_files:
            _add_file_to_tar(tar, fpath, f"fonts/{alias}", executable=False)

    digest, size_bytes = _materialize_tar_gz(
        cache_identity=cache_identity,
        target_archive=fonts_archive,
        write_tar=_write_fonts_tar,
    )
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
    return "built", {
        "pack_id": "pack-fonts-cjk",
        "version": fonts_ver,
        "platform": "noarch",
        "size_bytes": size_bytes,
        "sha256": digest,
    }


def _find_lanshu_font_node_modules(data_dir: Path) -> Path | None:
    """Locate managed node_modules containing @fontsource-variable / @fontsource / @chinese-fonts packs."""
    candidates: list[Path] = [
        Path(data_dir).resolve() / "video-runtime" / "lanshu" / "node_modules",
    ]
    env_rt = str(os.getenv("ACQUISITION_VIDEO_RUNTIME_DIR") or "").strip()
    if env_rt:
        candidates.append(Path(env_rt).expanduser().resolve() / "lanshu" / "node_modules")
    env_ls = str(os.getenv("ACQUISITION_LANSHU_RUNTIME") or "").strip()
    if env_ls:
        candidates.append(Path(env_ls).expanduser().resolve() / "node_modules")
    candidates.append(Path.home() / ".local" / "share" / "acquisition-space" / "lanshu-runtime" / "node_modules")
    for cand in candidates:
        if (cand / "@fontsource-variable" / "noto-sans-sc" / "files").is_dir():
            return cand
    return None


def _build_fonts_web(
    data_dir: Path,
    catalog: dict[str, Any],
    *,
    force: bool = False,
) -> tuple[str, dict[str, Any] | str]:
    """Build cross-platform noarch `pack-fonts-web` archive shared by flat / markmap / lanshu client renders."""
    root = packs_root(data_dir)
    pack = catalog["packs"]["pack-fonts-web"]
    ver = pack["latest_version"]
    rel = f"pack-fonts-web/{ver}/pack-fonts-web-{ver}-noarch.tar.gz"
    archive = root / rel
    existing_art = (pack.get("artifacts") or {}).get("noarch")
    if not force and existing_art and (archive.is_file() or existing_art.get("cos_object_key")):
        return "skipped", f"pack-fonts-web@{ver} (noarch)"

    nm = _find_lanshu_font_node_modules(data_dir)
    archive.parent.mkdir(parents=True, exist_ok=True)
    tmp_archive = archive.with_suffix(".tar.gz.tmp")

    packed_keys: list[str] = []
    file_count = 0
    source_mode = "lanshu_node_modules"

    def _add_bytes(tar: tarfile.TarFile, arcname: str, data: bytes) -> None:
        info = tarfile.TarInfo(name=arcname)
        info.size = len(data)
        info.mode = 0o644
        tar.addfile(info, io.BytesIO(data))

    if nm is not None:
        from scripts.lanshu_runtime import FONT_PACKS, SMILEY_PACK

        with tarfile.open(tmp_archive, "w:gz") as tar:
            for key, pkg_rel in FONT_PACKS.items():
                src_dir = nm / pkg_rel
                files_dir = src_dir / "files"
                index_css = src_dir / "index.css"
                if not files_dir.is_dir() or not index_css.is_file():
                    continue
                css_text = index_css.read_text(encoding="utf-8", errors="ignore")
                if key == "instrument" and (src_dir / "400-italic.css").is_file():
                    css_text += "\n" + (src_dir / "400-italic.css").read_text(encoding="utf-8", errors="ignore")
                # Keep both original family name and Variable-stripped alias for flat/markmap/lanshu parity
                aliased = css_text.replace(" Variable'", "'").replace(' Variable"', '"')
                combined_css = css_text if aliased == css_text else (css_text + "\n" + aliased)
                combined_css = re.sub(r'''url\((["']?)(?:\./)?files/''', rf"url(\1/__fonts__/{key}/files/", combined_css)
                _add_bytes(tar, f"fonts/{key}/index.css", combined_css.encode("utf-8"))
                file_count += 1
                for fpath in sorted(files_dir.iterdir()):
                    if fpath.is_file() and fpath.suffix.lower() in (".woff2", ".woff", ".ttf", ".otf"):
                        _add_file_to_tar(tar, fpath, f"fonts/{key}/files/{fpath.name}", executable=False)
                        file_count += 1
                packed_keys.append(key)

            smiley_dir = nm / SMILEY_PACK
            smiley_css_path = smiley_dir / "result.css"
            if smiley_dir.is_dir() and smiley_css_path.is_file():
                s_css = smiley_css_path.read_text(encoding="utf-8", errors="ignore")
                s_css = s_css.replace("Smiley Sans Oblique", "Smiley Sans").replace('local("Smiley Sans"),', "")
                s_css = re.sub(r'''url\((["']?)(?:\./)?''', r"url(\1/__fonts__/smiley/", s_css)
                _add_bytes(tar, "fonts/smiley/index.css", s_css.encode("utf-8"))
                file_count += 1
                for fpath in sorted(smiley_dir.iterdir()):
                    if fpath.is_file() and fpath.suffix.lower() in (".woff2", ".woff", ".ttf", ".otf"):
                        _add_file_to_tar(tar, fpath, f"fonts/smiley/{fpath.name}", executable=False)
                        file_count += 1
                packed_keys.append("smiley")

            if not packed_keys:
                source_mode = "fallback_empty"
            else:
                font_catalog = {"source_mode": source_mode, "keys": packed_keys, "file_count": file_count}
                manifest = {
                    "pack_id": "pack-fonts-web",
                    "version": ver,
                    "platform": "noarch",
                    "entries": {"catalog": "fonts/catalog.json"},
                    "font_keys": packed_keys,
                    "requires": [],
                    "conflicts": [],
                    "created_at": datetime.now(timezone.utc).isoformat(),
                }
                _add_json_to_tar(tar, "fonts/catalog.json", font_catalog)
                _add_json_to_tar(tar, "manifest.json", manifest)

    if not packed_keys:
        # Lightweight fallback using host/managed CJK font so tests & bare dev hosts still build a valid pack
        cjk_fonts = _find_host_cjk_fonts(data_dir)
        if not cjk_fonts:
            tmp_archive.unlink(missing_ok=True)
            return "warning", "当前服务器未检测到 Web 字体包或可用中文字体，暂无法自动生成 pack-fonts-web"
        source_mode = "host_cjk_fallback"
        alias, primary_path = cjk_fonts[0]
        ext = primary_path.suffix.lower()
        fmt = "opentype" if ext == ".otf" else ("woff2" if ext == ".woff2" else "truetype")
        css_sans = (
            f'@font-face {{ font-family: "Noto Sans SC Variable"; font-style: normal; font-weight: 100 900; '
            f'font-display: block; src: url("/__fonts__/sans/files/{alias}") format("{fmt}"); }}\n'
            f'@font-face {{ font-family: "Noto Sans SC"; font-style: normal; font-weight: 100 900; '
            f'font-display: block; src: url("/__fonts__/sans/files/{alias}") format("{fmt}"); }}\n'
        )
        css_serif = (
            f'@font-face {{ font-family: "Noto Serif SC"; font-style: normal; font-weight: 100 900; '
            f'font-display: block; src: url("/__fonts__/sans/files/{alias}") format("{fmt}"); }}\n'
        )
        packed_keys = ["sans", "serif"]
        with tarfile.open(tmp_archive, "w:gz") as tar:
            _add_file_to_tar(tar, primary_path, f"fonts/sans/files/{alias}", executable=False)
            _add_bytes(tar, "fonts/sans/index.css", css_sans.encode("utf-8"))
            _add_bytes(tar, "fonts/serif/index.css", css_serif.encode("utf-8"))
            file_count = 3
            font_catalog = {"source_mode": source_mode, "keys": packed_keys, "file_count": file_count}
            manifest = {
                "pack_id": "pack-fonts-web",
                "version": ver,
                "platform": "noarch",
                "entries": {"catalog": "fonts/catalog.json"},
                "font_keys": packed_keys,
                "requires": [],
                "conflicts": [],
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            _add_json_to_tar(tar, "fonts/catalog.json", font_catalog)
            _add_json_to_tar(tar, "manifest.json", manifest)

    tmp_archive.replace(archive)
    digest = _sha256_file(archive)
    size_bytes = archive.stat().st_size
    art = {
        "version": ver,
        "platform": "noarch",
        "filename": archive.name,
        "relative_path": rel,
        "sha256": digest,
        "size_bytes": size_bytes,
        "download_path": f"/internal/agents/plugin-packs/pack-fonts-web/{ver}/noarch",
        "font_keys": packed_keys,
        "source_mode": source_mode,
        "file_count": file_count,
    }
    pack.setdefault("artifacts", {})["noarch"] = art
    pack["ready"] = True
    return "built", {
        "pack_id": "pack-fonts-web",
        "version": ver,
        "platform": "noarch",
        "size_bytes": size_bytes,
        "sha256": digest,
        "font_keys": packed_keys,
    }


def build_markmap_timeline_browser_js() -> str | None:
    """Wrap upstream `scripts/markmap_upstream/scripts/build_timeline.mjs` into a pure-browser V8 function."""
    repo_root = Path(__file__).resolve().parents[3]
    src = repo_root / "scripts" / "markmap_upstream" / "scripts" / "build_timeline.mjs"
    if not src.is_file():
        return None
    raw = src.read_text(encoding="utf-8")
    start_marker = "const W = 1920, H = 1080, FPS = 30;"
    end_marker = "fs.writeFileSync(path.join(rootDir, 'video', 'timeline.json')"
    s_idx = raw.find(start_marker)
    e_idx = raw.find(end_marker)
    if s_idx < 0 or e_idx < 0 or e_idx <= s_idx:
        return None
    body = raw[s_idx:e_idx].strip()
    return (
        "// Auto-wrapped from scripts/markmap_upstream/scripts/build_timeline.mjs for zero-Node client Chrome CDP\n"
        "window.__buildMarkmapTimeline = function(layout, timing, sb) {\n"
        + body
        + "\n  return timeline;\n};\n"
    )


def _build_audio_assets(
    data_dir: Path,
    catalog: dict[str, Any],
    *,
    force: bool = False,
) -> tuple[str, dict[str, Any] | str]:
    """Build cross-platform `pack-audio-assets` (noarch): shared BGM + pure-Python flat SFX renderer."""
    root = packs_root(data_dir)
    audio_pack = catalog["packs"]["pack-audio-assets"]
    audio_ver = audio_pack["latest_version"]
    audio_rel = f"pack-audio-assets/{audio_ver}/pack-audio-assets-{audio_ver}-noarch.tar.gz"
    audio_archive = root / audio_rel
    existing_art = (audio_pack.get("artifacts") or {}).get("noarch")
    if not force and existing_art and (audio_archive.is_file() or existing_art.get("cos_object_key")):
        return "skipped", f"pack-audio-assets@{audio_ver} (noarch)"

    repo_root = Path(__file__).resolve().parents[3]
    bgm_file = repo_root / "scripts" / "flat_upstream" / "bgm" / "relax_science.m4a"
    sfx_dir = repo_root / "scripts" / "flat_upstream" / "sfx"
    sfx_renderer = sfx_dir / "render_sfx.py"
    entries: dict[str, str] = {}
    asset_files: list[tuple[Path, str]] = []
    if bgm_file.is_file():
        entries["flat_bgm"] = "bgm/relax_science.m4a"
        asset_files.append((bgm_file, "bgm/relax_science.m4a"))
    if sfx_renderer.is_file():
        entries["flat_sfx_renderer"] = "sfx/render_sfx.py"
        asset_files.append((sfx_renderer, "sfx/render_sfx.py"))
        synth_dir = sfx_dir / "synth"
        if synth_dir.is_dir():
            for py_f in sorted(synth_dir.glob("*.py")):
                asset_files.append((py_f, f"sfx/synth/{py_f.name}"))
    if not asset_files:
        return "warning", "未找到平涂矢量共享 BGM 或音效合成脚本，跳过 pack-audio-assets 构建"

    audio_archive.parent.mkdir(parents=True, exist_ok=True)
    manifest = {
        "pack_id": "pack-audio-assets",
        "version": audio_ver,
        "platform": "noarch",
        "entries": entries,
        "requires": [],
        "conflicts": [],
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    cache_identity = {
        "pack_id": "pack-audio-assets",
        "version": audio_ver,
        "platform": "noarch",
        "files": [(rel, _sha256_file(src)) for src, rel in asset_files],
    }

    def _write_audio_tar(tar: tarfile.TarFile) -> None:
        _add_json_to_tar(tar, "manifest.json", manifest)
        for src_p, arc_rel in asset_files:
            tar.add(str(src_p), arcname=arc_rel)

    digest, size_bytes = _materialize_tar_gz(
        cache_identity=cache_identity,
        target_archive=audio_archive,
        write_tar=_write_audio_tar,
    )
    art = {
        "version": audio_ver,
        "platform": "noarch",
        "filename": audio_archive.name,
        "relative_path": audio_rel,
        "sha256": digest,
        "size_bytes": size_bytes,
        "download_path": f"/internal/agents/plugin-packs/pack-audio-assets/{audio_ver}/noarch",
    }
    audio_pack.setdefault("artifacts", {})["noarch"] = art
    audio_pack["ready"] = True
    return "built", {
        "pack_id": "pack-audio-assets",
        "version": audio_ver,
        "platform": "noarch",
        "size_bytes": size_bytes,
        "sha256": digest,
    }


def _build_asr_local_for_platform(
    data_dir: Path,
    catalog: dict[str, Any],
    plat_key: str,
    *,
    force: bool = False,
) -> tuple[str, dict[str, Any] | str]:
    """Package host/cached whisper.cpp CLI + GGML quantized model into `pack-asr-local` when available."""
    root = packs_root(data_dir)
    asr_pack = catalog["packs"]["pack-asr-local"]
    asr_ver = asr_pack["latest_version"]
    asr_rel = f"pack-asr-local/{asr_ver}/pack-asr-local-{asr_ver}-{plat_key}.tar.gz"
    asr_archive = root / asr_rel
    existing_art = (asr_pack.get("artifacts") or {}).get(plat_key)
    if not force and existing_art and (asr_archive.is_file() or existing_art.get("cos_object_key")):
        return "skipped", f"pack-asr-local@{asr_ver} ({plat_key})"

    if plat_key != current_host_platform_key():
        return "warning", f"pack-asr-local 暂仅从同平台宿主机打包 ({plat_key})"

    cli_cand: Path | None = None
    for name in ("whisper-cli", "whisper-cpp", "whisper"):
        found = shutil.which(name)
        if found and Path(found).is_file():
            cli_cand = Path(found).resolve()
            break
    if cli_cand is None:
        return "warning", "宿主机未安装 whisper-cli（whisper.cpp），跳过 pack-asr-local 构建（未安装时端侧自动降级句级插值）"

    model_cand: Path | None = None
    search_dirs = [
        Path(data_dir) / "asr-models",
        Path.home() / ".cache" / "whisper.cpp",
        Path.home() / ".cache" / "whisper",
        Path("/opt/homebrew/share/whisper-cpp"),
        Path("/usr/local/share/whisper-cpp"),
    ]
    for sdir in search_dirs:
        if not sdir.is_dir():
            continue
        for pat in ("ggml-small*.bin", "ggml-base*.bin", "ggml-medium*.bin", "ggml-tiny*.bin"):
            hits = sorted(sdir.glob(pat))
            if hits:
                model_cand = hits[0]
                break
        if model_cand is not None:
            break
    if model_cand is None or not model_cand.is_file():
        return "warning", "未找到本地 GGML 量化语音模型（ggml-small/base.bin），跳过 pack-asr-local 构建"

    asr_archive.parent.mkdir(parents=True, exist_ok=True)
    bin_ext = ".exe" if plat_key.startswith("windows") else ""
    cli_arc = f"bin/whisper-cli{bin_ext}"
    model_arc = f"models/{model_cand.name}"
    manifest = {
        "pack_id": "pack-asr-local",
        "version": asr_ver,
        "platform": plat_key,
        "entries": {"whisper_cli": cli_arc, "model": model_arc},
        "requires": [],
        "conflicts": [],
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    cache_identity = {
        "pack_id": "pack-asr-local",
        "version": asr_ver,
        "platform": plat_key,
        "cli_sha": _sha256_file(cli_cand),
        "model_sha": _sha256_file(model_cand),
    }

    def _write_asr_tar(tar: tarfile.TarFile) -> None:
        _add_json_to_tar(tar, "manifest.json", manifest)
        tar.add(str(cli_cand), arcname=cli_arc)
        tar.add(str(model_cand), arcname=model_arc)

    digest, size_bytes = _materialize_tar_gz(
        cache_identity=cache_identity,
        target_archive=asr_archive,
        write_tar=_write_asr_tar,
    )
    art = {
        "version": asr_ver,
        "platform": plat_key,
        "filename": asr_archive.name,
        "relative_path": asr_rel,
        "sha256": digest,
        "size_bytes": size_bytes,
        "download_path": f"/internal/agents/plugin-packs/pack-asr-local/{asr_ver}/{plat_key}",
    }
    asr_pack.setdefault("artifacts", {})[plat_key] = art
    asr_pack["ready"] = True
    return "built", {
        "pack_id": "pack-asr-local",
        "version": asr_ver,
        "platform": plat_key,
        "size_bytes": size_bytes,
        "sha256": digest,
    }


def _build_web_render(
    data_dir: Path,
    catalog: dict[str, Any],
    *,
    force: bool = False,
) -> tuple[str, dict[str, Any] | str]:
    root = packs_root(data_dir)
    web_pack = catalog["packs"]["pack-web-render"]
    web_ver = web_pack["latest_version"]
    web_rel = f"pack-web-render/{web_ver}/pack-web-render-{web_ver}-noarch.tar.gz"
    web_archive = root / web_rel
    existing_art = (web_pack.get("artifacts") or {}).get("noarch")
    if (
        not force
        and existing_art
        and str(existing_art.get("version") or "") == str(web_ver)
        and (web_archive.is_file() or existing_art.get("cos_object_key"))
    ):
        return "skipped", f"pack-web-render@{web_ver} (noarch)"

    web_archive.parent.mkdir(parents=True, exist_ok=True)
    repo_root = Path(__file__).resolve().parents[3]
    signed_dir = Path(__file__).resolve().parent / "signed_plugins"
    mm_tl_js = build_markmap_timeline_browser_js()
    mm_player_core = repo_root / "scripts" / "markmap_upstream" / "scripts" / "player_core.js"
    mm_browser_render = signed_dir / "markmap_browser_render.js"
    web_rules_py = signed_dir / "web_engine_rules.py"
    entries: dict[str, str] = {"driver_spec": "driver.json"}
    file_hashes: dict[str, str] = {}
    allowed_entrypoints: list[str] = []
    if mm_tl_js:
        entries["markmap_build_timeline_js"] = "markmap/build_timeline_browser.js"
        file_hashes["markmap/build_timeline_browser.js"] = hashlib.sha256(mm_tl_js.encode("utf-8")).hexdigest()
    if mm_player_core.is_file():
        entries["markmap_player_core_js"] = "markmap/player_core.js"
        file_hashes["markmap/player_core.js"] = _sha256_file(mm_player_core)
    if mm_browser_render.is_file():
        entries["markmap_browser_render_js"] = "markmap/markmap_browser_render.js"
        file_hashes["markmap/markmap_browser_render.js"] = _sha256_file(mm_browser_render)
    if web_rules_py.is_file():
        entries["web_engine_rules_py"] = "rules/web_engine_rules.py"
        file_hashes["rules/web_engine_rules.py"] = _sha256_file(web_rules_py)
        allowed_entrypoints.extend([
            "rules/web_engine_rules.py:solve_markmap",
            "rules/web_engine_rules.py:build_presenter_overlay_html",
        ])

    manifest = {
        "pack_id": "pack-web-render",
        "version": web_ver,
        "platform": "noarch",
        "min_browser_major": 120,
        "driver": "headless_chrome_cdp",
        "entries": entries,
        "allowed_entrypoints": allowed_entrypoints,
        "file_hashes": file_hashes,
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
    cache_identity = {
        "pack_id": "pack-web-render",
        "version": web_ver,
        "platform": "noarch",
        "driver_cfg": driver_cfg,
        "file_hashes": file_hashes,
    }

    def _write_web_tar(tar: tarfile.TarFile) -> None:
        _add_json_to_tar(tar, "manifest.json", manifest)
        _add_json_to_tar(tar, "driver.json", driver_cfg)
        if mm_tl_js:
            raw_tl = mm_tl_js.encode("utf-8")
            ti = tarfile.TarInfo(name="markmap/build_timeline_browser.js")
            ti.size = len(raw_tl)
            ti.mtime = 0
            tar.addfile(ti, io.BytesIO(raw_tl))
        if mm_player_core.is_file():
            tar.add(str(mm_player_core), arcname="markmap/player_core.js")
        if mm_browser_render.is_file():
            tar.add(str(mm_browser_render), arcname="markmap/markmap_browser_render.js")
        if web_rules_py.is_file():
            tar.add(str(web_rules_py), arcname="rules/web_engine_rules.py")

    digest, size_bytes = _materialize_tar_gz(
        cache_identity=cache_identity,
        target_archive=web_archive,
        write_tar=_write_web_tar,
    )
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
    return "built", {
        "pack_id": "pack-web-render",
        "version": web_ver,
        "platform": "noarch",
        "size_bytes": size_bytes,
        "sha256": digest,
    }


def _build_pixel_jaycen(
    data_dir: Path,
    catalog: dict[str, Any],
    *,
    force: bool = False,
) -> tuple[str, dict[str, Any] | str]:
    """Build cross-platform noarch `pack-pixel-jaycen` bundling Jaycen v5 upstream + pixel_video engine."""
    root = packs_root(data_dir)
    pj_pack = catalog["packs"]["pack-pixel-jaycen"]
    pj_ver = pj_pack["latest_version"]
    pj_rel = f"pack-pixel-jaycen/{pj_ver}/pack-pixel-jaycen-{pj_ver}-noarch.tar.gz"
    pj_archive = root / pj_rel

    repo_root = Path(__file__).resolve().parents[3]
    scripts_dir = repo_root / "scripts"
    core_files = [
        "pixel_video.py",
        "pixkit.py",
        "jaycen_bridge.py",
        "content_objects.py",
        "video_schemes.py",
        "video_story.py",
        "video_validation.py",
        "pyav_media.py",
    ]
    files_to_pack: list[tuple[Path, str]] = []
    for fname in core_files:
        fp = scripts_dir / fname
        if fp.is_file():
            files_to_pack.append((fp, f"scripts/{fname}"))

    upstream_dir = scripts_dir / "jaycen_upstream"
    if upstream_dir.is_dir():
        for fp in sorted(upstream_dir.rglob("*")):
            if fp.is_symlink() or not fp.is_file():
                continue
            if "__pycache__" in fp.parts or fp.name in (".DS_Store",) or fp.suffix == ".pyc":
                continue
            rel_up = fp.relative_to(scripts_dir).as_posix()
            files_to_pack.append((fp, f"scripts/{rel_up}"))

    if not any(arc == "scripts/pixel_video.py" for _, arc in files_to_pack):
        return "warning", "未找到 scripts/pixel_video.py，跳过构建 pack-pixel-jaycen"

    signed_entry = Path(__file__).resolve().parent / "signed_plugins" / "pixel_jaycen_entry.py"
    if signed_entry.is_file():
        files_to_pack.append((signed_entry, "scripts/pixel_jaycen_entry.py"))

    file_hashes = {arc: _sha256_file(fp) for fp, arc in files_to_pack}
    source_sig = hashlib.sha256(json.dumps(file_hashes, sort_keys=True).encode("utf-8")).hexdigest()[:16]

    existing_art = (pj_pack.get("artifacts") or {}).get("noarch")
    if (
        not force
        and existing_art
        and str(existing_art.get("version") or "") == str(pj_ver)
        and existing_art.get("source_sig") == source_sig
        and (pj_archive.is_file() or existing_art.get("cos_object_key"))
    ):
        return "skipped", f"pack-pixel-jaycen@{pj_ver} (noarch)"

    pj_archive.parent.mkdir(parents=True, exist_ok=True)
    manifest = {
        "pack_id": "pack-pixel-jaycen",
        "version": pj_ver,
        "platform": "noarch",
        "source_sig": source_sig,
        "entries": {
            "pixel_video_script": "scripts/pixel_video.py",
            "pixkit_script": "scripts/pixkit.py",
            "signed_entry": "scripts/pixel_jaycen_entry.py",
            "scripts_dir": "scripts",
            "skill_root": ".",
        },
        "allowed_entrypoints": ["scripts/pixel_jaycen_entry.py:render"] if signed_entry.is_file() else [],
        "file_hashes": file_hashes,
        "requires": ["pack-media-core"],
        "conflicts": [],
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    cache_identity = {
        "pack_id": "pack-pixel-jaycen",
        "version": pj_ver,
        "platform": "noarch",
        "source_sig": source_sig,
    }

    def _write_pixel_tar(tar: tarfile.TarFile) -> None:
        _add_json_to_tar(tar, "manifest.json", manifest)
        # Ensure `scripts/__init__.py` exists inside pack so relative imports work cleanly
        init_bytes = b""
        ti = tarfile.TarInfo(name="scripts/__init__.py")
        ti.size = len(init_bytes)
        ti.mtime = 0
        tar.addfile(ti, io.BytesIO(init_bytes))
        for fp, arc in files_to_pack:
            tar.add(str(fp), arcname=arc)

    digest, size_bytes = _materialize_tar_gz(
        cache_identity=cache_identity,
        target_archive=pj_archive,
        write_tar=_write_pixel_tar,
    )
    art = {
        "version": pj_ver,
        "platform": "noarch",
        "source_sig": source_sig,
        "filename": pj_archive.name,
        "relative_path": pj_rel,
        "sha256": digest,
        "size_bytes": size_bytes,
        "download_path": f"/internal/agents/plugin-packs/pack-pixel-jaycen/{pj_ver}/noarch",
    }
    pj_pack.setdefault("artifacts", {})["noarch"] = art
    pj_pack["ready"] = True
    return "built", {
        "pack_id": "pack-pixel-jaycen",
        "version": pj_ver,
        "platform": "noarch",
        "source_sig": source_sig,
        "size_bytes": size_bytes,
        "sha256": digest,
    }


def _chrome_shell_download_urls(plat_key: str, *, version: str | None = None) -> tuple[str, list[str]]:
    cft_plat = CFT_PLATFORM_MAP.get(plat_key)
    if not cft_plat:
        return "", []
    ver = str(version or os.getenv("WORKSHOP_CHROME_SHELL_VERSION") or DEFAULT_CHROME_SHELL_VERSION).strip()
    fname = f"chrome-headless-shell-{cft_plat}.zip"
    urls: list[str] = []
    custom_mirror = str(os.getenv("WORKSHOP_CHROME_SHELL_MIRROR") or "").strip().rstrip("/")
    if custom_mirror:
        urls.append(f"{custom_mirror}/{ver}/{cft_plat}/{fname}")
    # Prefer npmmirror CDN first (fast & reliable in China), fallback to official Google Chrome for Testing storage
    urls.append(f"https://registry.npmmirror.com/-/binary/chrome-for-testing/{ver}/{cft_plat}/{fname}")
    urls.append(f"https://storage.googleapis.com/chrome-for-testing-public/{ver}/{cft_plat}/{fname}")
    return ver, urls


def _repack_browser_shell_zip_to_tar(
    zip_path: Path,
    tar_path: Path,
    *,
    pack_version: str,
    chrome_version: str,
    plat_key: str,
) -> dict[str, Any]:
    """Repack a Chrome for Testing chrome-headless-shell zip into a symlink-free isolated plugin tar.gz."""
    is_win = plat_key.startswith("win")
    expected_bin_name = "chrome-headless-shell.exe" if is_win else "chrome-headless-shell"
    main_bin_rel = ""
    file_count = 0

    tmp_archive = tar_path.with_suffix(".tar.gz.tmp")
    tar_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "r") as zf:
        entries_to_pack: list[tuple[zipfile.ZipInfo, str, bool]] = []
        for zi in zf.infolist():
            norm = zi.filename.replace("\\", "/").lstrip("/")
            if not norm or norm.endswith("/"):
                continue
            # Skip symlinks (PluginManager._safe_extract_tar_gz forbids symlinks for security)
            unix_type = (zi.external_attr >> 16) & 0o170000
            if unix_type == 0o120000:
                continue
            parts = [p for p in norm.split("/") if p and p != "."]
            if not parts or ".." in parts:
                continue
            # Strip top-level chrome-headless-shell-<cft_plat>/ folder if present
            if len(parts) > 1 and parts[0].startswith("chrome-headless-shell"):
                parts = parts[1:]
            rel_path = "shell/" + "/".join(parts)
            base_low = parts[-1].lower()
            unix_mode = (zi.external_attr >> 16) & 0o777
            is_main = base_low == expected_bin_name and len(parts) == 1
            is_exec = bool(
                is_main
                or (unix_mode & 0o111)
                or base_low.endswith((".exe", ".dylib", ".so", ".dll"))
            )
            if is_main:
                main_bin_rel = rel_path
            entries_to_pack.append((zi, rel_path, is_exec))

        if not main_bin_rel:
            # Fallback: allow nested main binary if archive layout differs
            for _, rel_path, _ in entries_to_pack:
                if rel_path.rsplit("/", 1)[-1].lower() == expected_bin_name:
                    main_bin_rel = rel_path
                    break
        if not main_bin_rel:
            raise RuntimeError(f"chrome-headless-shell 压缩包中未找到主程序 {expected_bin_name}")

        manifest = {
            "pack_id": "pack-browser-shell",
            "version": pack_version,
            "platform": plat_key,
            "chrome_version": chrome_version,
            "entries": {"browser_bin": main_bin_rel},
            "requires": [],
            "conflicts": [],
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        with tarfile.open(tmp_archive, "w:gz") as tar:
            _add_json_to_tar(tar, "manifest.json", manifest)
            for zi, rel_path, is_exec in entries_to_pack:
                info = tarfile.TarInfo(name=rel_path)
                info.size = zi.file_size
                info.mode = 0o755 if is_exec else 0o644
                with zf.open(zi, "r") as src_fh:
                    tar.addfile(info, src_fh)
                file_count += 1

    tmp_archive.replace(tar_path)
    return {"manifest": manifest, "file_count": file_count, "browser_bin": main_bin_rel}


def _build_browser_shell_for_platform(
    data_dir: Path,
    catalog: dict[str, Any],
    plat_key: str,
    *,
    force: bool = False,
    allow_remote_fetch: bool | None = None,
    archive_fetcher: Callable[[str, Path], None] | None = None,
) -> tuple[str, dict[str, Any] | str]:
    """Download & repack official Chrome for Testing chrome-headless-shell for a target platform."""
    plat = _validate_segment(plat_key, "platform_key")
    root = packs_root(data_dir)
    pack = catalog["packs"]["pack-browser-shell"]
    ver = pack["latest_version"]
    rel = f"pack-browser-shell/{ver}/pack-browser-shell-{ver}-{plat}.tar.gz"
    archive = root / rel

    existing_art = (pack.get("artifacts") or {}).get(plat)
    if not force and existing_art and (archive.is_file() or existing_art.get("cos_object_key")):
        return "skipped", f"pack-browser-shell@{ver} ({plat})"

    eff_remote = _default_allow_remote_fetch() if allow_remote_fetch is None else bool(allow_remote_fetch)
    if not eff_remote and archive_fetcher is None:
        return "warning", f"当前环境未开启远程拉取，暂跳过构建 pack-browser-shell ({plat})"

    chrome_ver, urls = _chrome_shell_download_urls(plat)
    if not urls:
        return "warning", f"暂无适配平台 {plat} 的 chrome-headless-shell 下载源"

    temp_dir = Path(tempfile.mkdtemp(prefix=f"pack-browser-{plat}-"))
    try:
        zip_path = temp_dir / f"chrome-headless-shell-{plat}.zip"
        last_err: Exception | None = None
        used_url = ""
        fetcher = archive_fetcher or (lambda u, d: _download_wheel_to_path(u, d, timeout=300))
        for cand_url in urls:
            try:
                fetcher(cand_url, zip_path)
                if zip_path.is_file() and zip_path.stat().st_size > 100:
                    used_url = cand_url
                    break
            except Exception as exc:
                last_err = exc
                zip_path.unlink(missing_ok=True)
        if not used_url:
            raise RuntimeError(f"下载 chrome-headless-shell ({plat}) 失败: {last_err}")

        repack_info = _repack_browser_shell_zip_to_tar(
            zip_path,
            archive,
            pack_version=ver,
            chrome_version=chrome_ver,
            plat_key=plat,
        )
        digest = _sha256_file(archive)
        size_bytes = archive.stat().st_size
        art = {
            "version": ver,
            "platform": plat,
            "chrome_version": chrome_ver,
            "filename": archive.name,
            "relative_path": rel,
            "sha256": digest,
            "size_bytes": size_bytes,
            "download_path": f"/internal/agents/plugin-packs/pack-browser-shell/{ver}/{plat}",
            "built_from": used_url,
            "file_count": repack_info["file_count"],
        }
        pack.setdefault("artifacts", {})[plat] = art
        pack["ready"] = True
        return "built", {
            "pack_id": "pack-browser-shell",
            "version": ver,
            "platform": plat,
            "chrome_version": chrome_ver,
            "size_bytes": size_bytes,
            "sha256": digest,
        }
    except Exception as exc:
        LOG.warning("Failed to build pack-browser-shell for %s: %s", plat, exc)
        return "warning", f"构建 pack-browser-shell ({plat}) 失败: {exc}"
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def _allow_runtime_pack_build(data_dir: Path, explicit: bool | None) -> bool:
    """When COS is active in production, NEVER build/download tool packs on-demand during user requests."""
    if explicit is not None:
        return bool(explicit)
    raw = os.getenv("WORKSHOP_ALLOW_RUNTIME_PACK_BUILD")
    if raw is not None and raw.strip() != "":
        return raw.strip().lower() not in ("0", "false", "no", "off")
    # Production with COS enabled: strictly require pre-uploaded COS packs (zero runtime downloads)
    if get_workshop_cos_client(data_dir) is not None:
        return False
    return True


def ensure_pack_artifact(
    data_dir: Path,
    pack_id: str,
    platform_key: str,
    *,
    allow_remote_fetch: bool | None = None,
    wheel_fetcher: Callable[[str, Path], None] | None = None,
    allow_runtime_build: bool | None = None,
) -> dict[str, Any] | None:
    """Ensure a pack artifact descriptor exists for `(pack_id, platform_key)`.

    When COS is configured, resolves ONLY from local catalog metadata or COS `catalog.json` hydration
    and NEVER downloads/builds tool packs on the fly during user requests unless `allow_runtime_build=True`.
    """
    spec = STANDARD_PACK_SPECS.get(pack_id)
    if not spec:
        return None
    eff_plat = "noarch" if not spec.get("arch_scoped", True) else str(platform_key or current_host_platform_key())

    # 1. Fast path: already in catalog AND matches latest_version
    catalog = load_pack_catalog(data_dir)
    pack_entry = (catalog.get("packs") or {}).get(pack_id) or {}
    latest_ver = str(pack_entry.get("latest_version") or spec["default_version"])
    arts = pack_entry.get("artifacts") or {}
    found = arts.get(eff_plat) or arts.get("noarch")
    if found and _semver_tuple(str(found.get("version") or "0")) >= _semver_tuple(latest_ver):
        return found

    if spec.get("optional_only") or not spec.get("buildable", True):
        return found

    lock = _get_ensure_lock(data_dir, pack_id, eff_plat)
    with lock:
        # 2. Re-check inside lock
        catalog = load_pack_catalog(data_dir)
        pack_entry = (catalog.get("packs") or {}).get(pack_id) or {}
        latest_ver = str(pack_entry.get("latest_version") or spec["default_version"])
        arts = pack_entry.get("artifacts") or {}
        found = arts.get(eff_plat) or arts.get("noarch")
        if found and _semver_tuple(str(found.get("version") or "0")) >= _semver_tuple(latest_ver):
            return found

        # 3. Try hydrating metadata from COS (zero large-file downloads to server disk)
        catalog = hydrate_catalog_from_cos(data_dir, pack_id=pack_id, platform_key=eff_plat)
        pack_entry = (catalog.get("packs") or {}).get(pack_id) or {}
        arts = pack_entry.get("artifacts") or {}
        found = arts.get(eff_plat) or arts.get("noarch")
        if found and _semver_tuple(str(found.get("version") or "0")) >= _semver_tuple(latest_ver):
            return found

        # 4. Guardrail: refuse runtime download/build when COS is active unless explicitly requested
        if not _allow_runtime_pack_build(data_dir, allow_runtime_build):
            LOG.warning(
                "Refusing runtime pack build for %s (%s): COS is active; pre-upload pack via prebuild_cos_packs CLI.",
                pack_id,
                eff_plat,
            )
            return None

        # 5. Offline dev/test or explicit admin prebuild
        if pack_id == "pack-media-core":
            status, _ = _build_media_core_for_platform(
                data_dir,
                catalog,
                eff_plat,
                force=False,
                allow_remote_fetch=allow_remote_fetch,
                wheel_fetcher=wheel_fetcher,
            )
        elif pack_id == "pack-browser-shell":
            status, _ = _build_browser_shell_for_platform(
                data_dir,
                catalog,
                eff_plat,
                force=False,
                allow_remote_fetch=allow_remote_fetch,
                archive_fetcher=wheel_fetcher,
            )
        elif pack_id == "pack-fonts-cjk":
            status, _ = _build_fonts_cjk(data_dir, catalog, force=False)
        elif pack_id == "pack-fonts-web":
            status, _ = _build_fonts_web(data_dir, catalog, force=False)
        elif pack_id == "pack-audio-assets":
            status, _ = _build_audio_assets(data_dir, catalog, force=False)
        elif pack_id == "pack-web-render":
            status, _ = _build_web_render(data_dir, catalog, force=False)
        elif pack_id == "pack-pixel-jaycen":
            status, _ = _build_pixel_jaycen(data_dir, catalog, force=False)
        elif pack_id == "pack-asr-local":
            status, _ = _build_asr_local_for_platform(data_dir, catalog, eff_plat, force=False)
        else:
            status = "warning"

        if status == "built":
            save_pack_catalog(data_dir, catalog)
            try:
                sync_packs_to_cos(data_dir, force=False, prune_local_after_upload=True)
            except Exception as exc:
                LOG.warning("Auto-sync to COS after pack build failed (%s/%s): %s", pack_id, eff_plat, exc)
            catalog = load_pack_catalog(data_dir)
            arts = (catalog.get("packs") or {}).get(pack_id, {}).get("artifacts") or {}
            return arts.get(eff_plat) or arts.get("noarch")
        return None


def bootstrap_host_packs(
    data_dir: Path,
    *,
    force: bool = False,
    target_platforms: list[str] | tuple[str, ...] | None = None,
    include_cross_platform: bool = True,
    include_browser_shell: bool = False,
    allow_remote_fetch: bool | None = None,
    wheel_fetcher: Callable[[str, Path], None] | None = None,
) -> dict[str, Any]:
    """Build plugin packs for host + standard client platforms into `<data_dir>/plugin-packs/` and sync to COS."""
    # First merge anything already synced in COS so we don't needlessly re-download/rebuild
    catalog = hydrate_catalog_from_cos(data_dir) if not force else load_pack_catalog(data_dir)
    host_plat = current_host_platform_key()
    eff_remote = _default_allow_remote_fetch() if allow_remote_fetch is None else bool(allow_remote_fetch)

    if target_platforms:
        platforms_to_build = list(dict.fromkeys([_validate_segment(p, "platform") for p in target_platforms if str(p or "").strip()]))
    elif include_cross_platform and (eff_remote or wheel_fetcher is not None):
        platforms_to_build = list(dict.fromkeys([host_plat, *DEFAULT_CLIENT_PLATFORMS]))
    else:
        platforms_to_build = [host_plat]

    built: list[dict[str, Any]] = []
    skipped: list[str] = []
    warnings: list[str] = []

    # 1. pack-media-core across target platforms
    for plat in platforms_to_build:
        status, info = _build_media_core_for_platform(
            data_dir,
            catalog,
            plat,
            force=force,
            allow_remote_fetch=eff_remote,
            wheel_fetcher=wheel_fetcher,
        )
        if status == "built" and isinstance(info, dict):
            built.append(info)
        elif status == "skipped" and isinstance(info, str):
            skipped.append(info)
        elif status == "warning" and isinstance(info, str):
            warnings.append(info)

    # 2. pack-fonts-cjk (noarch)
    st_f, info_f = _build_fonts_cjk(data_dir, catalog, force=force)
    if st_f == "built" and isinstance(info_f, dict):
        built.append(info_f)
    elif st_f == "skipped" and isinstance(info_f, str):
        skipped.append(info_f)
    elif st_f == "warning" and isinstance(info_f, str):
        warnings.append(info_f)

    # 2b. pack-fonts-web (noarch, shared by flat/markmap/lanshu client rendering)
    st_fw, info_fw = _build_fonts_web(data_dir, catalog, force=force)
    if st_fw == "built" and isinstance(info_fw, dict):
        built.append(info_fw)
    elif st_fw == "skipped" and isinstance(info_fw, str):
        skipped.append(info_fw)
    elif st_fw == "warning" and isinstance(info_fw, str):
        warnings.append(info_fw)

    # 2c. pack-audio-assets (noarch, shared BGM + pure-Python SFX renderer for client-side mixing)
    st_aa, info_aa = _build_audio_assets(data_dir, catalog, force=force)
    if st_aa == "built" and isinstance(info_aa, dict):
        built.append(info_aa)
    elif st_aa == "skipped" and isinstance(info_aa, str):
        skipped.append(info_aa)
    elif st_aa == "warning" and isinstance(info_aa, str):
        warnings.append(info_aa)

    # 3. pack-web-render (noarch)
    st_w, info_w = _build_web_render(data_dir, catalog, force=force)
    if st_w == "built" and isinstance(info_w, dict):
        built.append(info_w)
    elif st_w == "skipped" and isinstance(info_w, str):
        skipped.append(info_w)
    elif st_w == "warning" and isinstance(info_w, str):
        warnings.append(info_w)

    # 3a. pack-pixel-jaycen (noarch, authentic Jaycen v5 pixel video soul pack)
    st_pj, info_pj = _build_pixel_jaycen(data_dir, catalog, force=force)
    if st_pj == "built" and isinstance(info_pj, dict):
        built.append(info_pj)
    elif st_pj == "skipped" and isinstance(info_pj, str):
        skipped.append(info_pj)
    elif st_pj == "warning" and isinstance(info_pj, str):
        warnings.append(info_pj)

    # 3b. Optional pack-asr-local (whisper.cpp + GGML model on host if present; non-blocking)
    st_asr, info_asr = _build_asr_local_for_platform(data_dir, catalog, host_plat, force=force)
    if st_asr == "built" and isinstance(info_asr, dict):
        built.append(info_asr)
    elif st_asr == "skipped" and isinstance(info_asr, str):
        skipped.append(info_asr)

    # 4. Optional pre-warm of portable chrome-headless-shell fallback (also built on-demand when bare node runs HTML skill)
    if include_browser_shell:
        for plat in platforms_to_build:
            st_b, info_b = _build_browser_shell_for_platform(
                data_dir,
                catalog,
                plat,
                force=force,
                allow_remote_fetch=eff_remote,
                archive_fetcher=wheel_fetcher,
            )
            if st_b == "built" and isinstance(info_b, dict):
                built.append(info_b)
            elif st_b == "skipped" and isinstance(info_b, str):
                skipped.append(info_b)
            elif st_b == "warning" and isinstance(info_b, str):
                warnings.append(info_b)

    save_pack_catalog(data_dir, catalog)
    cos_sync = sync_packs_to_cos(data_dir)
    return {
        "ok": True,
        "host_platform": host_plat,
        "target_platforms": platforms_to_build,
        "built": built,
        "skipped": skipped,
        "warnings": warnings,
        "cos_sync": cos_sync,
        "catalog": load_pack_catalog(data_dir),
    }


def _upload_catalog_json_to_cos(cos, catalog: dict[str, Any]) -> None:
    payload = json.dumps(catalog, ensure_ascii=False, indent=2).encode("utf-8")
    cos.put_object(_cos_pack_catalog_key(), payload, content_type="application/json")


def sync_packs_to_cos(
    data_dir: Path,
    *,
    force: bool = False,
    prune_local_after_upload: bool = True,
) -> dict[str, Any]:
    """Upload built plugin-pack archives + catalog.json to Tencent COS (`workshop-plugin-packs/`).

    When `prune_local_after_upload=True` (default), deletes each server-local `.tar.gz` once verified on COS
    so the server retains ONLY the lightweight `catalog.json` metadata cache.
    """
    cos = get_workshop_cos_client(data_dir)
    if cos is None:
        return {"ok": False, "cos_enabled": False, "uploaded": [], "skipped": [], "pruned_local": []}
    catalog = load_pack_catalog(data_dir)
    root = packs_root(data_dir)
    uploaded: list[str] = []
    skipped: list[str] = []
    pruned_local: list[str] = []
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
            obj_key = f"{_cos_pack_prefix()}/{pack_id}/{ver}/{plat_key}/{fpath.name}"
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
            if prune_local_after_upload:
                try:
                    fpath.unlink(missing_ok=True)
                    pruned_local.append(rel)
                    # Clean up empty parent directories up to root
                    cur_dir = fpath.parent
                    while cur_dir != root and str(cur_dir).startswith(str(root)):
                        if any(cur_dir.iterdir()):
                            break
                        cur_dir.rmdir()
                        cur_dir = cur_dir.parent
                except OSError:
                    pass
    if changed or pruned_local:
        save_pack_catalog(data_dir, catalog)
    try:
        _upload_catalog_json_to_cos(cos, load_pack_catalog(data_dir))
    except Exception as exc:
        LOG.warning("Failed to upload catalog.json to COS: %s", exc)
    return {
        "ok": True,
        "cos_enabled": True,
        "uploaded": uploaded,
        "skipped": skipped,
        "pruned_local": pruned_local,
    }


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


def _read_saved_agent_cos_bucket_and_region(data_dir: Path) -> tuple[str, str]:
    root = Path(data_dir).resolve() / "agent-installers"
    for fname in ("workshop_cos_manifest.json", "manifest.json"):
        p = root / fname
        if not p.is_file():
            continue
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        if isinstance(doc, dict):
            b = str(doc.get("cos_bucket") or "").strip()
            r = str(doc.get("cos_region") or "").strip()
            if b:
                return b, r
    return "", ""


def _resolve_agent_installer_cos_client(
    data_dir: Path,
    *,
    bucket_override: str = "",
    region_override: str = "",
) -> Any:
    base_cos = get_workshop_cos_client(data_dir)
    saved_bucket, saved_region = _read_saved_agent_cos_bucket_and_region(data_dir)
    target_bucket = (
        str(bucket_override or "").strip()
        or saved_bucket
        or str(os.getenv("AGENT_COS_BUCKET") or os.getenv("ACQ_AGENT_COS_BUCKET") or "").strip()
    )
    target_region = (
        str(region_override or "").strip()
        or saved_region
        or str(os.getenv("AGENT_COS_REGION") or os.getenv("ACQ_AGENT_COS_REGION") or "").strip()
    )
    base_bucket = str(getattr(base_cos, "bucket", "") or "").strip()
    if target_bucket and (base_cos is None or (base_bucket and target_bucket != base_bucket)):
        dedicated = get_agent_installer_cos_client(
            data_dir,
            bucket_override=target_bucket,
            region_override=target_region,
        )
        if dedicated is not None:
            return dedicated
    return base_cos


def resolve_cos_agent_installer_redirect(
    data_dir: Path,
    os_key: str,
    *,
    local_file: Path | None = None,
) -> str | None:
    """Return COS presigned GET URL for an agent GUI installer when COS is active and matches the latest local file."""
    cos = _resolve_agent_installer_cos_client(data_dir)
    spec = GUI_INSTALLER_SPECS.get(os_key)
    if cos is None or not spec:
        return None
    fname = spec["filename"]
    obj_key = f"{_cos_installer_prefix()}/{fname}"

    meta_path = _agent_installer_cos_meta_path(data_dir)
    saved_item: dict[str, Any] = {}
    if meta_path.is_file():
        try:
            saved_item = ((json.loads(meta_path.read_text(encoding="utf-8")) or {}).get("installers") or {}).get(os_key) or {}
        except Exception:
            saved_item = {}

    if local_file is not None and local_file.is_file():
        local_size = local_file.stat().st_size
        # Fast path: manifest confirms COS already holds exact same file size
        if saved_item.get("storage_mode") == "oss" and saved_item.get("cos_object_key") == obj_key and int(saved_item.get("size_bytes") or 0) == local_size:
            return cos.presign_get_url(obj_key, expires_in=3600, attachment_filename=fname)
        # Verify or lazily sync to COS so we never serve an outdated .pkg/.exe
        head = cos.head_object(obj_key)
        if not head or int(head.get("size_bytes") or 0) != local_size:
            try:
                sync_agent_installers_to_cos(data_dir, force=False)
                head = cos.head_object(obj_key)
            except Exception as exc:
                LOG.warning("Lazy sync of installer %s to COS failed: %s", os_key, exc)
                return None
        if head and int(head.get("size_bytes") or 0) == local_size:
            return cos.presign_get_url(obj_key, expires_in=3600, attachment_filename=fname)
        return None

    # No local file: allow pure COS redirect if COS hosts it (preferring manifest metadata without extra HEAD)
    if saved_item.get("storage_mode") == "oss" and saved_item.get("cos_object_key") == obj_key:
        return cos.presign_get_url(obj_key, expires_in=3600, attachment_filename=fname)
    raw_manifest_path = Path(data_dir).resolve() / "agent-installers" / "manifest.json"
    if raw_manifest_path.is_file():
        try:
            m_doc = json.loads(raw_manifest_path.read_text(encoding="utf-8"))
            m_item = ((m_doc.get("installers") or {}) if isinstance(m_doc, dict) else {}).get(os_key) or {}
            if isinstance(m_item, dict) and m_item.get("storage_mode") == "oss" and m_item.get("cos_object_key"):
                return cos.presign_get_url(
                    str(m_item["cos_object_key"]),
                    expires_in=3600,
                    attachment_filename=fname,
                )
        except Exception:
            pass
    head = cos.head_object(obj_key)
    if head and int(head.get("size_bytes") or 0) > 0:
        return cos.presign_get_url(obj_key, expires_in=3600, attachment_filename=fname)
    return None


def sync_agent_installers_manifest_from_cos(
    data_dir: Path,
    *,
    expected_source_hash: str = "",
    verify_objects: bool = True,
) -> dict[str, Any]:
    """Pull only the tiny manifest.json from COS and HEAD-verify installers without downloading binaries to server disk."""
    cos = _resolve_agent_installer_cos_client(data_dir)
    if cos is None:
        return {"ok": False, "cos_enabled": False, "error": "COS 未配置，无法从 COS 同步安装包清单"}

    prefix = _cos_installer_prefix().strip("/")
    manifest_key = f"{prefix}/manifest.json"
    raw_bytes = cos.get_object_bytes(manifest_key, timeout=20, max_bytes=2 * 1024 * 1024)
    if not raw_bytes:
        return {"ok": False, "cos_enabled": True, "manifest_key": manifest_key, "error": f"COS 中未找到清单 {manifest_key}"}
    try:
        manifest = json.loads(raw_bytes.decode("utf-8"))
    except Exception as exc:
        return {"ok": False, "cos_enabled": True, "manifest_key": manifest_key, "error": f"COS 清单解析失败: {exc}"}
    if not isinstance(manifest, dict) or not isinstance(manifest.get("installers"), dict):
        return {"ok": False, "cos_enabled": True, "manifest_key": manifest_key, "error": "COS 清单缺少 installers 字段"}

    remote_hash = str(manifest.get("source_hash") or "").strip()
    if expected_source_hash and remote_hash != expected_source_hash:
        return {
            "ok": False,
            "cos_enabled": True,
            "manifest_key": manifest_key,
            "source_hash": remote_hash,
            "expected_source_hash": expected_source_hash,
            "error": f"COS 清单 source_hash={remote_hash or 'empty'} 与期望 {expected_source_hash} 不一致",
        }

    now_iso = datetime.now(timezone.utc).isoformat()
    cos_items: dict[str, Any] = {}
    verified: list[str] = []
    missing: list[str] = []
    for os_key, spec in GUI_INSTALLER_SPECS.items():
        m_item = (manifest.get("installers") or {}).get(os_key)
        if not isinstance(m_item, dict):
            missing.append(os_key)
            continue
        fname = str(m_item.get("filename") or spec["filename"])
        obj_key = str(m_item.get("cos_object_key") or f"{prefix}/{fname}").lstrip("/")
        expected_size = int(m_item.get("size_bytes") or 0)
        size_bytes = expected_size
        if verify_objects:
            head = cos.head_object(obj_key)
            if not head or int(head.get("size_bytes") or 0) <= 0:
                missing.append(os_key)
                continue
            actual_size = int(head.get("size_bytes") or 0)
            if expected_size > 0 and actual_size != expected_size:
                return {
                    "ok": False,
                    "cos_enabled": True,
                    "manifest_key": manifest_key,
                    "error": f"COS 对象 {obj_key} 大小不匹配: manifest={expected_size} head={actual_size}",
                }
            size_bytes = actual_size
        cos_items[os_key] = {
            "os_key": os_key,
            "filename": fname,
            "version": str(m_item.get("version") or manifest.get("version") or CURRENT_AGENT_VERSION),
            "size_bytes": size_bytes,
            "sha256": str(m_item.get("sha256") or ""),
            "cos_object_key": obj_key,
            "storage_mode": "oss",
            "synced_at": now_iso,
        }
        verified.append(os_key)

    if not cos_items:
        return {"ok": False, "cos_enabled": True, "manifest_key": manifest_key, "missing": missing, "error": "COS 中无可用安装包"}

    root = Path(data_dir).resolve() / "agent-installers"
    root.mkdir(parents=True, exist_ok=True)
    normalized_manifest = dict(manifest)
    normalized_manifest["storage_mode"] = "oss"
    normalized_manifest["cos_prefix"] = prefix
    normalized_manifest["installers"] = {
        k: {**dict((manifest.get("installers") or {}).get(k) or {}), **v}
        for k, v in cos_items.items()
    }
    tmp_manifest = root / ".manifest.json.tmp"
    tmp_manifest.write_text(json.dumps(normalized_manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp_manifest, root / "manifest.json")

    meta_path = _agent_installer_cos_meta_path(data_dir)
    out_doc = {
        "updated_at": now_iso,
        "source_hash": remote_hash,
        "source_commit": str(manifest.get("source_commit") or ""),
        "cos_bucket": str(manifest.get("cos_bucket") or getattr(cos, "bucket", "") or ""),
        "cos_region": str(manifest.get("cos_region") or getattr(cos, "region", "") or ""),
        "cos_prefix": prefix,
        "installers": cos_items,
    }
    tmp_meta = root / ".workshop_cos_manifest.json.tmp"
    tmp_meta.write_text(json.dumps(out_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp_meta, meta_path)

    return {
        "ok": True,
        "cos_enabled": True,
        "manifest_key": manifest_key,
        "cos_prefix": prefix,
        "source_hash": remote_hash,
        "source_commit": str(manifest.get("source_commit") or ""),
        "version": str(manifest.get("version") or CURRENT_AGENT_VERSION),
        "verified": verified,
        "missing": missing,
        "installers": cos_items,
    }


def sync_agent_installers_to_cos(data_dir: Path, *, force: bool = False) -> dict[str, Any]:
    """Sync fused Agent installers to COS (`workshop-agent-installers/`) for both new and legacy download routes."""
    cos = _resolve_agent_installer_cos_client(data_dir)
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

    has_any_local = any(_find_workshop_agent_installer_file(data_dir, k) is not None for k in GUI_INSTALLER_SPECS)
    if cos is not None and not has_any_local:
        pulled = sync_agent_installers_manifest_from_cos(data_dir, verify_objects=True)
        if pulled.get("ok"):
            return {
                "ok": True,
                "cos_enabled": True,
                "mode": "cos_manifest_pull",
                "uploaded": [],
                "skipped": list(pulled.get("verified") or []),
                "installers": pulled.get("installers") or {},
                "source_hash": pulled.get("source_hash") or "",
            }

    for os_key, spec in GUI_INSTALLER_SPECS.items():
        fname = spec["filename"]
        obj_key = f"{_cos_installer_prefix()}/{fname}"
        fpath = _find_workshop_agent_installer_file(data_dir, os_key)
        if fpath is not None:
            size_bytes = fpath.stat().st_size
            sha = _sha256_file(fpath)
            prev = items.get(os_key) or {}
            if cos is not None:
                head = None if force else cos.head_object(obj_key)
                sha_unchanged = (not prev.get("sha256")) or (str(prev.get("sha256")) == sha)
                if head and head.get("size_bytes") == size_bytes and sha_unchanged:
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
    """Return Agent installer & Plugin pack download catalog with COS direct URLs."""
    cos = get_workshop_cos_client(data_dir)
    inst_cos = _resolve_agent_installer_cos_client(data_dir)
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
        if inst_cos is not None and not cos_key:
            probe_key = f"{_cos_installer_prefix()}/{fname}"
            head = inst_cos.head_object(probe_key)
            if head:
                cos_key = probe_key
                meta["size_bytes"] = head.get("size_bytes")
        available = bool((inst_cos is not None and cos_key) or local_file is not None)
        storage_mode = "oss" if (inst_cos is not None and cos_key) else ("local_server" if local_file is not None else "unavailable")
        installers[os_key] = {
            "os_key": os_key,
            "filename": fname,
            "version": str(meta.get("version") or CURRENT_AGENT_VERSION),
            "available": available,
            "storage_mode": storage_mode,
            "cos_bucket": str(getattr(inst_cos, "bucket", "") or "") if storage_mode == "oss" else "",
            "cos_object_key": cos_key if storage_mode == "oss" else "",
            "size_bytes": meta.get("size_bytes") or (local_file.stat().st_size if local_file else None),
            "sha256": meta.get("sha256") or "",
            "download_url": f"/api/admin/local-workshop/downloads/agent?os={os_key}" if available else "",
            "direct_cos_url": inst_cos.presign_get_url(cos_key, expires_in=3600, attachment_filename=fname) if (inst_cos is not None and cos_key) else "",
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
