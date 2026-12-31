"""Self-contained full video runtime provisioning (HyperFrames + Node 22 + Chromium + FFmpeg/FFprobe + Whisper).

Ensures production Linux servers automatically achieve 100% feature parity with local workstations
inside `<data_dir>/video-runtime/`, without requiring manual root SSH installation.
"""
from __future__ import annotations

from datetime import datetime, timezone
import fcntl
import json
import logging
import os
from pathlib import Path
import platform as py_platform
import shutil
import stat
import subprocess
import sys
import tarfile
from threading import Lock, Thread
import zipfile

import httpx

LOG = logging.getLogger(__name__)

NODE_VERSION = "22.15.0"
CHROME_VERSION = "152.0.7977.30"
WHISPER_MODEL_REPO = "Systran/faster-whisper-base"

NPM_REGISTRIES = (
    "https://registry.npmmirror.com",
    "https://registry.npmjs.org",
)
HF_ENDPOINTS = (
    "https://hf-mirror.com",
    "https://huggingface.co",
)
CJK_FONT_URLS = (
    "https://fastly.jsdelivr.net/gh/googlefonts/noto-cjk@main/Sans/SubsetOTF/SC/NotoSansSC-Bold.otf",
    "https://cdn.jsdelivr.net/gh/googlefonts/noto-cjk@main/Sans/SubsetOTF/SC/NotoSansSC-Bold.otf",
    "https://raw.githubusercontent.com/googlefonts/noto-cjk/main/Sans/SubsetOTF/SC/NotoSansSC-Bold.otf",
)

_THREAD_LOCK = Lock()
_ACTIVE_THREADS: dict[str, Thread] = {}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def runtime_base_dir(data_dir: Path) -> Path:
    return Path(data_dir).resolve() / "video-runtime"


def configure_runtime_env(data_dir: Path) -> Path:
    """Point runtime discovery helpers at `<data_dir>/video-runtime` without clobbering explicit test overrides."""
    base = runtime_base_dir(data_dir)
    os.environ["ACQUISITION_VIDEO_RUNTIME_DIR"] = str(base)
    # Keep existing PyAV ffprobe shim shebang synced to the active virtualenv interpreter after deploys.
    ffprobe_shim = base / "bin" / "ffprobe"
    if ffprobe_shim.is_file():
        try:
            head = ffprobe_shim.read_text(encoding="utf-8", errors="ignore")[:240]
            if "PYAV_FFPROBE_SHIM" in head and not head.startswith(f"#!{sys.executable}\n"):
                ffprobe_shim.write_text(build_pyav_ffprobe_script(sys.executable), encoding="utf-8")
                ffprobe_shim.chmod(0o755)
        except OSError:
            pass
    return base


