"""Pluggable Demo & Distribution Storage Backend (`local_server` <-> Tencent COS / S3)
plus aggressive showcase-grade Demo compression (WebP images + 360p low-bitrate MP4 videos).

Architecture:
1. Local Server Mode (default when COS/OSS env vars are unset):
   `LocalDiskDemoStorage` stores compressed Demo assets under `<data_dir>/workshop-demos/`
   and issues short-lived HMAC-signed PUT upload URLs (`/api/admin/local-workshop/demos/direct-upload/{token}`).
2. Cloud Object Storage Mode (`WORKSHOP_DEMO_STORAGE=oss`, verified on Tencent Cloud COS):
   `S3CompatibleOssDemoStorage` supports BOTH Tencent Cloud COS Native V5 (virtual-hosted-style
   `https://<bucket>.cos.<region>.myqcloud.com/<key>`) and S3 SigV4 using pure Python stdlib.
   Security & CORS-aware design:
   - Demo `<img>` / `<video>` playback (with HTTP 206 Range), Agent installer downloads, and
     plugin pack downloads all use short-lived **COS Presigned GET URLs** (ZERO server bandwidth,
     works even on Tencent COS Lite buckets without CORS!).
   - Native clients (`vcat_agent`) upload directly to COS via **length-locked + content-type-locked
     Presigned PUT** (tampering even 1 byte is rejected with 403 at COS gateway).
   - Browser manual uploads default to server-proxy upload into COS when `browser_direct_upload=False`
     (avoiding browser CORS preflight issues on COS Lite buckets), and can switch to browser direct PUT
     anytime via `WORKSHOP_OSS_BROWSER_DIRECT_UPLOAD=1`.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import hmac
import io
import json
import logging
import mimetypes
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import tempfile
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlparse
import urllib.request

from fastapi import HTTPException
from PIL import Image

from ..db import now, uid

LOG = logging.getLogger("acquisition.local_workshop.demo_storage")

# Aggressive showcase-only Demo compression defaults (optimized for minimal server/COS bandwidth)
DEMO_COMPRESS_DEFAULTS: dict[str, Any] = {
    "image_max_short_edge": 480,
    "image_max_long_edge": 720,
    "image_format": "webp",
    "image_quality": 72,
    "video_short_edge": 360,
    "video_fps": 12,
    "video_crf": 32,
    "video_max_bitrate_kbps": 260,
    "video_audio_bitrate_kbps": 32,
    "video_max_duration_sec": 30,  # Default showcase clip length (configurable up to 300s)
    "max_upload_image_mb": 10.0,
    "max_upload_video_mb": 60.0,
}

ALLOWED_DEMO_CONTENT_TYPES: frozenset[str] = frozenset({
    "image/webp",
    "image/png",
    "image/jpeg",
    "video/mp4",
    "video/webm",
    "video/quicktime",
    "application/octet-stream",
})


def _safe_segment(raw: str, fallback: str = "skill") -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "-", str(raw or "").strip()).strip("-.")
    return (cleaned or fallback)[:96]


def _validate_upload_content_type(content_type: str, filename: str) -> str:
    ct = str(content_type or "").split(";", 1)[0].strip().lower()
    ext = Path(filename or "").suffix.lower()
    if ext in (".html", ".htm", ".svg", ".js", ".mjs", ".exe", ".sh", ".bat"):
        raise HTTPException(422, f"安全限制：不允许上传 {ext} 类型文件作为 Demo 资产")
    if not ct or ct == "application/octet-stream":
        guessed = (mimetypes.guess_type(filename or "")[0] or "").lower()
        ct = guessed or "application/octet-stream"
    if ct not in ALLOWED_DEMO_CONTENT_TYPES:
        raise HTTPException(422, f"不支持的 Demo 媒体类型: {ct}")
    return ct


def compress_demo_image_bytes(
    raw_bytes: bytes,
    orig_filename: str = "demo.png",
    *,
    max_short_edge: int = DEMO_COMPRESS_DEFAULTS["image_max_short_edge"],
    max_long_edge: int = DEMO_COMPRESS_DEFAULTS["image_max_long_edge"],
    quality: int = DEMO_COMPRESS_DEFAULTS["image_quality"],
) -> dict[str, Any]:
    """Compress any PNG/JPG/WebP image into an ultra-lightweight showcase WebP (~10-50 KB)."""
    orig_size = len(raw_bytes)
    try:
        im = Image.open(io.BytesIO(raw_bytes))
        im.load()
    except Exception as exc:
        raise HTTPException(422, f"无法解析上传的 Demo 图片: {exc}") from exc

    rgb = im.convert("RGB")
    w, h = rgb.size
    short_e, long_e = (w, h) if w <= h else (h, w)
    scale = min(1.0, max_short_edge / max(1, short_e), max_long_edge / max(1, long_e))
    if scale < 0.99:
        nw = max(160, int(round(w * scale)))
        nh = max(160, int(round(h * scale)))
        rgb = rgb.resize((nw, nh), Image.Resampling.LANCZOS)
    else:
        nw, nh = w, h

    out_buf = io.BytesIO()
    fmt = "WEBP"
    ext = ".webp"
    mime = "image/webp"
    try:
        rgb.save(out_buf, format="WEBP", quality=quality, method=6)
    except Exception:
        out_buf = io.BytesIO()
        rgb.save(out_buf, format="JPEG", quality=max(65, quality), optimize=True)
        fmt = "JPEG"
        ext = ".jpg"
        mime = "image/jpeg"

    compressed = out_buf.getvalue()
    orig_ext = Path(orig_filename or "").suffix.lower()
    if len(compressed) >= orig_size and orig_ext in (".webp", ".jpg", ".jpeg", ".png") and scale >= 0.99:
        compressed = raw_bytes
        ext = orig_ext
        mime = mimetypes.guess_type(orig_filename)[0] or mime

    ratio = round((1.0 - len(compressed) / max(1, orig_size)) * 100.0, 1)
    return {
        "bytes": compressed,
        "ext": ext,
        "mime_type": mime,
        "format": fmt.lower(),
        "width": nw,
        "height": nh,
        "original_size_bytes": orig_size,
        "size_bytes": len(compressed),
        "saved_percent": max(0.0, ratio),
    }


def compress_demo_video_bytes(
    raw_bytes: bytes,
    orig_filename: str = "demo.mp4",
    *,
    short_edge: int = DEMO_COMPRESS_DEFAULTS["video_short_edge"],
    fps: int = DEMO_COMPRESS_DEFAULTS["video_fps"],
    crf: int = DEMO_COMPRESS_DEFAULTS["video_crf"],
    max_bitrate_kbps: int = DEMO_COMPRESS_DEFAULTS["video_max_bitrate_kbps"],
    audio_bitrate_kbps: int = DEMO_COMPRESS_DEFAULTS["video_audio_bitrate_kbps"],
    max_duration_sec: int | None = DEMO_COMPRESS_DEFAULTS["video_max_duration_sec"],
) -> dict[str, Any]:
    """Transcode & aggressively compress a Demo video (360p @ 12fps, CRF 32, mono 32k audio, optional clip cap)."""
    orig_size = len(raw_bytes)
    ffmpeg_bin = shutil.which("ffmpeg")
    ffprobe_bin = shutil.which("ffprobe")
    orig_ext = Path(orig_filename or "").suffix.lower() or ".mp4"
    if not ffmpeg_bin:
        return {
            "bytes": raw_bytes,
            "ext": orig_ext if orig_ext in (".mp4", ".webm", ".mov") else ".mp4",
            "mime_type": mimetypes.guess_type(orig_filename)[0] or "video/mp4",
            "width": None,
            "height": None,
            "duration_sec": None,
            "original_size_bytes": orig_size,
            "size_bytes": orig_size,
            "saved_percent": 0.0,
            "transcoded": False,
        }

    with tempfile.TemporaryDirectory(prefix="ws-demo-vcomp-") as tmpdir:
        in_path = Path(tmpdir) / f"in{orig_ext}"
        out_path = Path(tmpdir) / "out.mp4"
        in_path.write_bytes(raw_bytes)

        src_w, src_h, src_dur = 0, 0, 0.0
        if ffprobe_bin:
            try:
                pr = subprocess.run(
                    [
                        ffprobe_bin,
                        "-v",
                        "error",
                        "-show_entries",
                        "stream=width,height:format=duration",
                        "-of",
                        "json",
                        str(in_path),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                if pr.returncode == 0:
                    meta = json.loads(pr.stdout or "{}")
                    for st in meta.get("streams") or []:
                        if st.get("width") and st.get("height"):
                            src_w, src_h = int(st["width"]), int(st["height"])
                            break
                    src_dur = float((meta.get("format") or {}).get("duration") or 0.0)
            except Exception:
                pass

        fast_ffmpeg = os.environ.get("ACQUISITION_TEST_FAST_FFMPEG") == "1"
        enc_fps = min(int(fps), 6) if fast_ffmpeg else int(fps)
        scale_flags = "fast_bilinear" if fast_ffmpeg else "lanczos"
        ff_preset = "ultrafast" if fast_ffmpeg else "veryfast"
        eff_max_dur = min(int(max_duration_sec), 2) if (fast_ffmpeg and max_duration_sec) else (2 if fast_ffmpeg else max_duration_sec)

        if src_w and src_h:
            if src_w <= src_h:
                tw = min(src_w, short_edge)
                tw = tw if tw % 2 == 0 else max(240, tw - 1)
                vf = f"fps={enc_fps},scale={tw}:-2:flags={scale_flags},format=yuv420p"
            else:
                th = min(src_h, short_edge)
                th = th if th % 2 == 0 else max(240, th - 1)
                vf = f"fps={enc_fps},scale=-2:{th}:flags={scale_flags},format=yuv420p"
        else:
            vf = f"fps={enc_fps},scale='if(lte(iw,ih),min(iw,{short_edge}),-2)':'if(gt(iw,ih),min(ih,{short_edge}),-2)':flags={scale_flags},format=yuv420p"

        cmd = [ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error", "-i", str(in_path)]
        if eff_max_dur and eff_max_dur > 0:
            cmd.extend(["-t", str(int(eff_max_dur))])
        if fast_ffmpeg:
            cmd.extend(["-threads", "2"])
        cmd.extend([
            "-vf", vf,
            "-c:v", "libx264",
            "-preset", ff_preset,
            "-crf", str(crf),
            "-maxrate", f"{max_bitrate_kbps}k",
            "-bufsize", f"{max_bitrate_kbps * 2}k",
            "-pix_fmt", "yuv420p",
            "-c:a", "aac",
            "-ac", "1",
            "-b:a", f"{audio_bitrate_kbps}k",
            "-movflags", "+faststart",
            str(out_path),
        ])

        res = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        if res.returncode != 0 or not out_path.is_file() or out_path.stat().st_size == 0:
            LOG.warning("Demo video compression failed, keeping original: %s", (res.stderr or "")[-240:])
            return {
                "bytes": raw_bytes,
                "ext": orig_ext if orig_ext in (".mp4", ".webm", ".mov") else ".mp4",
                "mime_type": "video/mp4",
                "width": src_w or None,
                "height": src_h or None,
                "duration_sec": round(src_dur, 2) if src_dur else None,
                "original_size_bytes": orig_size,
                "size_bytes": orig_size,
                "saved_percent": 0.0,
                "transcoded": False,
            }

        out_bytes = out_path.read_bytes()
        out_w, out_h, out_dur = src_w, src_h, min(src_dur, float(max_duration_sec or src_dur)) if src_dur else 0.0
        if ffprobe_bin:
            try:
                pr2 = subprocess.run(
                    [
                        ffprobe_bin,
                        "-v",
                        "error",
                        "-show_entries",
                        "stream=width,height:format=duration",
                        "-of",
                        "json",
                        str(out_path),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                if pr2.returncode == 0:
                    m2 = json.loads(pr2.stdout or "{}")
                    for st in m2.get("streams") or []:
                        if st.get("width") and st.get("height"):
                            out_w, out_h = int(st["width"]), int(st["height"])
                            break
                    out_dur = float((m2.get("format") or {}).get("duration") or out_dur)
            except Exception:
                pass

        if len(out_bytes) >= orig_size and (not max_duration_sec or (src_dur and src_dur <= max_duration_sec + 0.5)):
            out_bytes = raw_bytes
            transcoded = False
        else:
            transcoded = True

        saved_pct = round(max(0.0, (1.0 - len(out_bytes) / max(1, orig_size)) * 100.0), 1)
        return {
            "bytes": out_bytes,
            "ext": ".mp4",
            "mime_type": "video/mp4",
            "width": out_w or None,
            "height": out_h or None,
            "duration_sec": round(out_dur, 2) if out_dur else None,
            "original_size_bytes": orig_size,
            "size_bytes": len(out_bytes),
            "saved_percent": saved_pct,
            "transcoded": transcoded,
            "clipped_from_sec": round(src_dur, 2) if (max_duration_sec and src_dur and src_dur > max_duration_sec + 0.5) else None,
        }


def extract_demo_video_cover_bytes(
    video_bytes: bytes,
    orig_filename: str = "demo.mp4",
    *,
    target_sec: float = 1.5,
) -> dict[str, Any] | None:
    """Extract one representative frame from a Demo video at write time and compress it into a tiny static cover image."""
    if not video_bytes:
        return None
    orig_ext = Path(orig_filename or "").suffix.lower()
    if orig_ext not in (".mp4", ".webm", ".mov"):
        orig_ext = ".mp4"

    # Fast path: PyAV decode a single representative frame directly from memory
    try:
        import av

        with av.open(io.BytesIO(video_bytes)) as container:
            vstream = next((s for s in container.streams if s.type == "video"), None)
            if vstream is not None:
                dur = float(container.duration) / float(av.time_base) if container.duration else 0.0
                seek_sec = min(target_sec, dur * 0.35) if dur > 0.6 else 0.0
                if seek_sec > 0.1:
                    try:
                        container.seek(int(seek_sec * av.time_base), any_frame=False, backward=True)
                    except Exception:
                        pass
                chosen_img = None
                for frame in container.decode(vstream):
                    t = float(frame.time) if frame.time is not None else 0.0
                    chosen_img = frame.to_image()
                    if t >= max(0.0, seek_sec - 0.15):
                        break
                if chosen_img is None:
                    try:
                        container.seek(0)
                    except Exception:
                        pass
                    for frame in container.decode(vstream):
                        chosen_img = frame.to_image()
                        break
                if chosen_img is not None:
                    png_buf = io.BytesIO()
                    chosen_img.convert("RGB").save(png_buf, format="PNG")
                    return compress_demo_image_bytes(png_buf.getvalue(), "cover.png")
    except Exception as exc:
        LOG.debug("PyAV demo video cover extract fallback for %s: %s", orig_filename, exc)

    # Fallback: ffmpeg CLI single-frame grab
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        return None
    try:
        with tempfile.TemporaryDirectory(prefix="ws-demo-vcover-") as tmpdir:
            in_path = Path(tmpdir) / f"in{orig_ext}"
            out_path = Path(tmpdir) / "cover.png"
            in_path.write_bytes(video_bytes)
            for ss in (str(target_sec), "0.2", "0"):
                proc = subprocess.run(
                    [
                        ffmpeg_bin,
                        "-y",
                        "-hide_banner",
                        "-loglevel",
                        "error",
                        "-nostdin",
                        "-ss",
                        ss,
                        "-i",
                        str(in_path),
                        "-frames:v",
                        "1",
                        str(out_path),
                    ],
                    capture_output=True,
                    timeout=15,
                    check=False,
                )
                if proc.returncode == 0 and out_path.is_file() and out_path.stat().st_size > 200:
                    return compress_demo_image_bytes(out_path.read_bytes(), "cover.png")
    except Exception as exc:
        LOG.warning("ffmpeg demo video cover extract failed for %s: %s", orig_filename, exc)
    return None


# ---------- Pluggable Storage Backends (LocalDisk <-> Tencent COS / S3) ----------

def _make_signed_server_token(secret: bytes, claims: dict[str, Any]) -> str:
    payload_b64 = _b64url_encode(json.dumps(claims, separators=(",", ":")).encode("utf-8"))
    sig = hmac.new(secret, payload_b64.encode("ascii"), hashlib.sha256).hexdigest()[:32]
    return f"{payload_b64}.{sig}"


def _verify_signed_server_token(secret: bytes, token: str) -> dict[str, Any]:
    if "." not in str(token or ""):
        raise HTTPException(403, "上传凭证格式无效")
    payload_b64, sig = token.rsplit(".", 1)
    expected = hmac.new(secret, payload_b64.encode("ascii"), hashlib.sha256).hexdigest()[:32]
    if not hmac.compare_digest(expected, sig):
        raise HTTPException(403, "上传凭证签名校验失败")
    try:
        claims = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
    except Exception as exc:
        raise HTTPException(403, "上传凭证解析失败") from exc
    if int(claims.get("exp") or 0) < int(time.time()):
        raise HTTPException(403, "上传凭证已过期，请重新申请")
    return claims


class LocalDiskDemoStorage:
    """Stores compressed Demo assets on server disk; uses identical presign -> PUT -> commit flow."""

    storage_mode = "local_server"
    browser_direct_upload = False

    def __init__(self, data_dir: Path, signing_secret: str) -> None:
        self.root = Path(data_dir).resolve() / "workshop-demos"
        self.root.mkdir(parents=True, exist_ok=True)
        self._secret = signing_secret.encode("utf-8")

    def make_object_key(self, skill_id: str, filename: str) -> str:
        return f"{_safe_segment(skill_id)}/{Path(filename).name}"

    def resolve_local_path(self, object_key: str) -> Path:
        parts = [p for p in str(object_key or "").split("/") if p]
        if len(parts) != 2 or ".." in parts:
            raise HTTPException(400, "非法 Demo 对象路径")
        skill_seg = _safe_segment(parts[0], "")
        fname = Path(parts[1]).name
        if not skill_seg or fname != parts[1]:
            raise HTTPException(400, "非法 Demo 文件名")
        base_dir = (self.root / skill_seg).resolve()
        target = (base_dir / fname).resolve()
        try:
            target.relative_to(base_dir)
        except ValueError as exc:
            raise HTTPException(403, "越权访问 Demo 存储目录") from exc
        return target

    def put_bytes(self, skill_id: str, filename: str, data: bytes, *, content_type: str = "") -> dict[str, Any]:
        key = self.make_object_key(skill_id, filename)
        target = self.resolve_local_path(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        etag = hashlib.sha256(data).hexdigest()[:16]
        return {
            "storage_mode": self.storage_mode,
            "object_key": key,
            "filename": target.name,
            "asset_url": self.get_read_url(skill_id, target.name),
            "size_bytes": len(data),
            "etag": etag,
        }

    def get_read_url(self, skill_id: str, filename: str, *, object_key: str | None = None, expires_in: int = 3600) -> str:
        return f"/api/admin/local-workshop/demos/{_safe_segment(skill_id)}/assets/{Path(filename).name}"

    def delete_object(self, skill_id: str, filename: str, *, object_key: str | None = None) -> None:
        key = object_key or self.make_object_key(skill_id, filename)
        try:
            p = self.resolve_local_path(key)
            if p.is_file():
                p.unlink()
        except Exception:
            pass

    def issue_presigned_upload(
        self,
        *,
        skill_id: str,
        filename: str,
        content_type: str,
        size_bytes: int,
        user_id: str,
        max_duration_sec: int | None = None,
        expires_in: int = 300,
        for_native_client: bool = False,
    ) -> dict[str, Any]:
        ct = _validate_upload_content_type(content_type, filename)
        token_id = secrets.token_urlsafe(18)
        exp = int(time.time()) + max(60, min(900, int(expires_in)))
        claims = {
            "tid": token_id,
            "sid": _safe_segment(skill_id),
            "raw_sid": skill_id,
            "fn": Path(filename or "demo.bin").name[:80],
            "ct": ct[:80],
            "sz": int(size_bytes),
            "uid": user_id,
            "max_dur": max_duration_sec,
            "exp": exp,
        }
        token = _make_signed_server_token(self._secret, claims)
        return {
            "storage_mode": self.storage_mode,
            "upload_transport": "server_direct",
            "upload_method": "PUT",
            "upload_url": f"/api/admin/local-workshop/demos/direct-upload/{token}",
            "upload_token": token,
            "headers": {"Content-Type": claims["ct"]},
            "expires_in": exp - int(time.time()),
            "object_key": self.make_object_key(skill_id, claims["fn"]),
        }

    def verify_upload_token(self, token: str) -> dict[str, Any]:
        return _verify_signed_server_token(self._secret, token)

    def describe(self) -> dict[str, Any]:
        return {
            "storage_mode": self.storage_mode,
            "provider": "local_disk",
            "cos_enabled": False,
            "browser_direct_upload": False,
        }


_COS_NAMESPACE_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")


def _normalize_cos_namespace(raw: str | None) -> str:
    val = str(raw or "").strip().strip("/").strip("-").lower()
    if not val:
        return ""
    if not _COS_NAMESPACE_RE.fullmatch(val):
        raise ValueError(f"非法的 WORKSHOP_COS_NAMESPACE 值：{raw!r}（仅允许小写字母、数字与连字符）")
    return val


def resolve_workshop_cos_namespace() -> str:
    """Resolve optional COS path isolation namespace (empty for prod, e.g. 'test' for test env)."""
    return _normalize_cos_namespace(os.getenv("WORKSHOP_COS_NAMESPACE"))


def workshop_cos_prefix(category: str, *, namespace: str | None = None) -> str:
    """Build Tencent COS prefix preserving `workshop-*/*` sub-account policy boundaries.

    - Production (`namespace=""`): `workshop-demos`, `workshop-plugin-packs`, `workshop-agent-installers`
    - Test (`namespace="test"`): `workshop-test-demos`, `workshop-test-plugin-packs`, `workshop-test-agent-installers`
    """
    cat = str(category or "").strip().strip("/")
    ns = resolve_workshop_cos_namespace() if namespace is None else _normalize_cos_namespace(namespace)
    if not cat:
        return f"workshop-{ns}" if ns else "workshop"
    return f"workshop-{ns}-{cat}" if ns else f"workshop-{cat}"


class S3CompatibleOssDemoStorage:
    """Zero-dependency Tencent Cloud COS (Native V5 virtual-hosted) & S3 SigV4 object storage driver.

    Supports:
    - Direct COS object PUT/HEAD/DELETE from backend (for compressed Demos, plugin packs, agent installers)
    - Short-lived Presigned GET URLs (direct <img>/<video> Range 206 playback & direct installer/pack downloads)
    - Length-locked & Content-Type-locked Presigned PUT for native clients (vcat_agent) or CORS-enabled browsers
    - Automatic server-proxy PUT fallback for browsers when running on COS Lite buckets without CORS
    """

    storage_mode = "oss"

    def __init__(
        self,
        *,
        endpoint: str,
        bucket: str,
        access_key: str,
        secret_key: str,
        region: str = "ap-beijing",
        prefix: str = "workshop-demos",
        cdn_domain: str = "",
        signing_secret: str = "",
        browser_direct_upload: bool | None = None,
        provider: str = "auto",
        namespace: str = "",
    ) -> None:
        self.bucket = bucket.strip()
        self.access_key = access_key.strip()
        self.secret_key = secret_key.strip()
        self.region = region.strip() or "ap-beijing"
        self.namespace = _normalize_cos_namespace(namespace)
        self.allowed_write_prefix = f"workshop-{self.namespace}-" if self.namespace else ""
        self.prefix = prefix.strip("/")
        self.cdn_domain = cdn_domain.rstrip("/")

        raw_ep = endpoint.strip().rstrip("/")
        if not raw_ep:
            raw_ep = f"https://{self.bucket}.cos.{self.region}.myqcloud.com"
        elif "://" not in raw_ep:
            raw_ep = f"https://{raw_ep}"
        self.endpoint = raw_ep
        parsed = urlparse(self.endpoint)
        self.scheme = parsed.scheme or "https"
        self.host = parsed.netloc
        self.is_tencent_cos = (
            provider == "tencent_cos"
            or "myqcloud.com" in self.host.lower()
        )
        # Default: browser_direct_upload=True (standard COS with CORS & S3/OSS); set False explicitly for no-CORS buckets
        self.browser_direct_upload = True if browser_direct_upload is None else bool(browser_direct_upload)
        # Virtual-hosted style when bucket is already in host (standard for Tencent COS)
        self.virtual_hosted = self.is_tencent_cos or self.host.lower().startswith(f"{self.bucket.lower()}.")
        if self.is_tencent_cos and not self.host.lower().startswith(f"{self.bucket.lower()}."):
            self.host = f"{self.bucket}.cos.{self.region}.myqcloud.com"
            self.endpoint = f"{self.scheme}://{self.host}"
            self.virtual_hosted = True

        sec = signing_secret or hashlib.sha256(f"{self.bucket}:{self.region}:{self.access_key}".encode()).hexdigest()
        self._proxy_secret = sec.encode("utf-8")

    def make_object_key(self, skill_id: str, filename: str) -> str:
        rel = f"{_safe_segment(skill_id)}/{Path(filename).name}"
        return f"{self.prefix}/{rel}" if self.prefix else rel

    def _cos_v5_presign(
        self,
        method: str,
        object_key: str,
        *,
        expires_in: int = 3600,
        sign_headers: dict[str, str] | None = None,
        query_params: dict[str, str] | None = None,
    ) -> str:
        uri = "/" + quote(object_key.lstrip("/"), safe="/")
        now_ts = int(time.time())
        ttl = max(60, min(86400, int(expires_in)))
        kt = f"{now_ts - 60};{now_ts + ttl}"
        sign_key = hmac.new(self.secret_key.encode("utf-8"), kt.encode("utf-8"), hashlib.sha1).hexdigest()

        hdrs = {"host": self.host}
        if sign_headers:
            for k, v in sign_headers.items():
                hdrs[k.lower().strip()] = str(v).strip()
        hdr_keys = sorted(hdrs.keys())
        hdr_list = ";".join(hdr_keys)
        http_hdrs = "&".join(f"{quote(k, safe='')}={quote(hdrs[k], safe='')}" for k in hdr_keys)

        qps: dict[str, str] = {}
        if query_params:
            for k, v in query_params.items():
                qps[k.lower().strip()] = str(v)
        qp_keys = sorted(qps.keys())
        qp_list = ";".join(qp_keys)
        http_params = "&".join(f"{quote(k, safe='')}={quote(qps[k], safe='')}" for k in qp_keys)

        http_str = f"{method.lower()}\n{uri}\n{http_params}\n{http_hdrs}\n"
        sts = f"sha1\n{kt}\n{hashlib.sha1(http_str.encode('utf-8')).hexdigest()}\n"
        sig = hmac.new(sign_key.encode("utf-8"), sts.encode("utf-8"), hashlib.sha1).hexdigest()

        auth_qs = (
            f"q-sign-algorithm=sha1"
            f"&q-ak={quote(self.access_key, safe='')}"
            f"&q-sign-time={quote(kt, safe='')}"
            f"&q-key-time={quote(kt, safe='')}"
            f"&q-header-list={quote(hdr_list, safe='')}"
            f"&q-url-param-list={quote(qp_list, safe='')}"
            f"&q-signature={sig}"
        )
        extra_qs = "&".join(f"{quote(k, safe='')}={quote(v, safe='')}" for k, v in (query_params or {}).items())
        full_qs = f"{extra_qs}&{auth_qs}" if extra_qs else auth_qs
        return f"{self.scheme}://{self.host}{uri}?{full_qs}"

    def _sigv4_presign(
        self,
        method: str,
        object_key: str,
        *,
        expires_in: int = 3600,
        query_params: dict[str, str] | None = None,
    ) -> str:
        clean_key = object_key.lstrip("/")
        canonical_uri = (
            f"/{quote(clean_key, safe='/')}"
            if self.virtual_hosted
            else f"/{quote(self.bucket)}/{quote(clean_key, safe='/')}"
        )
        now_dt = datetime.now(timezone.utc)
        amz_date = now_dt.strftime("%Y%m%dT%H%M%SZ")
        date_stamp = now_dt.strftime("%Y%m%d")
        scope = f"{date_stamp}/{self.region}/s3/aws4_request"
        params = [
            ("X-Amz-Algorithm", "AWS4-HMAC-SHA256"),
            ("X-Amz-Credential", f"{self.access_key}/{scope}"),
            ("X-Amz-Date", amz_date),
            ("X-Amz-Expires", str(max(60, min(86400, int(expires_in))))),
            ("X-Amz-SignedHeaders", "host"),
        ]
        if query_params:
            for k, v in query_params.items():
                params.append((k, str(v)))
        params.sort(key=lambda item: item[0])
        qs = "&".join(f"{quote(k, safe='')}={quote(v, safe='')}" for k, v in params)
        canonical_req = f"{method}\n{canonical_uri}\n{qs}\nhost:{self.host}\n\nhost\nUNSIGNED-PAYLOAD"
        str_to_sign = (
            f"AWS4-HMAC-SHA256\n{amz_date}\n{scope}\n"
            f"{hashlib.sha256(canonical_req.encode('utf-8')).hexdigest()}"
        )

        def _sign(k: bytes, msg: str) -> bytes:
            return hmac.new(k, msg.encode("utf-8"), hashlib.sha256).digest()

        k_date = _sign(("AWS4" + self.secret_key).encode("utf-8"), date_stamp)
        k_region = _sign(k_date, self.region)
        k_service = _sign(k_region, "s3")
        k_signing = _sign(k_service, "aws4_request")
        sig = hmac.new(k_signing, str_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
        return f"{self.scheme}://{self.host}{canonical_uri}?{qs}&X-Amz-Signature={sig}"

    def presign_url(
        self,
        method: str,
        object_key: str,
        *,
        expires_in: int = 3600,
        sign_headers: dict[str, str] | None = None,
        query_params: dict[str, str] | None = None,
    ) -> str:
        if self.is_tencent_cos:
            return self._cos_v5_presign(
                method,
                object_key,
                expires_in=expires_in,
                sign_headers=sign_headers,
                query_params=query_params,
            )
        return self._sigv4_presign(method, object_key, expires_in=expires_in, query_params=query_params)

    def presign_get_url(
        self,
        object_key: str,
        *,
        expires_in: int = 3600,
        attachment_filename: str | None = None,
    ) -> str:
        clean_key = object_key.lstrip("/")
        if self.cdn_domain and not attachment_filename:
            return f"{self.cdn_domain}/{quote(clean_key, safe='/')}"
        qp = None
        if attachment_filename:
            safe_fn = Path(attachment_filename).name.replace('"', "")
            qp = {"response-content-disposition": f'attachment; filename="{safe_fn}"'}
        return self.presign_url("GET", clean_key, expires_in=expires_in, query_params=qp)

    def _assert_write_key_allowed(self, clean_key: str) -> None:
        if self.allowed_write_prefix and not clean_key.startswith(self.allowed_write_prefix):
            raise PermissionError(
                f"COS 路径隔离拦截：当前环境命名空间 ({self.namespace}) 仅允许写入 "
                f"{self.allowed_write_prefix}*，拒绝写入越界路径 {clean_key}"
            )

    def put_object(
        self,
        object_key: str,
        data: bytes,
        *,
        content_type: str = "application/octet-stream",
        timeout: int = 120,
    ) -> dict[str, Any]:
        clean_key = object_key.lstrip("/")
        self._assert_write_key_allowed(clean_key)
        ct = str(content_type or mimetypes.guess_type(clean_key)[0] or "application/octet-stream")
        put_url = self.presign_url(
            "PUT",
            clean_key,
            expires_in=max(300, timeout + 60),
            sign_headers={"content-length": str(len(data)), "content-type": ct} if self.is_tencent_cos else None,
        )
        req = urllib.request.Request(
            put_url,
            data=data,
            method="PUT",
            headers={"Content-Type": ct, "Content-Length": str(len(data))},
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                etag = (resp.headers.get("ETag") or "").strip('"')
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:240]
            LOG.error("COS put_object failed key=%s status=%s detail=%s", clean_key, exc.code, detail)
            raise HTTPException(502, f"对象存储写入失败 (HTTP {exc.code})") from exc
        except URLError as exc:
            LOG.error("COS put_object network error key=%s err=%s", clean_key, exc)
            raise HTTPException(502, f"对象存储网络不可达: {exc.reason}") from exc

        return {
            "storage_mode": self.storage_mode,
            "object_key": clean_key,
            "size_bytes": len(data),
            "etag": etag or hashlib.sha256(data).hexdigest()[:16],
        }

    def put_file(
        self,
        object_key: str,
        file_path: Path,
        *,
        content_type: str = "application/octet-stream",
        timeout: int = 240,
    ) -> dict[str, Any]:
        data = Path(file_path).read_bytes()
        return self.put_object(object_key, data, content_type=content_type, timeout=timeout)

    def head_object(self, object_key: str, *, timeout: int = 12) -> dict[str, Any] | None:
        clean_key = object_key.lstrip("/")
        head_url = self.presign_url("HEAD", clean_key, expires_in=120)
        req = urllib.request.Request(head_url, method="HEAD")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return {
                    "exists": True,
                    "object_key": clean_key,
                    "size_bytes": int(resp.headers.get("Content-Length") or 0),
                    "etag": (resp.headers.get("ETag") or "").strip('"'),
                    "content_type": resp.headers.get("Content-Type") or "",
                }
        except HTTPError as exc:
            if exc.code == 404:
                return None
            LOG.warning("COS head_object status=%s key=%s", exc.code, clean_key)
            return None
        except Exception as exc:
            LOG.warning("COS head_object error key=%s err=%s", clean_key, exc)
            return None

    def get_object_bytes(self, object_key: str, *, timeout: int = 60, max_bytes: int | None = None) -> bytes | None:
        clean_key = object_key.lstrip("/")
        get_url = self.presign_url("GET", clean_key, expires_in=max(120, timeout + 60))
        req = urllib.request.Request(get_url, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if max_bytes is not None:
                    data = resp.read(max_bytes + 1)
                    if len(data) > max_bytes:
                        LOG.warning("COS get_object_bytes exceeded max_bytes=%s key=%s", max_bytes, clean_key)
                        return None
                    return data
                return resp.read()
        except HTTPError as exc:
            if exc.code == 404:
                return None
            LOG.warning("COS get_object_bytes status=%s key=%s", exc.code, clean_key)
            return None
        except Exception as exc:
            LOG.warning("COS get_object_bytes error key=%s err=%s", clean_key, exc)
            return None

    def download_to_file(self, object_key: str, dest_path: Path, *, timeout: int = 180) -> bool:
        clean_key = object_key.lstrip("/")
        get_url = self.presign_url("GET", clean_key, expires_in=max(300, timeout + 60))
        req = urllib.request.Request(get_url, method="GET")
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest_path.with_suffix(dest_path.suffix + ".cos.tmp")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp, tmp.open("wb") as fh:
                while True:
                    chunk = resp.read(256 * 1024)
                    if not chunk:
                        break
                    fh.write(chunk)
            tmp.replace(dest_path)
            return True
        except HTTPError as exc:
            tmp.unlink(missing_ok=True)
            if exc.code != 404:
                LOG.warning("COS download_to_file status=%s key=%s", exc.code, clean_key)
            return False
        except Exception as exc:
            tmp.unlink(missing_ok=True)
            LOG.warning("COS download_to_file error key=%s err=%s", clean_key, exc)
            return False

    def put_bytes(self, skill_id: str, filename: str, data: bytes, *, content_type: str = "") -> dict[str, Any]:
        key = self.make_object_key(skill_id, filename)
        ct = content_type or mimetypes.guess_type(filename)[0] or "application/octet-stream"
        res = self.put_object(key, data, content_type=ct)
        return {
            **res,
            "filename": Path(filename).name,
            "asset_url": self.get_read_url(skill_id, filename, object_key=key),
        }

    def get_read_url(
        self,
        skill_id: str,
        filename: str,
        *,
        object_key: str | None = None,
        expires_in: int = 3600,
    ) -> str:
        key = object_key or self.make_object_key(skill_id, filename)
        return self.presign_get_url(key, expires_in=expires_in)

    def delete_object(self, skill_id: str, filename: str, *, object_key: str | None = None) -> None:
        key = (object_key or self.make_object_key(skill_id, filename)).lstrip("/")
        if self.allowed_write_prefix and not key.startswith(self.allowed_write_prefix):
            LOG.warning(
                "COS delete_object blocked by namespace isolation (ns=%s allowed=%s* key=%s); skipping remote delete",
                self.namespace,
                self.allowed_write_prefix,
                key,
            )
            return
        del_url = self.presign_url("DELETE", key, expires_in=120)
        try:
            with urllib.request.urlopen(urllib.request.Request(del_url, method="DELETE"), timeout=15):
                pass
        except Exception as exc:
            LOG.warning("COS delete_object skipped key=%s err=%s", key, exc)

    def issue_presigned_upload(
        self,
        *,
        skill_id: str,
        filename: str,
        content_type: str,
        size_bytes: int,
        user_id: str,
        max_duration_sec: int | None = None,
        expires_in: int = 300,
        for_native_client: bool = False,
    ) -> dict[str, Any]:
        ct = _validate_upload_content_type(content_type, filename)
        safe_ext = Path(filename or "").suffix.lower() or (".mp4" if ct.startswith("video/") else ".webp")
        locked_name = f"u-{uid()[:10]}{safe_ext}"
        key = self.make_object_key(skill_id, locked_name)
        self._assert_write_key_allowed(key)

        # Native clients (vcat_agent) or CORS-enabled buckets get direct COS Presigned PUT with locked Content-Length!
        if for_native_client or self.browser_direct_upload:
            put_url = self.presign_url(
                "PUT",
                key,
                expires_in=expires_in,
                sign_headers={"content-length": str(int(size_bytes)), "content-type": ct} if self.is_tencent_cos else None,
            )
            put_headers = {"Content-Type": ct}
            if for_native_client:
                put_headers["Content-Length"] = str(int(size_bytes))
            return {
                "storage_mode": self.storage_mode,
                "upload_transport": "cos_direct",
                "upload_method": "PUT",
                "upload_url": put_url,
                "upload_token": "",
                "headers": put_headers,
                "expires_in": int(expires_in),
                "object_key": key,
                "filename": locked_name,
                "read_url": self.get_read_url(skill_id, locked_name, object_key=key),
            }

        # Browser upload on COS Lite (no CORS): server receives PUT, compresses, then writes straight to COS!
        exp = int(time.time()) + max(60, min(900, int(expires_in)))
        claims = {
            "tid": secrets.token_urlsafe(16),
            "sid": _safe_segment(skill_id),
            "raw_sid": skill_id,
            "fn": Path(filename or "demo.bin").name[:80],
            "ct": ct[:80],
            "sz": int(size_bytes),
            "uid": user_id,
            "max_dur": max_duration_sec,
            "exp": exp,
        }
        token = _make_signed_server_token(self._proxy_secret, claims)
        return {
            "storage_mode": self.storage_mode,
            "upload_transport": "server_proxy_to_cos",
            "upload_method": "PUT",
            "upload_url": f"/api/admin/local-workshop/demos/direct-upload/{token}",
            "upload_token": token,
            "headers": {"Content-Type": ct},
            "expires_in": exp - int(time.time()),
            "object_key": key,
            "filename": locked_name,
        }

    def verify_upload_token(self, token: str) -> dict[str, Any]:
        return _verify_signed_server_token(self._proxy_secret, token)

    def describe(self) -> dict[str, Any]:
        return {
            "storage_mode": self.storage_mode,
            "provider": "tencent_cos" if self.is_tencent_cos else "s3_compatible",
            "cos_enabled": True,
            "bucket": self.bucket,
            "region": self.region,
            "host": self.host,
            "namespace": self.namespace,
            "prefix": self.prefix,
            "allowed_write_prefix": self.allowed_write_prefix,
            "browser_direct_upload": self.browser_direct_upload,
            "read_mode": "cos_presigned_direct",
            "upload_mode": "cos_direct" if self.browser_direct_upload else "server_proxy_to_cos_and_agent_direct",
        }


def _b64url_encode(raw: bytes) -> str:
    import base64

    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64url_decode(s: str) -> bytes:
    import base64

    pad = "=" * ((4 - len(s) % 4) % 4)
    return base64.urlsafe_b64decode((s + pad).encode("ascii"))


def _resolve_cos_env() -> dict[str, Any] | None:
    """Resolve COS/OSS config from environment variables (or optional private registry file path)."""
    mode = str(os.getenv("WORKSHOP_DEMO_STORAGE") or "").strip().lower()
    bucket = str(
        os.getenv("WORKSHOP_OSS_BUCKET")
        or os.getenv("ACQ_COS_BUCKET")
        or os.getenv("COS_BUCKET")
        or ""
    ).strip()
    region = str(
        os.getenv("WORKSHOP_OSS_REGION")
        or os.getenv("ACQ_COS_REGION")
        or os.getenv("COS_REGION")
        or "ap-beijing"
    ).strip()
    endpoint = str(
        os.getenv("WORKSHOP_OSS_ENDPOINT")
        or os.getenv("ACQ_COS_ENDPOINT")
        or os.getenv("COS_ENDPOINT")
        or ""
    ).strip()
    ak = str(
        os.getenv("WORKSHOP_OSS_ACCESS_KEY")
        or os.getenv("ACQ_COS_SECRET_ID")
        or os.getenv("COS_SECRET_ID")
        or ""
    ).strip()
    sk = str(
        os.getenv("WORKSHOP_OSS_SECRET_KEY")
        or os.getenv("ACQ_COS_SECRET_KEY")
        or os.getenv("COS_SECRET_KEY")
        or ""
    ).strip()

    # Optional local private-config loader (explicit opt-in via env var; never hardcoded secrets in repo)
    priv_cfg_path = str(os.getenv("WORKSHOP_COS_PRIVATE_CONFIG") or "").strip()
    if priv_cfg_path and (not ak or not sk):
        p = Path(priv_cfg_path).expanduser()
        if p.is_file():
            try:
                vals = json.loads(p.read_text(encoding="utf-8")).get("values") or {}
                ak = ak or str(vals.get("acquisition_space_cos_secret_id") or "").strip()
                sk = sk or str(vals.get("acquisition_space_cos_secret_key") or "").strip()
            except Exception:
                pass

    if mode == "local_server":
        return None
    if not (bucket and ak and sk):
        return None
    if mode not in ("", "oss", "cos", "tencent_cos"):
        return None
    if not endpoint:
        endpoint = f"https://{bucket}.cos.{region}.myqcloud.com"
    browser_direct = str(os.getenv("WORKSHOP_OSS_BROWSER_DIRECT_UPLOAD") or "1").strip().lower() in ("1", "true", "yes")
    namespace = resolve_workshop_cos_namespace()
    default_prefix = workshop_cos_prefix("demos", namespace=namespace)
    explicit_prefix = str(os.getenv("WORKSHOP_OSS_PREFIX") or "").strip("/")
    prefix = explicit_prefix or default_prefix
    return {
        "endpoint": endpoint,
        "bucket": bucket,
        "region": region,
        "access_key": ak,
        "secret_key": sk,
        "prefix": prefix,
        "namespace": namespace,
        "cdn_domain": str(os.getenv("WORKSHOP_OSS_CDN_DOMAIN") or "").strip(),
        "browser_direct_upload": browser_direct,
    }


_PLATFORM_STORAGE_MANAGER: Any = None


def register_platform_storage_manager(storage_manager: Any) -> None:
    """Bind the main app's StorageManager so workshop seamlessly reuses SettingsPage OSS/COS config."""
    global _PLATFORM_STORAGE_MANAGER
    _PLATFORM_STORAGE_MANAGER = storage_manager


