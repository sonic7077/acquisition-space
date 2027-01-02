"""Cross-task content-addressed stage artifact cache for Local Workshop & Unified Media Studio.

Provides durable caching of expensive cloud-side AI / TTS / bundling stages keyed by
canonical input fingerprints so failed runs or repeated runs with identical inputs skip
already-succeeded AI steps without double-billing.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
from pathlib import Path
import re
import secrets
import shutil
import tarfile
import time
from typing import Any
import wave

LOG = logging.getLogger("acquisition.local_workshop.stage_cache")

VALID_STAGE_TYPES = frozenset({
    "semantic_refine",
    "tts_narration",
    "ai_storyboard",
    "vlm_style_parse",
    "kb_enrich",
    "timeline_bundle",
})

DEFAULT_STAGE_CACHE_TTL_DAYS = 7.0
DIRTY_CACHE_FAILURE_THRESHOLD = 2

_SAFE_KEY_RE = re.compile(r"^[a-z0-9_-]{8,64}$")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_iso(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def stage_cache_root(data_dir: Path) -> Path:
    root = Path(data_dir).resolve() / "workshop-stage-cache"
    root.mkdir(parents=True, exist_ok=True)
    return root


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        while True:
            chunk = fh.read(256 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def compute_stage_fingerprint(stage_type: str, inputs: dict[str, Any]) -> str:
    """Compute a stable SHA-256 hex digest (first 32 chars) for a stage's canonical inputs."""
    st = str(stage_type or "").strip().lower()
    if st not in VALID_STAGE_TYPES:
        raise ValueError(f"不支持的阶段缓存类型: {stage_type}")
    canonical = json.dumps(
        {"stage_type": st, "inputs": inputs},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]


def validate_stage_artifact(
    stage_type: str,
    *,
    json_payload: Any = None,
    files: dict[str, Path] | None = None,
) -> tuple[bool, str]:
    """Integrity gate before persisting or serving a cached stage artifact."""
    st = str(stage_type or "").strip().lower()
    fmap = files or {}

    if st == "semantic_refine":
        if not isinstance(json_payload, dict):
            return False, "semantic_refine 产物必须为字典"
        manifest = json_payload.get("content_manifest")
        if not isinstance(manifest, dict) or not (manifest.get("title") or manifest.get("source_text")):
            return False, "semantic_refine 缺少有效 content_manifest"
        return True, "ok"

    if st == "tts_narration":
        wav_p = fmap.get("narration.wav")
        cap_p = fmap.get("captions.json")
        if not wav_p or not wav_p.is_file() or wav_p.stat().st_size <= 512:
            return False, "narration.wav 缺失或过小"
        if not cap_p or not cap_p.is_file() or cap_p.stat().st_size <= 2:
            return False, "captions.json 缺失或为空"
        try:
            with wave.open(str(wav_p), "rb") as wf:
                rate = wf.getframerate()
                frames = wf.getnframes()
                if not rate or (frames / float(rate)) < 0.2:
                    return False, "narration.wav 时长短于 0.2 秒"
            caps = json.loads(cap_p.read_text(encoding="utf-8"))
            if not isinstance(caps, list) or len(caps) == 0:
                return False, "captions.json 列表为空"
        except Exception as exc:
            return False, f"配音/字幕校验失败: {exc}"
        return True, "ok"

    if st == "ai_storyboard":
        if not fmap and json_payload is None:
            return False, "ai_storyboard 产物为空"
        for name, fp in fmap.items():
            if not fp.is_file() or fp.stat().st_size <= 2:
                return False, f"分镜产物 {name} 缺失或为空"
            if fp.suffix.lower() == ".json":
                try:
                    parsed = json.loads(fp.read_text(encoding="utf-8"))
                    if not isinstance(parsed, dict) or not parsed:
                        return False, f"分镜 JSON {name} 无效"
                except Exception as exc:
                    return False, f"分镜 JSON {name} 解析失败: {exc}"
            elif fp.suffix.lower() == ".md":
                if len(fp.read_text(encoding="utf-8", errors="ignore").strip()) < 4:
                    return False, f"大纲 {name} 内容过短"
        return True, "ok"

    if st == "vlm_style_parse":
        if not isinstance(json_payload, dict) or not json_payload:
            return False, "vlm_style_parse 产物为空"
        return True, "ok"

    if st == "kb_enrich":
        if not isinstance(json_payload, dict):
            return False, "kb_enrich 产物必须为字典"
        text = str(json_payload.get("enriched_text") or json_payload.get("text") or "").strip()
        if not text:
            return False, "kb_enrich 文本为空"
        return True, "ok"

    if st == "timeline_bundle":
        arch_p = fmap.get("bundle_archive")
        aud_p = fmap.get("audio_file")
        if not arch_p or not arch_p.is_file() or arch_p.stat().st_size <= 64:
            return False, "timeline bundle 压缩包缺失或损坏"
        if not aud_p or not aud_p.is_file() or aud_p.stat().st_size <= 64:
            return False, "timeline audio 文件缺失或损坏"
        try:
            with tarfile.open(arch_p, "r:gz") as tf:
                if not tf.getnames():
                    return False, "timeline bundle 压缩包为空"
        except Exception as exc:
            return False, f"timeline bundle 解包校验失败: {exc}"
        return True, "ok"

    return False, f"未知阶段类型: {stage_type}"