def build_pyav_ffprobe_script(python_exe: str) -> str:
    """Generate a self-contained executable `ffprobe` shim backed by PyAV + Pillow."""
    return f"""#!{python_exe}
# PYAV_FFPROBE_SHIM - Lightweight ffprobe compatible shim backed by PyAV + Pillow.
import json
import os
import sys


def _format_rate(rate):
    if rate is None:
        return "0/0"
    num = getattr(rate, "numerator", None)
    den = getattr(rate, "denominator", None)
    if num is not None and den:
        return f"{{num}}/{{den}}"
    try:
        val = float(rate)
        if val > 0:
            return f"{{round(val * 1000)}}/1000"
    except Exception:
        pass
    return "0/0"


def _probe(path):
    try:
        import av
        streams = []
        with av.open(path) as container:
            fmt_dur = None
            if container.duration is not None and container.duration > 0:
                fmt_dur = float(container.duration) / float(av.time_base)
            for s in container.streams:
                dur = None
                if s.duration is not None and s.time_base is not None:
                    try:
                        dval = float(s.duration * s.time_base)
                        if dval > 0:
                            dur = dval
                    except Exception:
                        pass
                if dur is None:
                    dur = fmt_dur
                entry = {{
                    "index": s.index,
                    "codec_type": s.type,
                    "codec_name": getattr(s.codec_context, "name", None) or "",
                    "disposition": {{"attached_pic": 0}},
                }}
                if dur is not None:
                    entry["duration"] = f"{{dur:.6f}}"
                if s.type == "video":
                    entry["width"] = int(getattr(s.codec_context, "width", 0) or 0)
                    entry["height"] = int(getattr(s.codec_context, "height", 0) or 0)
                    rate = s.guessed_rate or s.average_rate or s.base_rate
                    entry["r_frame_rate"] = _format_rate(rate)
                    entry["avg_frame_rate"] = _format_rate(s.average_rate or rate)
                    pix = getattr(getattr(s.codec_context, "format", None), "name", None)
                    if pix:
                        entry["pix_fmt"] = pix
                elif s.type == "audio":
                    sr = getattr(s.codec_context, "sample_rate", None)
                    if sr:
                        entry["sample_rate"] = str(sr)
                    ch = getattr(s.codec_context, "channels", None)
                    if ch:
                        entry["channels"] = int(ch)
                if getattr(s, "frames", 0):
                    entry["nb_frames"] = str(s.frames)
                streams.append(entry)
            fmt = {{
                "filename": path,
                "nb_streams": len(streams),
                "format_name": getattr(container.format, "name", "") or "",
                "size": str(os.path.getsize(path)) if os.path.isfile(path) else "0",
            }}
            if fmt_dur is not None:
                fmt["duration"] = f"{{fmt_dur:.6f}}"
            if getattr(container, "bit_rate", None):
                fmt["bit_rate"] = str(container.bit_rate)
            return {{"streams": streams, "format": fmt}}
    except Exception as av_err:
        try:
            from PIL import Image
            with Image.open(path) as img:
                w, h = img.size
                img_fmt = (img.format or "image").lower()
            fmt_name = "png_pipe" if img_fmt == "png" else f"{{img_fmt}}_pipe"
            return {{
                "streams": [{{
                    "index": 0,
                    "codec_type": "video",
                    "codec_name": img_fmt,
                    "width": w,
                    "height": h,
                    "r_frame_rate": "25/1",
                    "avg_frame_rate": "25/1",
                    "disposition": {{"attached_pic": 0}},
                }}],
                "format": {{
                    "filename": path,
                    "nb_streams": 1,
                    "format_name": fmt_name,
                    "size": str(os.path.getsize(path)) if os.path.isfile(path) else "0",
                }},
            }}
        except Exception:
            sys.stderr.write(f"ffprobe shim failed for {{path}}: {{av_err}}\\n")
            sys.exit(1)


def _filter_streams(streams, selector):
    if not selector:
        return streams
    parts = selector.split(":")
    kind = {{"v": "video", "a": "audio", "s": "subtitle"}}.get(parts[0], parts[0])
    matched = [s for s in streams if s.get("codec_type") == kind]
    if len(parts) > 1 and parts[1].isdigit():
        idx = int(parts[1])
        return [matched[idx]] if 0 <= idx < len(matched) else []
    return matched


def main():
    args = sys.argv[1:]
    if any(a in ("-version", "--version") for a in args):
        print("ffprobe version pyav-shim-1.0")
        return

    out_fmt = "default"
    select_streams = None
    show_entries = ""
    show_format = False
    show_streams = False
    file_path = None

    i = 0
    positional = []
    while i < len(args):
        a = args[i]
        if a == "--":
            positional.extend(args[i + 1:])
            break
        if a in ("-of", "-print_format") and i + 1 < len(args):
            out_fmt = args[i + 1]
            i += 2
            continue
        if a == "-select_streams" and i + 1 < len(args):
            select_streams = args[i + 1]
            i += 2
            continue
        if a == "-show_entries" and i + 1 < len(args):
            show_entries = args[i + 1]
            i += 2
            continue
        if a in ("-v", "-loglevel", "-analyzeduration", "-probesize") and i + 1 < len(args):
            i += 2
            continue
        if a == "-show_format":
            show_format = True
            i += 1
            continue
        if a == "-show_streams":
            show_streams = True
            i += 1
            continue
        if a.startswith("-"):
            i += 1
            continue
        positional.append(a)
        i += 1

    if not positional:
        sys.stderr.write("ffprobe: no input file specified\\n")
        sys.exit(1)
    file_path = positional[-1]
    data = _probe(file_path)
    streams = _filter_streams(data["streams"], select_streams)
    fmt = data["format"]

    if out_fmt.startswith("json"):
        payload = {{}}
        if show_streams or not show_format or "stream=" in show_entries:
            payload["streams"] = streams
        if show_format or not show_streams or "format=" in show_entries:
            payload["format"] = fmt
        if not payload:
            payload = {{"streams": streams, "format": fmt}}
        print(json.dumps(payload))
        return

    # Plain / default / csv value extraction based on -show_entries
    values = []
    if show_entries:
        for section in show_entries.split(":"):
            if "=" not in section:
                continue
            sec, keys_str = section.split("=", 1)
            keys = [k.strip() for k in keys_str.split(",") if k.strip()]
            if sec == "format":
                row = [str(fmt.get(k, "")) for k in keys if k in fmt]
                if row:
                    values.append(",".join(row) if out_fmt.startswith("csv") else "\\n".join(row))
            elif sec == "stream":
                for s in streams:
                    row = [str(s.get(k, "")) for k in keys if k in s]
                    if row:
                        values.append(",".join(row) if out_fmt.startswith("csv") else "\\n".join(row))
    if values:
        print("\\n".join(values))
    else:
        print(json.dumps({{"streams": streams, "format": fmt}}))


if __name__ == "__main__":
    main()
"""


def _status_path(data_dir: Path) -> Path:
    return runtime_base_dir(data_dir) / "status.json"


def _lock_path(data_dir: Path) -> Path:
    return runtime_base_dir(data_dir) / ".install.lock"


def _is_install_locked(data_dir: Path) -> bool:
    lock_file = _lock_path(data_dir)
    if not lock_file.exists():
        return False
    try:
        with lock_file.open("a+") as fh:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            else:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                return False
    except OSError:
        return False


def _write_status(
    data_dir: Path,
    *,
    state: str,
    stage: str,
    progress: int,
    error: str | None = None,
    logs: list[str] | None = None,
) -> dict:
    base = runtime_base_dir(data_dir)
    base.mkdir(parents=True, exist_ok=True)
    payload = {
        "state": state,
        "stage": stage,
        "progress": max(0, min(100, int(progress))),
        "error": error,
        "log_tail": (logs or [])[-25:],
        "updated_at": _now_iso(),
    }
    tmp = base / ".status.json.tmp"
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(_status_path(data_dir))
    return payload


def _read_raw_status(data_dir: Path) -> dict:
    path = _status_path(data_dir)
    if not path.is_file():
        return {}
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
        return parsed if isinstance(parsed, dict) else {}
    except (OSError, ValueError):
        return {}


