"""Digital Human & Talking-Head thick-client post-production pipeline (B1).

Covers:
1. Chanjing full digital-human videos (`scheme="framevideo"`) Stage 2 post-production.
2. Explainer + Digital-Human transition splice (`generate_transition`).
3. Local uploaded talking-head video polish (`framevideo_polish`).
4. Future `lanshu-presenter` Route 2 & any external presenter footage source.

Supports dual packaging modes (`classic` vs `enhanced`) and zero-Chanjing-bean A/B comparison
by reusing the already-generated raw footage (`presenter-source.mp4`).
"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import shutil
import time
from typing import Any
import wave

from .packs import load_pack_catalog
from .signed_plugins.web_engine_rules import extract_keypoint_callouts


def _load_captions_from_work_dir(work_dir: Path) -> list[dict[str, Any]]:
    """Load real TTS sentence-level timestamps from `work_dir/captions.json` if present."""
    cap_path = work_dir / "captions.json"
    if not cap_path.is_file():
        return []
    try:
        rows = json.loads(cap_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(rows, list):
        return []
    out: list[dict[str, Any]] = []
    for row in rows:
        start_val: Any = None
        end_val: Any = None
        text_val: Any = ""
        if isinstance(row, (list, tuple)) and len(row) >= 3:
            start_val, end_val, text_val = row[0], row[1], row[2]
        elif isinstance(row, dict):
            start_val = row.get("start_sec") if row.get("start_sec") is not None else row.get("start")
            end_val = row.get("end_sec") if row.get("end_sec") is not None else row.get("end")
            text_val = row.get("text") or ""
        try:
            s = float(start_val)
            e = float(end_val)
        except (TypeError, ValueError):
            continue
        txt = str(text_val or "").strip()
        if not txt or not math.isfinite(s) or not math.isfinite(e) or e <= s:
            continue
        out.append({"start_sec": round(max(0.0, s), 2), "end_sec": round(e, 2), "text": txt})
    out.sort(key=lambda item: (item["start_sec"], item["end_sec"]))
    return out


def _probe_wav_duration_sec(wav_path: Path | None) -> float | None:
    if wav_path is None or not wav_path.is_file() or wav_path.suffix.lower() != ".wav":
        return None
    try:
        with wave.open(str(wav_path), "rb") as wf:
            rate = wf.getframerate()
            frames = wf.getnframes()
            if rate > 0 and frames > 0:
                dur = frames / float(rate)
                if math.isfinite(dur) and dur > 0.5:
                    return dur
    except (OSError, wave.Error, EOFError):
        return None
    return None


def _resolve_real_duration_sec(
    *,
    explicit_duration_sec: float | None,
    work_dir: Path | None,
    narration_file: Path | None = None,
    captions: list[dict[str, Any]] | None = None,
    body: str = "",
) -> float:
    if explicit_duration_sec is not None:
        try:
            val = float(explicit_duration_sec)
            if math.isfinite(val) and val > 0.5:
                return val
        except (TypeError, ValueError):
            pass
    wav_dur = _probe_wav_duration_sec(narration_file)
    if wav_dur is None and work_dir is not None:
        wav_dur = _probe_wav_duration_sec(work_dir / "narration.wav")
    if wav_dur is not None:
        return wav_dur
    if isinstance(captions, list) and captions:
        ends: list[float] = []
        for item in captions:
            if isinstance(item, dict):
                raw_e = item.get("end_sec") if item.get("end_sec") is not None else item.get("end")
                try:
                    ev = float(raw_e)
                    if math.isfinite(ev) and ev > 0.5:
                        ends.append(ev)
                except (TypeError, ValueError):
                    pass
        if ends:
            return max(ends)
    return max(6.0, min(180.0, len(str(body or "")) / 4.2))


def _sha256_file_if_exists(path: Path) -> tuple[str, int]:
    if not path.is_file():
        return "", 0
    h = hashlib.sha256()
    size = 0
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
            size += len(chunk)
    return h.hexdigest(), size


def _build_timeline_media_ref(work_dir: Path, pm_id: str, filename: str) -> tuple[str, dict[str, Any]]:
    asset_id = f"timeline_bundle__{pm_id}__{filename}"
    token = f"$ASSET:{asset_id}"
    sha256, size_bytes = _sha256_file_if_exists(work_dir / filename)
    ref: dict[str, Any] = {
        "token": token,
        "asset_id": asset_id,
        "filename": filename,
        "sha256": sha256,
        "size_bytes": size_bytes,
        "bytes": size_bytes,
        "download_path": f"/internal/agents/assets/{asset_id}",
    }
    return token, ref


def normalize_packaging_mode(raw: str | None, *, default: str = "enhanced") -> str:
    val = str(raw or default).strip().lower()
    return val if val in ("classic", "enhanced") else default


def normalize_enhance_options(
    packaging_mode: str,
    *,
    keypoint_callouts: bool | None = None,
    loudnorm_lufs16: bool | None = None,
    contact_sheet_9: bool | None = None,
) -> dict[str, bool]:
    is_enh = normalize_packaging_mode(packaging_mode) == "enhanced"
    return {
        "keypoint_callouts": bool(is_enh if keypoint_callouts is None else (is_enh and keypoint_callouts)),
        "loudnorm_lufs16": bool(is_enh if loudnorm_lufs16 is None else (is_enh and loudnorm_lufs16)),
        "contact_sheet_9": bool(is_enh if contact_sheet_9 is None else (is_enh and contact_sheet_9)),
    }


def build_presenter_dispatch_payload(
    *,
    data_dir: Path,
    job_id: str,
    pm_id: str,
    work_dir: Path,
    title: str,
    body: str,
    aspect_ratio: str = "9:16",
    accent_color: str = "#226448",
    packaging_mode: str = "enhanced",
    enhance_options: dict[str, bool] | None = None,
    duration_sec: float | None = None,
    explicit_callouts: list[dict[str, Any]] | None = None,
    captions: list[dict[str, Any]] | None = None,
    has_explainer_transition: bool = False,
    platform_key: str = "macos_arm64",
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Compile a thick-client Execution Plan + media_refs for `media.presenter_package`."""
    mode = normalize_packaging_mode(packaging_mode)
    opts = enhance_options if isinstance(enhance_options, dict) else normalize_enhance_options(mode)
    effective_captions = (
        captions if (isinstance(captions, list) and captions) else _load_captions_from_work_dir(work_dir)
    )
    dur_est = _resolve_real_duration_sec(
        explicit_duration_sec=duration_sec,
        work_dir=work_dir,
        captions=effective_captions,
        body=body,
    )
    callouts = extract_keypoint_callouts(body, dur_est, explicit_callouts=explicit_callouts) if opts.get("keypoint_callouts") else []

    presenter_token, presenter_ref = _build_timeline_media_ref(work_dir, pm_id, "presenter-source.mp4")
    media_refs: list[dict[str, Any]] = [presenter_ref]
    step_params: dict[str, Any] = {
        "input_file": presenter_token,
        "packaging_mode": mode,
        "enhance_options": opts,
        "title": str(title or "").strip()[:42],
        "body": str(body or "").strip(),
        "aspect_ratio": "16:9" if str(aspect_ratio) == "16:9" else "9:16",
        "accent_color": str(accent_color or "#226448").strip() or "#226448",
        "duration_sec": round(dur_est, 2),
        "callouts": callouts,
    }
    if effective_captions:
        step_params["captions"] = effective_captions

    # Attach separate narration audio if present
    for audio_name in ("narration.mp3", "narration.m4a", "narration.wav"):
        if (work_dir / audio_name).is_file():
            narr_token, narr_ref = _build_timeline_media_ref(work_dir, pm_id, audio_name)
            media_refs.append(narr_ref)
            step_params["narration_file"] = narr_token
            break

    if has_explainer_transition and (work_dir / "explainer-source.mp4").is_file():
        expl_token, expl_ref = _build_timeline_media_ref(work_dir, pm_id, "explainer-source.mp4")
        media_refs.append(expl_ref)
        step_params["explainer_file"] = expl_token

    catalog = load_pack_catalog(data_dir)
    ensure_packs: list[dict[str, Any]] = []
    for pid, required in (("pack-media-core", True), ("pack-fonts-cjk", True)):
        pinfo = (catalog.get("packs") or {}).get(pid) or {}
        arts = pinfo.get("artifacts") or {}
        art = arts.get(platform_key) or arts.get("noarch")
        if isinstance(art, dict) and art.get("sha256"):
            ensure_packs.append(
                {
                    "pack_id": pid,
                    "version": str(art.get("version") or pinfo.get("latest_version") or "1.0.0"),
                    "platform_key": str(art.get("platform") or platform_key or "noarch"),
                    "sha256": str(art["sha256"]),
                    "size_bytes": int(art.get("size_bytes") or 0),
                    "download_path": str(art.get("download_path") or f"/internal/agents/plugin-packs/{pid}/{pinfo.get('latest_version', '1.0.0')}/{art.get('platform', 'noarch')}"),
                    "required": required,
                }
            )

    plan = {
        "job_id": job_id,
        "skill_id": "workshop-presenter-package",
        "render_tier": "final",
        "packaging_mode": mode,
        "ensure_packs": ensure_packs,
        "steps": [
            {
                "step_id": "presenter_pkg",
                "op": "media.presenter_package",
                "params": step_params,
            }
        ],
    }
    return plan, media_refs


