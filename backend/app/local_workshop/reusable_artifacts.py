"""Unified Reusable AI/Media Artifact Persistence Layer (DB Index + Async Full COS Archive + Auto COS Fallback).

Design:
1. Structured AI text/script artifacts (`captions.json`, `storyboard.json`, `flat_plan.json`,
   `flat_blueprint.json`, `flat_canvas_scene.js`, `custom_beats.js`, `markmap_outline.md`,
   `markmap_storyboard_plan.json`, `whisper_words.json`, `meta.json`, <= 512 KB each):
   -> Persisted directly in SQLite (`records.kind = "workshop_reusable_artifacts"`) as `inline_texts`.
2. Binary reusable media artifacts (ALL sizes, including <2MB `narration.wav` / `narration.m4a` /
   `timeline-bundle.tar.gz` as well as large `presenter-source.mp4`):
   -> Indexed immediately in SQLite (`binary_files` with `sha256`, `size_bytes`, `cos_object_key`)
      and asynchronously archived to Tencent COS in a bounded background worker so the main flow
      never stalls on small uploads.
3. Read / Reuse L1 -> L2 -> L3 hierarchy:
   - L1 Thick Client local disk (`sha256` cache in `vcat_agent.py`): 0 network, 0 COS traffic.
   - L2 Server local disk hot cache (`pixel-media/<id>/`, `media_tree_transitions/<key>/`):
     * When present and >2MB: 302 redirect directly to archived COS key (0 duplicate upload).
     * When present and <=2MB: serve directly from hot cache (0 extra 302 roundtrip).
   - L3 Automatic Server Disk-Miss Recovery:
     * Missing text scripts -> restored instantaneously from SQLite `inline_texts`.
     * Missing binary files (small or large!) -> thick client with `X-Supports-Oss-Redirect: 1`
       gets direct 302 COS Presigned GET URL without touching server disk; backend callers &
       legacy clients transparently download from COS to local disk with `sha256` verification.
"""
from __future__ import annotations

import copy
import hashlib
import logging
import mimetypes
import os
from pathlib import Path
import re
import threading
from typing import Any, Iterable

from sqlalchemy.orm.attributes import flag_modified

from ..db import Record, now
from .demo_storage import get_workshop_cos_client, workshop_cos_prefix

LOG = logging.getLogger("acquisition.local_workshop.reusable_artifacts")

REUSABLE_ARTIFACT_KIND = "workshop_reusable_artifacts"
MAX_INLINE_TEXT_BYTES = 512 * 1024  # 512 KB cap per structured script/JSON file

BUNDLE_TEXT_FILENAMES: tuple[str, ...] = (
    "captions.json",
    "flat_plan.json",
    "flat_blueprint.json",
    "flat_canvas_scene.js",
    "storyboard.json",
    "custom_beats.js",
    "markmap_outline.md",
    "markmap_storyboard_plan.json",
    "whisper_words.json",
)

BUNDLE_BINARY_FILENAMES: tuple[str, ...] = (
    "narration.wav",
    "narration.m4a",
    "narration.mp3",
    "timeline-bundle.tar.gz",
    "pixel-bundle.tar.gz",
    "mix.m4a",
    "presenter-source.mp4",
)

TRANSITION_TEXT_FILENAMES: tuple[str, ...] = ("meta.json",)
TRANSITION_BINARY_FILENAMES: tuple[str, ...] = ("presenter-source.mp4",)

CLASSIC_PRESENTER_TEXT_FILENAMES: tuple[str, ...] = ("captions.json",)
CLASSIC_PRESENTER_BINARY_FILENAMES: tuple[str, ...] = (
    "presenter-source.mp4",
    "narration.wav",
    "narration.m4a",
    "narration.mp3",
)

_COS_ARCHIVE_SEMAPHORE = threading.Semaphore(4)
_COS_KEY_LOCK_GUARD = threading.Lock()
_COS_KEY_LOCKS: dict[str, threading.Lock] = {}