def runtime_status(data_dir: Path, *, include_logs: bool = False) -> dict:
    """Return live video runtime status combining real probes with installer progress."""
    from .pixel_media import (
        flat_runtime_ready,
        jaycen_pixel_ready,
        lanshu_engine_mode,
        markmap_runtime_ready,
        pixel_word_align_ready,
    )

    configure_runtime_env(data_dir)
    lanshu_engine = lanshu_engine_mode()
    markmap_ready = markmap_runtime_ready()
    flat_ready = flat_runtime_ready()
    jaycen_ready = jaycen_pixel_ready()
    word_align = pixel_word_align_ready()
    full_ready = (
        lanshu_engine == "hyperframes"
        and markmap_ready
        and flat_ready
        and jaycen_ready
        and word_align
    )
    raw = _read_raw_status(data_dir)
    locked = _is_install_locked(data_dir)

    if full_ready and not locked:
        state = "ready"
        stage = "线上完全体已就绪（HyperFrames + Jaycen 像素 + Markmap 导图 + Flat 平涂矢量 + Whisper 对齐）"
        progress = 100
        error = None
    elif locked:
        state = "installing"
        stage = raw.get("stage") or "正在后台自动补齐线上完全体组件..."
        progress = int(raw.get("progress") or 5)
        error = None
    elif raw.get("state") == "failed":
        state = "failed"
        stage = raw.get("stage") or "自动补齐未完全成功"
        progress = int(raw.get("progress") or 0)
        error = raw.get("error")
    else:
        state = "idle"
        missing = []
        if lanshu_engine != "hyperframes":
            missing.append("HyperFrames")
        if not jaycen_ready:
            missing.append("Jaycen 像素套件")
        if not markmap_ready:
            missing.append("Markmap 思维导图")
        if not flat_ready:
            missing.append("Flat 平涂矢量")
        if not word_align:
            missing.append("Whisper 词级模型")
        stage = f"待补齐：{' + '.join(missing)}" if missing else "已就绪"
        progress = 0
        error = None

    from scripts.markmap_runtime import markmap_environment_diagnostics
    result = {
        "state": state,
        "stage": stage,
        "progress": progress,
        "error": error,
        "lanshu_engine": lanshu_engine,
        "markmap_ready": markmap_ready,
        "markmap_env": markmap_environment_diagnostics(),
        "flat_ready": flat_ready,
        "jaycen_ready": jaycen_ready,
        "word_align": word_align,
        "full_ready": full_ready,
        "updated_at": raw.get("updated_at"),
    }
    if include_logs:
        result["log_tail"] = raw.get("log_tail") or []
    return result


def _download_with_mirrors(urls: tuple[str, ...], dest: Path, log_fn, *, label: str) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    last_err = None
    timeout = httpx.Timeout(connect=20.0, read=180.0, write=30.0, pool=20.0)
    with httpx.Client(follow_redirects=True, timeout=timeout, headers={"User-Agent": "acquisition-space/1.0"}) as client:
        for url in urls:
            try:
                log_fn(f"下载 {label}: {url}")
                with client.stream("GET", url) as resp:
                    resp.raise_for_status()
                    total = 0
                    with part.open("wb") as out:
                        for chunk in resp.iter_bytes(chunk_size=262144):
                            if chunk:
                                out.write(chunk)
                                total += len(chunk)
                if total < 1024:
                    raise RuntimeError(f"下载文件异常过小（{total} bytes）")
                part.replace(dest)
                log_fn(f"下载完成 {label}（{total / (1024 * 1024):.1f} MB）")
                return dest
            except Exception as exc:
                last_err = exc
                part.unlink(missing_ok=True)
                log_fn(f"镜像失败 {url}: {exc}")
    raise RuntimeError(f"下载 {label} 失败：{last_err}")


def _safe_extract_tar(archive: Path, target_dir: Path) -> None:
    target_resolved = target_dir.resolve()
    with tarfile.open(archive, "r:*") as tf:
        for member in tf.getmembers():
            dest = (target_dir / member.name).resolve()
            if not str(dest).startswith(str(target_resolved)):
                raise RuntimeError(f"压缩包路径越界: {member.name}")
        tf.extractall(target_dir)


def _safe_extract_zip(archive: Path, target_dir: Path) -> None:
    target_resolved = target_dir.resolve()
    with zipfile.ZipFile(archive, "r") as zf:
        for info in zf.infolist():
            dest = (target_dir / info.filename).resolve()
            if not str(dest).startswith(str(target_resolved)):
                raise RuntimeError(f"ZIP 路径越界: {info.filename}")
            if info.is_dir():
                dest.mkdir(parents=True, exist_ok=True)
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            mode = info.external_attr >> 16
            if stat.S_ISLNK(mode):
                link_target = zf.read(info).decode("utf-8")
                if dest.exists() or dest.is_symlink():
                    dest.unlink()
                os.symlink(link_target, dest)
                continue
            with zf.open(info, "r") as src, dest.open("wb") as out:
                shutil.copyfileobj(src, out)
            if mode & 0o777:
                dest.chmod(mode & 0o777)


def _probe_node(node_bin: str) -> tuple[str, str, str | None] | None:
    if not node_bin or not Path(node_bin).is_file() or not os.access(node_bin, os.X_OK):
        return None
    probe = (
        "const [major,minor]=process.versions.node.split('.').map(Number);"
        "if(major<22 || (major===22 && minor<12)) process.exit(1);"
        "console.log(process.platform,process.arch);"
    )
    arches = ("arm64", "x86_64") if os.uname().sysname == "Darwin" else (None,)
    for mac_arch in arches:
        cmd = ["/usr/bin/arch", f"-{mac_arch}", str(node_bin)] if mac_arch else [str(node_bin)]
        try:
            res = subprocess.run([*cmd, "-e", probe], capture_output=True, text=True, timeout=15)
            if res.returncode == 0 and res.stdout.strip():
                plat, cpu = res.stdout.strip().split()[:2]
                return plat, cpu, mac_arch
        except (OSError, subprocess.SubprocessError, ValueError):
            continue
    return None