def _entry_dir(data_dir: Path, stage_type: str, fingerprint: str) -> Path:
    st = str(stage_type or "").strip().lower()
    fp = str(fingerprint or "").strip().lower()
    if st not in VALID_STAGE_TYPES or not _SAFE_KEY_RE.match(fp):
        raise ValueError(f"非法的阶段缓存键: {stage_type}/{fingerprint}")
    return stage_cache_root(data_dir) / st / fp


def save_cached_stage(
    data_dir: Path,
    stage_type: str,
    fingerprint: str,
    *,
    json_payload: Any = None,
    files: dict[str, Path] | None = None,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate and atomically persist a reusable stage artifact under `workshop-stage-cache`."""
    ok, reason = validate_stage_artifact(stage_type, json_payload=json_payload, files=files)
    if not ok:
        raise ValueError(f"阶段产物未通过完整性门禁 ({stage_type}): {reason}")

    dest_dir = _entry_dir(data_dir, stage_type, fingerprint)
    dest_dir.parent.mkdir(parents=True, exist_ok=True)
    tmp_dir = dest_dir.parent / f".tmp-{fingerprint[:12]}-{secrets.token_hex(4)}"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    try:
        saved_files: dict[str, dict[str, Any]] = {}
        files_sub = tmp_dir / "files"
        if files:
            files_sub.mkdir(parents=True, exist_ok=True)
            for key, src_path in files.items():
                safe_name = Path(str(src_path.name or key)).name
                dst_f = files_sub / safe_name
                shutil.copy2(src_path, dst_f)
                saved_files[key] = {
                    "filename": safe_name,
                    "rel_path": f"files/{safe_name}",
                    "size_bytes": dst_f.stat().st_size,
                    "sha256": file_sha256(dst_f),
                }
        if json_payload is not None:
            (tmp_dir / "payload.json").write_text(
                json.dumps(json_payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        ts = _now_iso()
        entry_meta = {
            "stage_type": stage_type,
            "fingerprint": fingerprint,
            "created_at": ts,
            "last_hit_at": ts,
            "hit_count": 0,
            "consecutive_render_failures": 0,
            "files": saved_files,
            "has_json_payload": json_payload is not None,
            "extra": dict(meta or {}),
        }
        (tmp_dir / "meta.json").write_text(
            json.dumps(entry_meta, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        if dest_dir.exists():
            shutil.rmtree(dest_dir, ignore_errors=True)
        tmp_dir.replace(dest_dir)
        return entry_meta
    except Exception:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise


def get_cached_stage(
    data_dir: Path,
    stage_type: str,
    fingerprint: str,
    *,
    ignore_cache: bool = False,
    ttl_days: float = DEFAULT_STAGE_CACHE_TTL_DAYS,
) -> dict[str, Any] | None:
    """Lookup, validate, and touch a cached stage artifact. Returns None on miss/expired/corrupt."""
    if ignore_cache:
        return None
    try:
        dest_dir = _entry_dir(data_dir, stage_type, fingerprint)
    except ValueError:
        return None
    meta_path = dest_dir / "meta.json"
    if not meta_path.is_file():
        return None
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if not isinstance(meta, dict):
            return None
    except Exception:
        return None

    created_dt = _parse_iso(meta.get("created_at"))
    if created_dt is not None and ttl_days > 0:
        if datetime.now(timezone.utc) - created_dt > timedelta(days=float(ttl_days)):
            shutil.rmtree(dest_dir, ignore_errors=True)
            return None

    resolved_files: dict[str, Path] = {}
    for key, finfo in (meta.get("files") or {}).items():
        if not isinstance(finfo, dict):
            return None
        fp = (dest_dir / str(finfo.get("rel_path") or "")).resolve()
        if not fp.is_file() or not str(fp).startswith(str(dest_dir.resolve())):
            return None
        resolved_files[key] = fp

    json_payload: Any = None
    if meta.get("has_json_payload"):
        pfile = dest_dir / "payload.json"
        if not pfile.is_file():
            return None
        try:
            json_payload = json.loads(pfile.read_text(encoding="utf-8"))
        except Exception:
            return None

    ok, _reason = validate_stage_artifact(stage_type, json_payload=json_payload, files=resolved_files)
    if not ok:
        return None

    # Update hit stats best-effort
    try:
        meta["hit_count"] = int(meta.get("hit_count") or 0) + 1
        meta["last_hit_at"] = _now_iso()
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass

    failures = int(meta.get("consecutive_render_failures") or 0)
    return {
        "stage_type": stage_type,
        "fingerprint": fingerprint,
        "dir": dest_dir,
        "files": resolved_files,
        "json_payload": json_payload,
        "meta": meta.get("extra") or {},
        "hit_count": int(meta.get("hit_count") or 1),
        "consecutive_render_failures": failures,
        "dirty_warning": failures >= DIRTY_CACHE_FAILURE_THRESHOLD,
    }


def record_stage_render_outcome(
    data_dir: Path,
    stage_fingerprints: dict[str, str],
    *,
    succeeded: bool,
) -> dict[str, int]:
    """Increment consecutive render failures on failure (reset to 0 on success) for dirty-cache protection."""
    counts: dict[str, int] = {}
    for stage_type, fp in (stage_fingerprints or {}).items():
        if not stage_type or not fp:
            continue
        try:
            meta_path = _entry_dir(data_dir, stage_type, fp) / "meta.json"
        except ValueError:
            continue
        if not meta_path.is_file():
            continue
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if not isinstance(meta, dict):
                continue
            new_cnt = 0 if succeeded else (int(meta.get("consecutive_render_failures") or 0) + 1)
            meta["consecutive_render_failures"] = new_cnt
            meta["last_outcome_at"] = _now_iso()
            meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            counts[stage_type] = new_cnt
        except Exception:
            continue
    return counts


def prune_expired_stage_cache(data_dir: Path, *, max_age_days: float = DEFAULT_STAGE_CACHE_TTL_DAYS) -> int:
    """Remove expired stage cache entries to bound disk usage."""
    root = stage_cache_root(data_dir)
    cutoff = time.time() - max(0.1, float(max_age_days)) * 86400.0
    removed = 0
    for st_dir in root.iterdir():
        if not st_dir.is_dir():
            continue
        for entry in st_dir.iterdir():
            if not entry.is_dir():
                continue
            meta_path = entry / "meta.json"
            try:
                mtime = meta_path.stat().st_mtime if meta_path.is_file() else entry.stat().st_mtime
                if mtime < cutoff:
                    shutil.rmtree(entry, ignore_errors=True)
                    removed += 1
            except OSError:
                continue
    return removed