class PlatformOssDemoStorageAdapter:
    """Adapter bridging SettingsPage's unified StorageManager (Aliyun OSS / Tencent COS / S3)
    into the Local Workshop Demo/Pack/Installer storage protocol without duplicate configuration."""

    storage_mode = "oss"

    def __init__(self, oss_client: Any, *, signing_secret: str = "") -> None:
        self._client = oss_client
        self._cfg = oss_client.config
        self._proxy_secret = (signing_secret or self._cfg.access_key_secret or "workshop-platform-oss").encode("utf-8")
        raw_prefix = str(getattr(self._cfg, "normalized_prefix", "") or "").strip("/")
        self._base_prefix = "" if (not raw_prefix or raw_prefix.startswith("workshop")) else raw_prefix
        self.prefix = f"{self._base_prefix}/workshop-demos" if self._base_prefix else "workshop-demos"
        self.bucket = str(self._cfg.bucket or "").strip()
        self.region = str(self._cfg.resolved_region or "").strip()
        _, api_host, _ = self._cfg.public_endpoint_parts
        self.host = f"{self.bucket}.{api_host}" if (self.bucket and api_host and not self._cfg.path_style) else api_host
        self.browser_direct_upload = bool(getattr(self._cfg, "direct_upload", False))

    def _qualify_key(self, object_key: str) -> str:
        clean = str(object_key or "").lstrip("/")
        if self._base_prefix and not clean.startswith(f"{self._base_prefix}/"):
            return f"{self._base_prefix}/{clean}"
        return clean

    def make_object_key(self, skill_id: str, filename: str) -> str:
        safe_fn = Path(filename).name
        return self._qualify_key(f"workshop-demos/{_safe_segment(skill_id)}/{safe_fn}")

    def presign_get_url(
        self,
        object_key: str,
        *,
        expires_in: int = 3600,
        attachment_filename: str | None = None,
    ) -> str:
        key = self._qualify_key(object_key)
        return self._client.presign_url(
            "GET",
            key,
            expires=int(expires_in),
            download_filename=attachment_filename,
            inline=not bool(attachment_filename),
            use_public=True,
        )

    def put_object(
        self,
        object_key: str,
        data: bytes,
        *,
        content_type: str = "application/octet-stream",
        timeout: int = 120,
    ) -> dict[str, Any]:
        del timeout
        key = self._qualify_key(object_key)
        ct = str(content_type or mimetypes.guess_type(key)[0] or "application/octet-stream")
        try:
            res = self._client.put_bytes(key, data, content_type=ct)
        except Exception as exc:
            raise HTTPException(502, f"平台统一对象存储写入失败: {exc}") from exc
        return {
            "storage_mode": self.storage_mode,
            "object_key": key,
            "size_bytes": len(data),
            "etag": str(res.get("etag") or hashlib.sha256(data).hexdigest()[:16]),
        }

    def put_file(
        self,
        object_key: str,
        file_path: Path,
        *,
        content_type: str = "application/octet-stream",
        timeout: int = 240,
    ) -> dict[str, Any]:
        del timeout
        key = self._qualify_key(object_key)
        ct = str(content_type or mimetypes.guess_type(key)[0] or "application/octet-stream")
        try:
            res = self._client.put_file(key, Path(file_path), content_type=ct)
        except Exception as exc:
            raise HTTPException(502, f"平台统一对象存储文件上传失败: {exc}") from exc
        return {
            "storage_mode": self.storage_mode,
            "object_key": key,
            "size_bytes": int(res.get("bytes") or Path(file_path).stat().st_size),
            "etag": str(res.get("etag") or ""),
        }

    def head_object(self, object_key: str, *, timeout: int = 12) -> dict[str, Any] | None:
        del timeout
        key = self._qualify_key(object_key)
        try:
            meta = self._client.head_object(key)
        except Exception as exc:
            LOG.warning("Platform OSS head_object error key=%s err=%s", key, exc)
            return None
        if not meta or not meta.get("exists"):
            return None
        return {
            "exists": True,
            "object_key": key,
            "size_bytes": int(meta.get("bytes") or 0),
            "etag": str(meta.get("etag") or ""),
            "content_type": str(meta.get("content_type") or ""),
        }

    def download_to_file(self, object_key: str, dest_path: Path, *, timeout: int = 180) -> bool:
        key = self._qualify_key(object_key)
        if hasattr(self._client, "download_file"):
            try:
                dest_path.parent.mkdir(parents=True, exist_ok=True)
                self._client.download_file(key, dest_path)
                return dest_path.is_file() and dest_path.stat().st_size > 0
            except Exception as exc:
                LOG.warning("Platform OSS download_file fallback to presign GET key=%s err=%s", key, exc)
        url = self.presign_get_url(key, expires_in=max(300, int(timeout) + 60))
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest_path.with_suffix(dest_path.suffix + f".{os.getpid()}.cosdl.tmp")
        try:
            req = urllib.request.Request(url, method="GET")
            with urllib.request.urlopen(req, timeout=timeout) as resp, tmp.open("wb") as fh:
                shutil.copyfileobj(resp, fh, length=1024 * 1024)
            if not tmp.is_file() or tmp.stat().st_size <= 0:
                tmp.unlink(missing_ok=True)
                return False
            tmp.replace(dest_path)
            return True
        except Exception as exc:
            tmp.unlink(missing_ok=True)
            LOG.warning("Platform OSS download_to_file failed key=%s err=%s", key, exc)
            return False

    def put_bytes(self, skill_id: str, filename: str, data: bytes, *, content_type: str = "") -> dict[str, Any]:
        key = self.make_object_key(skill_id, filename)
        ct = content_type or mimetypes.guess_type(filename)[0] or "application/octet-stream"
        res = self.put_object(key, data, content_type=ct)
        return {
            **res,
            "filename": Path(filename).name,
            "asset_url": self.get_read_url(skill_id, filename, object_key=key),
        }

    def get_read_url(
        self,
        skill_id: str,
        filename: str,
        *,
        object_key: str | None = None,
        expires_in: int = 3600,
    ) -> str:
        key = self._qualify_key(object_key) if object_key else self.make_object_key(skill_id, filename)
        return self.presign_get_url(key, expires_in=expires_in)

    def delete_object(self, skill_id: str, filename: str, *, object_key: str | None = None) -> None:
        key = self._qualify_key(object_key) if object_key else self.make_object_key(skill_id, filename)
        try:
            self._client.delete_object(key)
        except Exception as exc:
            LOG.warning("Platform OSS delete_object skipped key=%s err=%s", key, exc)

    def issue_presigned_upload(
        self,
        *,
        skill_id: str,
        filename: str,
        content_type: str,
        size_bytes: int,
        user_id: str,
        max_duration_sec: int | None = None,
        expires_in: int = 300,
        for_native_client: bool = False,
    ) -> dict[str, Any]:
        ct = _validate_upload_content_type(content_type, filename)
        safe_ext = Path(filename or "").suffix.lower() or (".mp4" if ct.startswith("video/") else ".webp")
        locked_name = f"u-{uid()[:10]}{safe_ext}"
        key = self.make_object_key(skill_id, locked_name)
        if for_native_client or self.browser_direct_upload:
            put_url = self._client.presign_url("PUT", key, expires=int(expires_in), use_public=True)
            headers = {"Content-Type": ct}
            return {
                "storage_mode": self.storage_mode,
                "upload_transport": "cos_direct",
                "upload_method": "PUT",
                "upload_url": put_url,
                "upload_token": "",
                "headers": headers,
                "expires_in": int(expires_in),
                "object_key": key,
                "filename": locked_name,
                "read_url": self.get_read_url(skill_id, locked_name, object_key=key),
            }
        exp = int(time.time()) + max(60, min(900, int(expires_in)))
        claims = {
            "tid": secrets.token_urlsafe(16),
            "sid": _safe_segment(skill_id),
            "raw_sid": skill_id,
            "fn": Path(filename or "demo.bin").name[:80],
            "ct": ct[:80],
            "sz": int(size_bytes),
            "uid": user_id,
            "max_dur": max_duration_sec,
            "exp": exp,
        }
        token = _make_signed_server_token(self._proxy_secret, claims)
        return {
            "storage_mode": self.storage_mode,
            "upload_transport": "server_proxy_to_cos",
            "upload_method": "PUT",
            "upload_url": f"/api/admin/local-workshop/demos/direct-upload/{token}",
            "upload_token": token,
            "headers": {"Content-Type": ct},
            "expires_in": exp - int(time.time()),
            "object_key": key,
            "filename": locked_name,
        }

    def verify_upload_token(self, token: str) -> dict[str, Any]:
        return _verify_signed_server_token(self._proxy_secret, token)

    def describe(self) -> dict[str, Any]:
        return {
            "storage_mode": self.storage_mode,
            "provider": str(self._cfg.resolved_provider or "s3_compatible"),
            "source": "platform_settings_oss",
            "cos_enabled": True,
            "bucket": self.bucket,
            "region": self.region,
            "host": self.host,
            "prefix": self.prefix,
            "browser_direct_upload": self.browser_direct_upload,
            "read_mode": "cos_presigned_direct",
            "upload_mode": "cos_direct" if self.browser_direct_upload else "server_proxy_to_cos_and_agent_direct",
        }