def _ensure_node(base: Path, log_fn) -> tuple[Path, Path, str, str, str | None]:
    managed_bin = base / "node" / "bin"
    candidates = [
        (managed_bin / "node", managed_bin / "npm"),
    ]
    sys_node = shutil.which("node")
    sys_npm = shutil.which("npm")
    if sys_node and sys_npm:
        candidates.append((Path(sys_node), Path(sys_npm)))

    for node_p, npm_p in candidates:
        probed = _probe_node(str(node_p))
        if probed and npm_p.is_file():
            plat, cpu, mac_arch = probed
            log_fn(f"复用可用 Node >= 22.12: {node_p} ({plat}/{cpu})")
            return node_p.resolve(), npm_p.resolve(), plat, cpu, mac_arch

    sysname = os.uname().sysname
    machine = py_platform.machine().lower()
    if sysname == "Linux" and machine in ("x86_64", "amd64"):
        archive_name = f"node-v{NODE_VERSION}-linux-x64.tar.xz"
    elif sysname == "Linux" and machine in ("aarch64", "arm64"):
        archive_name = f"node-v{NODE_VERSION}-linux-arm64.tar.xz"
    elif sysname == "Darwin" and machine == "arm64":
        archive_name = f"node-v{NODE_VERSION}-darwin-arm64.tar.gz"
    elif sysname == "Darwin":
        archive_name = f"node-v{NODE_VERSION}-darwin-x64.tar.gz"
    else:
        raise RuntimeError(f"暂不支持自动下载当前架构的 Node.js ({sysname}/{machine})")

    urls = (
        f"https://npmmirror.com/mirrors/node/v{NODE_VERSION}/{archive_name}",
        f"https://nodejs.org/dist/v{NODE_VERSION}/{archive_name}",
    )
    archive = _download_with_mirrors(urls, base / "downloads" / archive_name, log_fn, label=f"Node {NODE_VERSION}")
    staging = base / "downloads" / "node-extract"
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True, exist_ok=True)
    _safe_extract_tar(archive, staging)
    extracted = next((p for p in staging.iterdir() if p.is_dir() and (p / "bin" / "node").is_file()), None)
    if not extracted:
        raise RuntimeError("解压便携版 Node.js 失败，未找到 bin/node")
    target = base / "node"
    shutil.rmtree(target, ignore_errors=True)
    shutil.move(str(extracted), str(target))
    archive.unlink(missing_ok=True)
    shutil.rmtree(staging, ignore_errors=True)

    node_p = (target / "bin" / "node").resolve()
    npm_p = (target / "bin" / "npm").resolve()
    probed = _probe_node(str(node_p))
    if not probed or not npm_p.is_file():
        raise RuntimeError("便携版 Node.js 22 校验失败")
    plat, cpu, mac_arch = probed
    log_fn(f"已部署便携版 Node {NODE_VERSION}: {node_p}")
    return node_p, npm_p, plat, cpu, mac_arch


def _ensure_ffmpeg_ffprobe(base: Path, log_fn) -> tuple[Path, Path]:
    bin_dir = base / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)

    sys_ffmpeg = shutil.which("ffmpeg")
    ffmpeg_target = bin_dir / "ffmpeg"
    if sys_ffmpeg and Path(sys_ffmpeg).resolve() != ffmpeg_target.resolve():
        resolved_ffmpeg = Path(sys_ffmpeg).resolve()
        log_fn(f"使用系统 FFmpeg: {resolved_ffmpeg}")
    else:
        import imageio_ffmpeg
        bundled = Path(imageio_ffmpeg.get_ffmpeg_exe()).resolve()
        if not bundled.is_file():
            raise RuntimeError("未找到系统 FFmpeg 且 imageio-ffmpeg 二进制不可用")
        if ffmpeg_target.is_symlink() or ffmpeg_target.exists():
            ffmpeg_target.unlink()
        try:
            os.symlink(bundled, ffmpeg_target)
        except OSError:
            shutil.copy2(bundled, ffmpeg_target)
            ffmpeg_target.chmod(0o755)
        resolved_ffmpeg = ffmpeg_target.resolve()
        log_fn(f"已挂载内置静态 FFmpeg: {ffmpeg_target} -> {bundled}")

    sys_ffprobe = shutil.which("ffprobe")
    ffprobe_target = bin_dir / "ffprobe"
    if sys_ffprobe and Path(sys_ffprobe).resolve() != ffprobe_target.resolve():
        resolved_ffprobe = Path(sys_ffprobe).resolve()
        log_fn(f"使用系统 FFprobe: {resolved_ffprobe}")
    else:
        ffprobe_target.write_text(build_pyav_ffprobe_script(sys.executable), encoding="utf-8")
        ffprobe_target.chmod(0o755)
        res = subprocess.run([str(ffprobe_target), "-version"], capture_output=True, text=True, timeout=15)
        if res.returncode != 0:
            raise RuntimeError(f"PyAV ffprobe 垫片校验失败: {res.stderr.strip()}")
        resolved_ffprobe = ffprobe_target.resolve()
        log_fn(f"已生成 PyAV ffprobe 垫片: {ffprobe_target}")

    return resolved_ffmpeg, resolved_ffprobe


def _ensure_cjk_font(base: Path, log_fn) -> Path:
    from scripts.lanshu_video import cover_font
    from PIL import ImageFont

    existing = cover_font()
    if existing and existing.is_file():
        log_fn(f"中文字体已就绪: {existing}")
        return existing

    font_path = base / "fonts" / "NotoSansSC-Bold.otf"
    _download_with_mirrors(CJK_FONT_URLS, font_path, log_fn, label="思源黑体中文字体")
    ImageFont.truetype(str(font_path), 24)
    log_fn(f"中文字体校验通过: {font_path}")
    return font_path