def _safe_scope_segment(raw: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", str(raw or "").strip()).strip("_.")
    return (cleaned or "unknown")[:96]


def reusable_record_id(scope_kind: str, scope_id: str) -> str:
    return f"ura:{_safe_scope_segment(scope_kind)}:{_safe_scope_segment(scope_id)}"


def _get_cos_key_lock(cos_key: str) -> threading.Lock:
    with _COS_KEY_LOCK_GUARD:
        lk = _COS_KEY_LOCKS.get(cos_key)
        if lk is None:
            if len(_COS_KEY_LOCKS) >= 1024:
                oldest = next(iter(_COS_KEY_LOCKS))
                _COS_KEY_LOCKS.pop(oldest, None)
            lk = threading.Lock()
            _COS_KEY_LOCKS[cos_key] = lk
        return lk


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _build_cos_object_key(scope_kind: str, scope_id: str, filename: str, sha256_hex: str) -> str:
    prefix = workshop_cos_prefix("reusable-artifacts")
    sk = _safe_scope_segment(scope_kind)
    sid = _safe_scope_segment(scope_id)
    fn = Path(filename).name
    return f"{prefix}/{sk}/{sid}/{sha256_hex[:16]}_{fn}"


def get_reusable_scope_record(db, scope_kind: str, scope_id: str) -> dict[str, Any] | None:
    if db is None or not scope_id:
        return None
    rec = db.get(Record, reusable_record_id(scope_kind, scope_id))
    if not rec or rec.kind != REUSABLE_ARTIFACT_KIND:
        return None
    return copy.deepcopy(rec.payload or {})


def has_reusable_binary(
    db,
    *,
    scope_kind: str,
    scope_id: str,
    filename: str,
    local_path: Path | None = None,
) -> bool:
    if local_path is not None and local_path.is_file() and local_path.stat().st_size > 0:
        return True
    payload = get_reusable_scope_record(db, scope_kind, scope_id)
    if not payload:
        return False
    bmeta = (payload.get("binary_files") or {}).get(Path(filename).name)
    if not isinstance(bmeta, dict):
        return False
    return bool(bmeta.get("cos_object_key") and bmeta.get("cos_status") == "uploaded")


def record_reusable_scope(
    app,
    db,
    *,
    scope_kind: str,
    scope_id: str,
    work_dir: Path,
    text_filenames: Iterable[str] = (),
    binary_filenames: Iterable[str] = (),
    draft_id: str = "",
    engine: str = "",
    stage_fingerprints: dict[str, Any] | None = None,
    async_cos: bool = True,
) -> dict[str, Any]:
    """Snapshot structured AI text files into SQLite and register binary files for async COS archiving."""
    rec_id = reusable_record_id(scope_kind, scope_id)
    existing_row = db.get(Record, rec_id)
    payload: dict[str, Any] = (
        copy.deepcopy(existing_row.payload or {})
        if (existing_row and existing_row.kind == REUSABLE_ARTIFACT_KIND)
        else {
            "scope_kind": scope_kind,
            "scope_id": scope_id,
            "draft_id": draft_id,
            "engine": engine,
            "stage_fingerprints": {},
            "inline_texts": {},
            "binary_files": {},
        }
    )
    if draft_id:
        payload["draft_id"] = draft_id
    if engine:
        payload["engine"] = engine
    if isinstance(stage_fingerprints, dict) and stage_fingerprints:
        merged_fp = dict(payload.get("stage_fingerprints") or {})
        merged_fp.update(stage_fingerprints)
        payload["stage_fingerprints"] = merged_fp

    inline_texts = dict(payload.get("inline_texts") or {})
    for raw_fn in text_filenames:
        fn = Path(raw_fn).name
        fp = work_dir / fn
        if not fp.is_file():
            continue
        try:
            st = fp.stat()
            if 0 < st.st_size <= MAX_INLINE_TEXT_BYTES:
                inline_texts[fn] = fp.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
    payload["inline_texts"] = inline_texts

    cos_enabled = get_workshop_cos_client(app.state.data_dir) is not None
    binary_files = dict(payload.get("binary_files") or {})
    pending_uploads: list[tuple[str, Path, str, int, str]] = []

    for raw_fn in binary_filenames:
        fn = Path(raw_fn).name
        fp = work_dir / fn
        if not fp.is_file():
            continue
        try:
            size_bytes = fp.stat().st_size
        except OSError:
            continue
        if size_bytes <= 0:
            continue
        sha = _sha256_file(fp)
        cos_key = _build_cos_object_key(scope_kind, scope_id, fn, sha)
        ctype = mimetypes.guess_type(fn)[0] or "application/octet-stream"
        prev = binary_files.get(fn) if isinstance(binary_files.get(fn), dict) else {}
        already_uploaded = (
            prev.get("sha256") == sha
            and prev.get("cos_object_key") == cos_key
            and prev.get("cos_status") == "uploaded"
        )
        if already_uploaded:
            binary_files[fn] = {
                **prev,
                "size_bytes": size_bytes,
                "content_type": ctype,
            }
            continue
        binary_files[fn] = {
            "filename": fn,
            "sha256": sha,
            "size_bytes": size_bytes,
            "content_type": ctype,
            "cos_object_key": cos_key,
            "cos_status": "pending" if cos_enabled else "disabled",
            "cos_synced_at": "",
            "cos_error": "",
        }
        if cos_enabled:
            pending_uploads.append((fn, fp, cos_key, size_bytes, ctype))

    payload["binary_files"] = binary_files
    ts = now()
    payload["updated_at"] = ts

    if existing_row and existing_row.kind == REUSABLE_ARTIFACT_KIND:
        existing_row.payload = payload
        flag_modified(existing_row, "payload")
        existing_row.updated_at = ts
    else:
        db.add(
            Record(
                id=rec_id,
                kind=REUSABLE_ARTIFACT_KIND,
                payload=payload,
                created_at=ts,
                updated_at=ts,
            )
        )
    db.flush()

    if pending_uploads and cos_enabled:
        if async_cos:
            _enqueue_cos_archive(app, scope_kind=scope_kind, scope_id=scope_id, items=pending_uploads)
        else:
            _run_cos_archive_items(app, scope_kind=scope_kind, scope_id=scope_id, items=pending_uploads, db=db)

    return payload


def _run_cos_archive_items(
    app,
    *,
    scope_kind: str,
    scope_id: str,
    items: list[tuple[str, Path, str, int, str]],
    db=None,
) -> dict[str, str]:
    """Upload pending reusable binary files to COS and update their DB index status."""
    import time as _time

    cos = get_workshop_cos_client(app.state.data_dir)
    if cos is None:
        return {}
    rec_id = reusable_record_id(scope_kind, scope_id)
    results: dict[str, str] = {}

    def _apply_status_on_session(sess, fn_name: str, expected_key: str, st: str, err: str) -> bool:
        row = sess.get(Record, rec_id)
        if not row or row.kind != REUSABLE_ARTIFACT_KIND:
            return False
        cur = copy.deepcopy(row.payload or {})
        bmap = dict(cur.get("binary_files") or {})
        entry = dict(bmap.get(fn_name) or {})
        if entry.get("cos_object_key") == expected_key:
            entry["cos_status"] = st
            entry["cos_synced_at"] = now() if st == "uploaded" else ""
            entry["cos_error"] = err
            bmap[fn_name] = entry
            cur["binary_files"] = bmap
            cur["updated_at"] = now()
            row.payload = cur
            flag_modified(row, "payload")
            row.updated_at = cur["updated_at"]
        return True

    for fn, fp, cos_key, size_bytes, ctype in items:
        if not fp.is_file():
            continue
        lk = _get_cos_key_lock(cos_key)
        status = "failed"
        err_msg = ""
        try:
            with lk:
                meta = cos.head_object(cos_key) if hasattr(cos, "head_object") else None
                exists_same = bool(
                    isinstance(meta, dict)
                    and meta.get("exists")
                    and int(meta.get("size_bytes") or 0) == size_bytes
                )
                if not exists_same:
                    if hasattr(cos, "put_file"):
                        cos.put_file(cos_key, fp, content_type=ctype)
                    else:
                        cos.put_object(cos_key, fp.read_bytes(), content_type=ctype)
                status = "uploaded"
        except Exception as exc:
            err_msg = str(exc)[:240]
            LOG.warning(
                "异步归档可重用产物到 COS 失败 (scope=%s:%s file=%s key=%s): %s",
                scope_kind,
                scope_id,
                fn,
                cos_key,
                exc,
            )
        results[fn] = status
        try:
            if db is not None:
                _apply_status_on_session(db, fn, cos_key, status, err_msg)
                db.flush()
            else:
                for attempt in range(4):
                    with app.state.Session() as bg_db:
                        found = _apply_status_on_session(bg_db, fn, cos_key, status, err_msg)
                        if found:
                            bg_db.commit()
                            break
                    if attempt < 3:
                        _time.sleep(0.05)
        except Exception:
            LOG.warning("回写可重用产物 COS 状态失败: rec_id=%s file=%s", rec_id, fn, exc_info=True)

    return results


def _enqueue_cos_archive(
    app,
    *,
    scope_kind: str,
    scope_id: str,
    items: list[tuple[str, Path, str, int, str]],
) -> threading.Thread:
    def _worker() -> None:
        with _COS_ARCHIVE_SEMAPHORE:
            _run_cos_archive_items(app, scope_kind=scope_kind, scope_id=scope_id, items=items)

    th = threading.Thread(
        target=_worker,
        daemon=True,
        name=f"ura-cos-{_safe_scope_segment(scope_id)[:12]}",
    )
    tracked = getattr(app.state, "_reusable_cos_threads", None)
    if not isinstance(tracked, list):
        tracked = []
        app.state._reusable_cos_threads = tracked
    tracked[:] = [t for t in tracked if t.is_alive()]
    tracked.append(th)
    th.start()
    return th


def _download_cos_object_to_path(
    cos: Any,
    cos_key: str,
    dest_path: Path,
    *,
    expected_sha256: str = "",
) -> bool:
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_path.with_suffix(dest_path.suffix + f".{os.getpid()}.ura.tmp")
    try:
        ok = False
        if hasattr(cos, "download_to_file"):
            ok = bool(cos.download_to_file(cos_key, tmp_path))
        elif hasattr(cos, "get_object_bytes"):
            raw = cos.get_object_bytes(cos_key)
            if raw:
                tmp_path.write_bytes(raw)
                ok = True
        if not ok or not tmp_path.is_file() or tmp_path.stat().st_size <= 0:
            tmp_path.unlink(missing_ok=True)
            return False
        if expected_sha256 and _sha256_file(tmp_path).lower() != expected_sha256.lower():
            LOG.warning("COS 回源校验 sha256 不一致: key=%s expected=%s", cos_key, expected_sha256)
            tmp_path.unlink(missing_ok=True)
            return False
        tmp_path.replace(dest_path)
        return True
    except Exception as exc:
        tmp_path.unlink(missing_ok=True)
        LOG.warning("COS 回源下载可重用产物失败: key=%s err=%s", cos_key, exc)
        return False


def restore_scope_files_from_store(
    app,
    db,
    *,
    scope_kind: str,
    scope_id: str,
    work_dir: Path,
    filenames: Iterable[str] | None = None,
) -> dict[str, str]:
    """Restore missing reusable files into `work_dir`: texts from SQLite DB, binaries from COS."""
    payload = get_reusable_scope_record(db, scope_kind, scope_id)
    if not payload:
        return {}
    inline_texts: dict[str, Any] = payload.get("inline_texts") or {}
    binary_files: dict[str, Any] = payload.get("binary_files") or {}

    if filenames is None:
        target_names = list(dict.fromkeys([*inline_texts.keys(), *binary_files.keys()]))
    else:
        target_names = [Path(fn).name for fn in filenames]

    cos = None
    cos_checked = False
    outcome: dict[str, str] = {}

    for fn in target_names:
        dst = work_dir / fn
        if dst.is_file() and dst.stat().st_size > 0:
            outcome[fn] = "local"
            continue
        if fn in inline_texts and isinstance(inline_texts[fn], str):
            work_dir.mkdir(parents=True, exist_ok=True)
            tmp_txt = dst.with_suffix(dst.suffix + f".{os.getpid()}.txt.tmp")
            tmp_txt.write_text(inline_texts[fn], encoding="utf-8")
            tmp_txt.replace(dst)
            outcome[fn] = "db"
            continue
        bmeta = binary_files.get(fn)
        if isinstance(bmeta, dict) and bmeta.get("cos_object_key") and bmeta.get("cos_status") == "uploaded":
            if not cos_checked:
                cos = get_workshop_cos_client(app.state.data_dir)
                cos_checked = True
            if cos is not None:
                lk = _get_cos_key_lock(str(bmeta["cos_object_key"]))
                with lk:
                    if dst.is_file() and dst.stat().st_size > 0:
                        outcome[fn] = "local"
                        continue
                    ok = _download_cos_object_to_path(
                        cos,
                        str(bmeta["cos_object_key"]),
                        dst,
                        expected_sha256=str(bmeta.get("sha256") or ""),
                    )
                    if ok:
                        outcome[fn] = "cos"
                        continue
        outcome[fn] = "missing"
    return outcome


def resolve_indexed_cos_download(
    app,
    db,
    *,
    scope_kinds: Iterable[str],
    scope_id: str,
    filename: str,
    ref_sha256: str = "",
) -> dict[str, str] | None:
    """Lookup an already-uploaded COS object for `(scope_kind, scope_id, filename)` to issue instant 302 redirect."""
    cos = get_workshop_cos_client(app.state.data_dir)
    if cos is None:
        return None
    clean_fn = Path(filename).name
    clean_ref_sha = str(ref_sha256 or "").strip().lower()
    for sk in scope_kinds:
        payload = get_reusable_scope_record(db, sk, scope_id)
        if not payload:
            continue
        bmeta = (payload.get("binary_files") or {}).get(clean_fn)
        if not isinstance(bmeta, dict):
            continue
        cos_key = str(bmeta.get("cos_object_key") or "").strip()
        if not cos_key or bmeta.get("cos_status") != "uploaded":
            continue
        rec_sha = str(bmeta.get("sha256") or "").strip().lower()
        if clean_ref_sha and rec_sha and clean_ref_sha != rec_sha:
            continue
        try:
            url = cos.presign_get_url(cos_key, expires_in=1800, attachment_filename=clean_fn)
        except Exception as exc:
            LOG.warning("生成已归档可重用产物 COS 签名链接失败: key=%s err=%s", cos_key, exc)
            continue
        return {
            "url": url,
            "cos_object_key": cos_key,
            "sha256": rec_sha or clean_ref_sha,
            "scope_kind": sk,
        }
    return None