def get_workshop_cos_client(
    data_dir: Path | None = None, *, signing_secret: str | None = None
) -> S3CompatibleOssDemoStorage | PlatformOssDemoStorageAdapter | None:
    """Return active COS/OSS client: explicit WORKSHOP_OSS_* env vars first, then SettingsPage unified OSS."""
    mode = str(os.getenv("WORKSHOP_DEMO_STORAGE") or "").strip().lower()
    if mode == "local_server":
        return None
    sec = signing_secret or str(
        os.getenv("WORKSHOP_DEMO_SIGN_SECRET")
        or (hashlib.sha256(str(Path(data_dir).resolve()).encode()).hexdigest() if data_dir else "")
    )
    cfg = _resolve_cos_env()
    if cfg:
        return S3CompatibleOssDemoStorage(signing_secret=sec, **cfg)
    if _PLATFORM_STORAGE_MANAGER is not None:
        try:
            active_oss = _PLATFORM_STORAGE_MANAGER.active_client()
            if active_oss is not None:
                return PlatformOssDemoStorageAdapter(active_oss, signing_secret=sec)
        except Exception as exc:
            LOG.warning("Fallback to platform SettingsPage OSS failed: %s", exc)
    return None


def get_agent_installer_cos_client(
    data_dir: Path | None = None,
    *,
    bucket_override: str = "",
    region_override: str = "",
    signing_secret: str | None = None,
) -> S3CompatibleOssDemoStorage | PlatformOssDemoStorageAdapter | None:
    """Return COS client dedicated to Agent installers, supporting a separate bucket from browser uploads.

    Uses standard regional COS endpoint (`https://{bucket}.cos.{region}.myqcloud.com`) for downloads so
    end-user 302 redirects never incur Global Accelerate download charges.
    """
    mode = str(os.getenv("WORKSHOP_DEMO_STORAGE") or "").strip().lower()
    if mode == "local_server":
        return None
    sec = signing_secret or str(
        os.getenv("WORKSHOP_DEMO_SIGN_SECRET")
        or (hashlib.sha256(str(Path(data_dir).resolve()).encode()).hexdigest() if data_dir else "")
    )
    cfg = _resolve_cos_env()
    target_bucket = (
        str(bucket_override or "").strip()
        or str(os.getenv("AGENT_COS_BUCKET") or os.getenv("ACQ_AGENT_COS_BUCKET") or "").strip()
    )
    target_region = (
        str(region_override or "").strip()
        or str(os.getenv("AGENT_COS_REGION") or os.getenv("ACQ_AGENT_COS_REGION") or "").strip()
    )
    if not target_bucket:
        return get_workshop_cos_client(data_dir, signing_secret=signing_secret)

    base_bucket = str((cfg or {}).get("bucket") or "").strip()
    base_region = str((cfg or {}).get("region") or "").strip()
    if cfg and target_bucket == base_bucket and (not target_region or target_region == base_region):
        return S3CompatibleOssDemoStorage(signing_secret=sec, **cfg)

    ak = str(
        os.getenv("AGENT_COS_SECRET_ID")
        or os.getenv("ACQ_AGENT_COS_SECRET_ID")
        or (cfg or {}).get("access_key")
        or ""
    ).strip()
    sk = str(
        os.getenv("AGENT_COS_SECRET_KEY")
        or os.getenv("ACQ_AGENT_COS_SECRET_KEY")
        or (cfg or {}).get("secret_key")
        or ""
    ).strip()
    if (not ak or not sk) and _PLATFORM_STORAGE_MANAGER is not None:
        try:
            active_oss = _PLATFORM_STORAGE_MANAGER.active_client()
            if active_oss is not None:
                p_cfg = active_oss.config
                ak = ak or str(getattr(p_cfg, "access_key_id", "") or "").strip()
                sk = sk or str(getattr(p_cfg, "access_key_secret", "") or "").strip()
                base_region = base_region or str(getattr(p_cfg, "resolved_region", "") or "").strip()
        except Exception as exc:
            LOG.warning("Fallback to platform SettingsPage OSS credentials failed: %s", exc)

    if not (ak and sk):
        return get_workshop_cos_client(data_dir, signing_secret=signing_secret)

    resolved_region = target_region or base_region or "ap-beijing"
    download_endpoint = str(
        os.getenv("AGENT_COS_DOWNLOAD_ENDPOINT") or os.getenv("ACQ_AGENT_COS_DOWNLOAD_ENDPOINT") or ""
    ).strip() or f"https://{target_bucket}.cos.{resolved_region}.myqcloud.com"
    namespace = resolve_workshop_cos_namespace()
    return S3CompatibleOssDemoStorage(
        signing_secret=sec,
        endpoint=download_endpoint,
        bucket=target_bucket,
        region=resolved_region,
        access_key=ak,
        secret_key=sk,
        prefix=workshop_cos_prefix("agent-installers", namespace=namespace),
        namespace=namespace,
        cdn_domain="",
        browser_direct_upload=False,
    )


def get_demo_storage(
    data_dir: Path, *, signing_secret: str | None = None
) -> LocalDiskDemoStorage | S3CompatibleOssDemoStorage | PlatformOssDemoStorageAdapter:
    """Resolve active Demo Storage backend (`local_server` by default; `oss` when env or SettingsPage OSS configured)."""
    cos_client = get_workshop_cos_client(data_dir, signing_secret=signing_secret)
    if cos_client is not None:
        return cos_client
    sec = signing_secret or str(os.getenv("WORKSHOP_DEMO_SIGN_SECRET") or hashlib.sha256(str(Path(data_dir).resolve()).encode()).hexdigest())
    return LocalDiskDemoStorage(data_dir, sec)