def _ensure_whisper_model(base: Path, log_fn) -> Path:
    from scripts.pixel_video import cached_whisper_model

    existing = cached_whisper_model()
    if existing and existing.is_file() or (existing and (existing / "model.bin").is_file()):
        log_fn(f"Whisper 词级模型已就绪: {existing}")
        return existing

    import huggingface_hub

    hub_dir = base / "hf-cache" / "hub"
    hub_dir.mkdir(parents=True, exist_ok=True)
    last_err = None
    for endpoint in HF_ENDPOINTS:
        try:
            log_fn(f"下载 Whisper 模型 {WHISPER_MODEL_REPO}（镜像 {endpoint}）...")
            snapshot = huggingface_hub.snapshot_download(
                repo_id=WHISPER_MODEL_REPO,
                cache_dir=str(hub_dir),
                endpoint=endpoint,
                local_files_only=False,
                allow_patterns=["config.json", "model.bin", "tokenizer.json", "vocabulary.*"],
            )
            snap_path = Path(snapshot)
            if (snap_path / "model.bin").is_file() and (snap_path / "config.json").is_file():
                log_fn(f"Whisper 词级模型已缓存: {snap_path}")
                return snap_path
        except Exception as exc:
            last_err = exc
            log_fn(f"Whisper 镜像 {endpoint} 失败: {exc}")
    raise RuntimeError(f"下载 Whisper 词级模型失败：{last_err}")


def _ensure_hyperframes_packages(
    base: Path,
    node_cli: list[str],
    npm_path: Path,
    plat: str,
    cpu: str,
    env: dict[str, str],
    log_fn,
) -> Path:
    from scripts.lanshu_runtime import DEPENDENCY_PATHS, SOURCES

    lanshu_dir = base / "lanshu"
    lanshu_dir.mkdir(parents=True, exist_ok=True)
    canonical_lock = (SOURCES / "package-lock.json").read_bytes()
    if (
        (lanshu_dir / "package-lock.json").is_file()
        and (lanshu_dir / "package-lock.json").read_bytes() == canonical_lock
        and all((lanshu_dir / "node_modules" / rel).is_file() for rel in DEPENDENCY_PATHS)
    ):
        cli = [*node_cli, str(lanshu_dir / "node_modules/hyperframes/bin/hyperframes.mjs")]
        ver = subprocess.run([*cli, "--version"], cwd=lanshu_dir, env=env, capture_output=True, text=True, timeout=30)
        if ver.returncode == 0:
            log_fn(f"HyperFrames 依赖已就绪: {ver.stdout.strip()}")
            return lanshu_dir

    shutil.copyfile(SOURCES / "package.json", lanshu_dir / "package.json")
    (lanshu_dir / "runtime.json").unlink(missing_ok=True)
    canonical_lock_text = canonical_lock.decode("utf-8")

    last_err = None
    for registry in NPM_REGISTRIES:
        try:
            log_fn(f"安装 HyperFrames + 18 套本地字体（源 {registry}）...")
            if registry.rstrip("/") != "https://registry.npmjs.org":
                rewritten = canonical_lock_text.replace(
                    "https://registry.npmjs.org/",
                    registry.rstrip("/") + "/",
                )
                (lanshu_dir / "package-lock.json").write_text(rewritten, encoding="utf-8")
            else:
                (lanshu_dir / "package-lock.json").write_bytes(canonical_lock)
            res = subprocess.run(
                [
                    *node_cli,
                    str(npm_path),
                    "ci",
                    "--include=optional",
                    f"--cpu={cpu}",
                    f"--os={plat}",
                    "--ignore-scripts",
                    "--no-audit",
                    "--no-fund",
                    "--omit=dev",
                    "--registry",
                    registry,
                ],
                cwd=lanshu_dir,
                env=env,
                capture_output=True,
                text=True,
                timeout=480,
            )
            if res.returncode != 0:
                tail = (res.stderr or res.stdout or "").strip()[-400:]
                raise RuntimeError(f"npm ci 失败（code={res.returncode}）: {tail}")
            # Always restore canonical lockfile for runtime_settings() integrity check.
            (lanshu_dir / "package-lock.json").write_bytes(canonical_lock)
            cli = [*node_cli, str(lanshu_dir / "node_modules/hyperframes/bin/hyperframes.mjs")]
            ver = subprocess.run([*cli, "--version"], cwd=lanshu_dir, env=env, capture_output=True, text=True, timeout=30)
            if ver.returncode != 0:
                raise RuntimeError(f"hyperframes --version 失败: {(ver.stderr or ver.stdout).strip()[:200]}")
            log_fn(f"HyperFrames 依赖安装完成: {ver.stdout.strip()}")
            return lanshu_dir
        except Exception as exc:
            last_err = exc
            log_fn(f"npm 源 {registry} 安装失败: {exc}")
    raise RuntimeError(f"安装 HyperFrames 依赖失败：{last_err}")