def run_local_presenter_package(
    *,
    state_dir: Path,
    job_id: str,
    input_file: Path,
    output_dir: Path,
    title: str,
    body: str,
    packaging_mode: str = "enhanced",
    enhance_options: dict[str, bool] | None = None,
    aspect_ratio: str = "9:16",
    accent_color: str = "#226448",
    narration_file: Path | None = None,
    explainer_file: Path | None = None,
    duration_sec: float | None = None,
    explicit_callouts: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Execute the exact thick-client `media.presenter_package` op locally and copy outputs to `output_dir`."""
    import sys

    repo_root = Path(__file__).resolve().parents[3]
    exec_dir = repo_root / "executor"
    if str(exec_dir) not in sys.path:
        sys.path.insert(0, str(exec_dir))
    import skill_runtime as sr

    mode = normalize_packaging_mode(packaging_mode)
    opts = enhance_options if isinstance(enhance_options, dict) else normalize_enhance_options(mode)
    src_work_dir = narration_file.parent if (narration_file is not None and narration_file.is_file()) else input_file.parent
    effective_captions = _load_captions_from_work_dir(src_work_dir)
    dur_est = _resolve_real_duration_sec(
        explicit_duration_sec=duration_sec,
        work_dir=src_work_dir,
        narration_file=narration_file,
        captions=effective_captions,
        body=body,
    )
    callouts = extract_keypoint_callouts(body, dur_est, explicit_callouts=explicit_callouts) if opts.get("keypoint_callouts") else []

    pm = sr.PluginManager(state_dir)
    assets = sr.LocalAssetRegistry(state_dir)
    runner = sr.SkillRunner(state_dir, pm, assets)

    step_params: dict[str, Any] = {
        "input_file": str(input_file),
        "packaging_mode": mode,
        "enhance_options": opts,
        "title": str(title or "").strip()[:42],
        "body": str(body or "").strip(),
        "aspect_ratio": "16:9" if str(aspect_ratio) == "16:9" else "9:16",
        "accent_color": str(accent_color or "#226448").strip() or "#226448",
        "duration_sec": round(dur_est, 2),
        "callouts": callouts,
    }
    if effective_captions:
        step_params["captions"] = effective_captions
    if narration_file is not None and narration_file.is_file():
        step_params["narration_file"] = str(narration_file)
    if explainer_file is not None and explainer_file.is_file():
        step_params["explainer_file"] = str(explainer_file)

    t0 = time.monotonic()
    res = runner.run_plan(
        job_id=job_id,
        plan={"steps": [{"step_id": "presenter_pkg", "op": "media.presenter_package", "params": step_params}]},
        ensure_packs=[],
        download_pack_fn=lambda *a, **k: None,
        progress_cb=lambda *_a: None,
    )

    output_dir.mkdir(parents=True, exist_ok=True)
    copied: dict[str, str] = {}
    for item in res.get("outputs") or []:
        role = str(item.get("role") or "")
        src = Path(str(item.get("local_path") or ""))
        if not src.is_file():
            continue
        if role == "video":
            dst = output_dir / "video.mp4"
            shutil.copy2(src, dst)
            copied["video"] = dst.name
        elif role == "portrait":
            dst = output_dir / "cover-portrait.png"
            shutil.copy2(src, dst)
            copied["portrait"] = dst.name
        elif role == "landscape":
            dst = output_dir / "cover-landscape.png"
            shutil.copy2(src, dst)
            copied["landscape"] = dst.name
        elif role == "contact_sheet":
            dst = output_dir / "contact-sheet-9.png"
            shutil.copy2(src, dst)
            copied["contact_sheet"] = dst.name

    pkg_metrics = dict((res.get("metrics") or {}).get("packaging_metrics") or {})
    pkg_metrics.setdefault("packaging_mode", mode)
    pkg_metrics.setdefault("render_elapsed_sec", round(time.monotonic() - t0, 2))
    (output_dir / "packaging-metrics.json").write_text(
        json.dumps(pkg_metrics, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return {
        "mode": mode,
        "outputs": copied,
        "packaging_metrics": pkg_metrics,
    }