def _ensure_markmap_packages(
    base: Path,
    node_cli: list[str],
    npm_path: Path,
    plat: str,
    cpu: str,
    env: dict[str, str],
    log_fn,
) -> Path:
    from scripts.markmap_runtime import DEPENDENCY_PATHS, SOURCES, _find_markmap_bin

    mm_dir = base / "markmap"
    mm_dir.mkdir(parents=True, exist_ok=True)
    canonical_lock = (SOURCES / "package-lock.json").read_bytes()

    def _verify_markmap_ready() -> bool:
        mm_bin = _find_markmap_bin(mm_dir)
        if (
            mm_bin is None
            or not (mm_dir / "node_modules" / ".bin" / "markmap").exists()
            or not all((mm_dir / "node_modules" / rel).is_file() for rel in DEPENDENCY_PATHS)
        ):
            return False
        v1 = subprocess.run([*node_cli, str(mm_bin), "--version"], cwd=mm_dir, env=env, capture_output=True, text=True, timeout=30)
        if v1.returncode != 0:
            return False
        v2 = subprocess.run(
            [*node_cli, "-e", "import('playwright').then(() => console.log('pw-ok'))"],
            cwd=mm_dir,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        return v2.returncode == 0 and "pw-ok" in (v2.stdout or "")

    if (
        (mm_dir / "package-lock.json").is_file()
        and (mm_dir / "package-lock.json").read_bytes() == canonical_lock
        and _verify_markmap_ready()
    ):
        log_fn("Markmap 思维导图依赖已就绪")
        return mm_dir

    shutil.copyfile(SOURCES / "package.json", mm_dir / "package.json")
    (mm_dir / "runtime.json").unlink(missing_ok=True)
    shutil.rmtree(mm_dir / "node_modules", ignore_errors=True)
    canonical_lock_text = canonical_lock.decode("utf-8")

    cache_dir = base / "downloads" / "npm-cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    last_err = None
    for registry in NPM_REGISTRIES:
        try:
            log_fn(f"安装 Markmap + Playwright 依赖（源 {registry}）...")
            rewritten = (
                canonical_lock_text
                .replace("https://registry.npmjs.org/", registry.rstrip("/") + "/")
                .replace("https://registry.npmmirror.com/", registry.rstrip("/") + "/")
            )
            (mm_dir / "package-lock.json").write_text(rewritten, encoding="utf-8")
            res = subprocess.run(
                [
                    *node_cli,
                    str(npm_path),
                    "ci",
                    "--ignore-scripts",
                    "--no-audit",
                    "--no-fund",
                    "--omit=dev",
                    "--omit=optional",
                    "--cache",
                    str(cache_dir),
                    "--maxsockets=6",
                    "--fetch-timeout=45000",
                    "--fetch-retries=3",
                    "--fetch-retry-mintimeout=2000",
                    "--fetch-retry-maxtimeout=8000",
                    "--registry",
                    registry,
                ],
                cwd=mm_dir,
                env={**env, "PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD": "1"},
                capture_output=True,
                text=True,
                timeout=300,
            )
            if res.returncode != 0:
                tail = (res.stderr or res.stdout or "").strip()[-400:]
                raise RuntimeError(f"markmap npm ci 失败（code={res.returncode}）: {tail}")
            (mm_dir / "package-lock.json").write_bytes(canonical_lock)
            if not _verify_markmap_ready():
                raise RuntimeError("Markmap CLI / Playwright 运行校验未通过")
            log_fn("Markmap 思维导图依赖安装完成")
            return mm_dir
        except Exception as exc:
            last_err = exc
            log_fn(f"Markmap npm 源 {registry} 安装失败: {exc}")
    raise RuntimeError(f"安装 Markmap 依赖失败：{last_err}")


def _test_browser(browser_path: Path, env: dict[str, str]) -> tuple[bool, str, str]:
    if not browser_path.is_file() or not os.access(browser_path, os.X_OK):
        return False, "", "not executable"
    try:
        res = subprocess.run(
            [str(browser_path), "--version"],
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        return res.returncode == 0, res.stdout.strip(), res.stderr.strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return False, "", str(exc)


def _missing_shared_libs(browser_path: Path) -> list[str]:
    if os.uname().sysname != "Linux" or not shutil.which("ldd"):
        return []
    try:
        res = subprocess.run(["ldd", str(browser_path)], capture_output=True, text=True, timeout=15)
        missing = []
        for line in res.stdout.splitlines():
            if "not found" in line:
                missing.append(line.strip().split()[0])
        return sorted(set(missing))
    except (OSError, subprocess.SubprocessError):
        return []


def _find_existing_browser(base: Path, env: dict[str, str]) -> Path | None:
    candidates: list[Path] = []
    # 1. System official Google Chrome first (highest rendering/font fidelity per SKILL.md)
    for fixed in (
        Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
        Path("/usr/bin/google-chrome-stable"),
        Path("/usr/bin/google-chrome"),
    ):
        if fixed.is_file():
            candidates.append(fixed)
    for sys_name in ("google-chrome-stable", "google-chrome"):
        found = shutil.which(sys_name)
        if found:
            candidates.append(Path(found))
    # 2. Previously downloaded managed browser
    browser_dir = base / "browser"
    if browser_dir.is_dir():
        for name in ("chrome-headless-shell", "chrome", "chromium"):
            candidates.extend(sorted(browser_dir.rglob(name)))
    # 3. HyperFrames / Playwright caches
    for cache_root in (
        Path.home() / ".cache" / "hyperframes",
        Path.home() / ".cache" / "ms-playwright",
    ):
        if cache_root.is_dir():
            for name in ("chrome-headless-shell", "chrome", "headless_shell"):
                candidates.extend(sorted(cache_root.rglob(name)))
    # 4. Fallback system Chromium binaries
    for sys_name in ("chromium", "chromium-browser"):
        found = shutil.which(sys_name)
        if found:
            candidates.append(Path(found))
    for fixed in (
        Path("/usr/bin/chromium"),
        Path("/usr/bin/chromium-browser"),
    ):
        if fixed.is_file():
            candidates.append(fixed)

    seen: set[str] = set()
    for cand in candidates:
        try:
            resolved = cand.resolve()
        except OSError:
            continue
        key = str(resolved)
        if key in seen or not resolved.is_file():
            continue
        seen.add(key)
        ok, _, _ = _test_browser(resolved, env)
        if ok:
            return resolved
    return None


def _ensure_browser(
    base: Path,
    lanshu_dir: Path,
    node_cli: list[str],
    env: dict[str, str],
    log_fn,
) -> Path:
    existing = _find_existing_browser(base, env)
    if existing:
        log_fn(f"复用已就绪渲染浏览器: {existing}")
        return existing

    sysname = os.uname().sysname
    machine = py_platform.machine().lower()
    zip_target = None
    if sysname == "Linux" and machine in ("x86_64", "amd64"):
        zip_target = "linux64"
    elif sysname == "Darwin" and machine == "arm64":
        zip_target = "mac-arm64"
    elif sysname == "Darwin":
        zip_target = "mac-x64"

    last_diag = ""
    if zip_target:
        zip_name = f"chrome-headless-shell-{zip_target}.zip"
        urls = (
            f"https://cdn.npmmirror.com/binaries/chrome-for-testing/{CHROME_VERSION}/{zip_target}/{zip_name}",
            f"https://storage.googleapis.com/chrome-for-testing-public/{CHROME_VERSION}/{zip_target}/{zip_name}",
        )
        try:
            archive = _download_with_mirrors(
                urls,
                base / "downloads" / zip_name,
                log_fn,
                label=f"Chrome Headless Shell {CHROME_VERSION}",
            )
            browser_dir = base / "browser"
            shutil.rmtree(browser_dir, ignore_errors=True)
            browser_dir.mkdir(parents=True, exist_ok=True)
            _safe_extract_zip(archive, browser_dir)
            archive.unlink(missing_ok=True)
            binary = next(
                (p for p in browser_dir.rglob("chrome-headless-shell") if p.is_file()),
                None,
            )
            if binary:
                binary.chmod(0o755)
                ok, out, err = _test_browser(binary, env)
                if ok:
                    log_fn(f"Chrome Headless Shell 校验通过: {out or binary}")
                    return binary.resolve()
                missing = _missing_shared_libs(binary)
                if missing:
                    last_diag = f"服务器缺少 Chromium 系统动态库: {', '.join(missing[:10])}"
                else:
                    last_diag = f"Chrome Headless Shell 启动失败: {err[:240]}"
                log_fn(last_diag)
        except Exception as exc:
            last_diag = str(exc)
            log_fn(f"下载 Chrome Headless Shell 异常: {exc}")

    # Fallback: try `hyperframes browser ensure`
    cli = [*node_cli, str(lanshu_dir / "node_modules/hyperframes/bin/hyperframes.mjs")]
    try:
        log_fn("尝试调用 hyperframes browser ensure 自动定位/安装浏览器...")
        subprocess.run([*cli, "browser", "ensure"], cwd=lanshu_dir, env=env, check=True, capture_output=True, text=True, timeout=300)
        res = subprocess.run([*cli, "browser", "path"], cwd=lanshu_dir, env=env, check=True, capture_output=True, text=True, timeout=20)
        cand = Path(res.stdout.strip()).resolve()
        ok, out, err = _test_browser(cand, env)
        if ok:
            log_fn(f"HyperFrames 浏览器已就绪: {out or cand}")
            return cand
        missing = _missing_shared_libs(cand)
        if missing:
            last_diag = f"服务器缺少 Chromium 系统动态库: {', '.join(missing[:10])}"
        else:
            last_diag = err[:240] or last_diag
    except Exception as exc:
        if not last_diag:
            last_diag = str(exc)
        log_fn(f"hyperframes browser ensure 失败: {exc}")

    raise RuntimeError(last_diag or "无法启动或安装无头渲染浏览器")


def provision_full_runtime(data_dir: Path, *, force: bool = False) -> dict:
    """Install/verify every piece needed for full Lanshu HyperFrames + Whisper word alignment."""
    from scripts import lanshu_runtime

    data_dir = Path(data_dir).resolve()
    base = configure_runtime_env(data_dir)
    base.mkdir(parents=True, exist_ok=True)
    lock_file = _lock_path(data_dir)

    with lock_file.open("a+") as fh:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return runtime_status(data_dir, include_logs=True)

        try:
            if not force:
                current = runtime_status(data_dir)
                if current["full_ready"]:
                    return _write_status(
                        data_dir,
                        state="ready",
                        stage="线上完全体已就绪（HyperFrames + Jaycen 像素 + Markmap 导图 + Flat 平涂矢量 + Whisper 对齐）",
                        progress=100,
                        error=None,
                        logs=["已检测到完整 HyperFrames + Jaycen + Markmap + Flat + Whisper 运行环境"],
                    )

            logs: list[str] = []
            errors: list[str] = []

            def log_fn(msg: str) -> None:
                LOG.info("[video-runtime] %s", msg)
                logs.append(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}")

            def progress(stage: str, pct: int) -> None:
                _write_status(data_dir, state="installing", stage=stage, progress=pct, error=None, logs=logs)

            progress("正在准备 Whisper 精准词级对齐模型...", 10)
            try:
                _ensure_whisper_model(base, log_fn)
            except Exception as exc:
                msg = f"Whisper 词级模型: {exc}"
                log_fn(msg)
                errors.append(msg)

            progress("正在检查/补齐中文字体与音视频工具...", 25)
            try:
                _ensure_cjk_font(base, log_fn)
            except Exception as exc:
                msg = f"中文字体: {exc}"
                log_fn(msg)
                errors.append(msg)

            ffmpeg_path = ffprobe_path = None
            try:
                ffmpeg_path, ffprobe_path = _ensure_ffmpeg_ffprobe(base, log_fn)
            except Exception as exc:
                msg = f"FFmpeg/FFprobe: {exc}"
                log_fn(msg)
                errors.append(msg)

            progress("正在准备 Node.js 22 运行环境...", 40)
            node_info = None
            try:
                node_info = _ensure_node(base, log_fn)
            except Exception as exc:
                msg = f"Node.js 22: {exc}"
                log_fn(msg)
                errors.append(msg)

            if node_info and ffmpeg_path and ffprobe_path:
                node_path, npm_path, plat, cpu, mac_arch = node_info
                node_cli = lanshu_runtime.node_command(node_path, mac_arch)
                managed_paths = [str(base / "node" / "bin"), str(base / "bin")]
                env = {
                    **lanshu_runtime.safe_environment(),
                    "PATH": os.pathsep.join([*managed_paths, os.environ.get("PATH", "")]),
                    "HYPERFRAMES_FFMPEG_PATH": str(ffmpeg_path),
                    "HYPERFRAMES_FFPROBE_PATH": str(ffprobe_path),
                }

                progress("正在安装 HyperFrames 0.8.81 与本地字体包...", 60)
                lanshu_dir = None
                try:
                    lanshu_dir = _ensure_hyperframes_packages(base, node_cli, npm_path, plat, cpu, env, log_fn)
                except Exception as exc:
                    msg = f"HyperFrames 依赖: {exc}"
                    log_fn(msg)
                    errors.append(msg)

                if lanshu_dir is not None:
                    progress("正在准备 Chrome Headless Shell 无头渲染器...", 78)
                    browser_path = None
                    try:
                        browser_path = _ensure_browser(base, lanshu_dir, node_cli, env, log_fn)
                        pending = lanshu_dir / ".runtime.json.tmp"
                        pending.write_text(
                            json.dumps(
                                {
                                    "hyperframes": lanshu_runtime.HF_VERSION,
                                    "node": str(node_path),
                                    "browser": str(browser_path),
                                    "mac_arch": mac_arch,
                                },
                                ensure_ascii=False,
                            ),
                            encoding="utf-8",
                        )
                        pending.replace(lanshu_dir / "runtime.json")
                        if not lanshu_runtime.runtime_ready():
                            raise RuntimeError("runtime.json 写入后自检未通过")
                        log_fn("HyperFrames 官方完全体自检通过！")
                    except Exception as exc:
                        msg = f"渲染浏览器: {exc}"
                        log_fn(msg)
                        errors.append(msg)

                    progress("正在安装 Markmap 思维导图渲染引擎...", 90)
                    try:
                        from scripts import markmap_runtime
                        mm_dir = _ensure_markmap_packages(base, node_cli, npm_path, plat, cpu, env, log_fn)
                        mm_browser = browser_path or _find_existing_browser(base, env)
                        if mm_browser is None:
                            raise RuntimeError("Markmap 缺少可用的无头渲染浏览器")
                        mm_pending = mm_dir / ".runtime.json.tmp"
                        mm_pending.write_text(
                            json.dumps(
                                {
                                    "markmap_cli": markmap_runtime.MARKMAP_CLI_VERSION,
                                    "playwright": markmap_runtime.PLAYWRIGHT_VERSION,
                                    "node": str(node_path),
                                    "browser": str(mm_browser),
                                    "mac_arch": mac_arch,
                                },
                                ensure_ascii=False,
                            ),
                            encoding="utf-8",
                        )
                        mm_pending.replace(mm_dir / "runtime.json")
                        if not markmap_runtime.runtime_ready():
                            raise RuntimeError("markmap runtime.json 写入后自检未通过")
                        log_fn("Markmap 思维导图官方完全体自检通过！")
                    except Exception as exc:
                        msg = f"Markmap 思维导图: {exc}"
                        log_fn(msg)
                        errors.append(msg)

            # Clear only stale/fallback lanshu demos (never delete already-fresh HyperFrames demos) and pre-warm missing demos.
            if lanshu_runtime.runtime_ready():
                stale_demos = data_dir / "video-style-demos" / "lanshu"
                if stale_demos.is_dir():
                    try:
                        from scripts.style_demos import is_demo_fresh
                        from scripts.video_schemes import LANSHU_STYLES
                        for var in LANSHU_STYLES:
                            if not is_demo_fresh(data_dir, "lanshu", var, require_hyperframes=True):
                                (stale_demos / f"{var}.mp4").unlink(missing_ok=True)
                                (stale_demos / f"{var}.meta.json").unlink(missing_ok=True)
                    except Exception:
                        pass
                try:
                    from scripts.style_demos import ensure_all_style_demos_async
                    ensure_all_style_demos_async(data_dir, skill_dir=Path(__file__).resolve().parents[2])
                except Exception:
                    pass

            from .pixel_media import (
                flat_runtime_ready,
                jaycen_pixel_ready,
                lanshu_engine_mode,
                markmap_runtime_ready,
                pixel_word_align_ready,
            )

            final_hf = lanshu_engine_mode() == "hyperframes"
            final_mm = markmap_runtime_ready()
            final_flat = flat_runtime_ready()
            final_jc = jaycen_pixel_ready()
            final_word = pixel_word_align_ready()
            if final_hf and final_mm and final_flat and final_jc and final_word:
                return _write_status(
                    data_dir,
                    state="ready",
                    stage="线上完全体已就绪（HyperFrames + Jaycen 像素 + Markmap 导图 + Flat 平涂矢量 + Whisper 对齐）",
                    progress=100,
                    error=None,
                    logs=logs,
                )

            err_text = "；".join(errors) if errors else "部分完全体组件尚未就绪"
            return _write_status(
                data_dir,
                state="failed",
                stage="完全体自动补齐存在失败项",
                progress=90 if (final_hf or final_mm or final_flat or final_word) else 50,
                error=err_text,
                logs=logs,
            )
        finally:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass


def ensure_full_video_runtime_async(data_dir: Path, *, force: bool = False) -> bool:
    """Start non-blocking background provisioning if full runtime is not yet ready."""
    if not force:
        if os.environ.get("PYTEST_CURRENT_TEST"):
            return False
        if os.environ.get("ACQUISITION_AUTO_VIDEO_RUNTIME", "1").strip().lower() in ("0", "false", "no", "off"):
            return False
        if os.environ.get("ACQUISITION_LANSHU_RUNTIME", "").strip():
            return False
        current = runtime_status(data_dir)
        if current["full_ready"]:
            return False

    key = str(Path(data_dir).resolve())
    with _THREAD_LOCK:
        existing = _ACTIVE_THREADS.get(key)
        if existing and existing.is_alive():
            return False
        if _is_install_locked(data_dir):
            return False

        def _runner() -> None:
            try:
                provision_full_runtime(Path(data_dir), force=force)
            except Exception as exc:
                LOG.exception("Background video runtime provisioning failed: %s", exc)
                try:
                    _write_status(
                        Path(data_dir),
                        state="failed",
                        stage="后台补齐异常中断",
                        progress=0,
                        error=str(exc),
                        logs=[f"异常: {exc}"],
                    )
                except OSError:
                    pass

        thread = Thread(target=_runner, name="video-runtime-setup", daemon=True)
        _ACTIVE_THREADS[key] = thread
        thread.start()
        return True
