"""Client-first Whisper ASR transcription helper (B2).

Routes audio/video transcription & custom-audio alignment to the user's online thick client
(`asr.transcribe` + `pack-asr-local` / `whisper.cpp`) before touching Server CPU `faster-whisper`.
Never silently falls back to Server CPU when the caller explicitly forbids cloud fallback.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import time
from typing import Any

from sqlalchemy import select

from ..db import AgentCommand, ExecutorNode, User, uid
from .packs import load_pack_catalog


def _is_node_online(node: ExecutorNode | None, *, max_age_sec: float = 95.0) -> bool:
    if not node or node.status == "revoked" or not node.last_heartbeat_at:
        return False
    try:
        hb = datetime.fromisoformat(str(node.last_heartbeat_at).replace("Z", "+00:00"))
        age = (datetime.now(timezone.utc) - hb).total_seconds()
        return age <= max_age_sec
    except ValueError:
        return False


def find_online_asr_client(db, user: User | None) -> dict[str, Any] | None:
    """Return the user's best online thick-client node capable of `asr.transcribe`."""
    if not user:
        return None
    stmt = (
        select(ExecutorNode)
        .where(
            ExecutorNode.owner_user_id == user.id,
            ExecutorNode.node_scope == "client_local",
            ExecutorNode.status != "revoked",
        )
        .order_by(ExecutorNode.last_heartbeat_at.desc())
    )
    for node in db.scalars(stmt):
        if not _is_node_online(node):
            continue
        caps = node.capabilities_json if isinstance(node.capabilities_json, dict) else {}
        ops = set(caps.get("supported_ops") or [])
        if "asr.transcribe" not in ops:
            continue
        return {
            "node_id": node.id,
            "node_name": node.name or node.id,
            "platform_key": str(caps.get("platform_key") or "macos_arm64"),
            "asr_local_ready": bool(caps.get("asr_local_ready", False)),
            "capabilities": caps,
        }
    return None


def build_local_asr_transcribe_plan(
    *,
    data_dir: Path,
    job_id: str,
    input_file_ref: str,
    language: str = "zh",
    is_video: bool = False,
    platform_key: str = "macos_arm64",
) -> dict[str, Any]:
    """Compile a declarative zero-upload thick-client plan for audio/video Whisper transcription."""
    catalog = load_pack_catalog(data_dir)
    ensure_packs: list[dict[str, Any]] = []
    for pid, req in (("pack-media-core", True), ("pack-asr-local", False)):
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
                    "download_path": str(
                        art.get("download_path")
                        or f"/internal/agents/plugin-packs/{pid}/{pinfo.get('latest_version', '1.0.0')}/{art.get('platform', 'noarch')}"
                    ),
                    "required": req,
                }
            )

    steps: list[dict[str, Any]] = []
    asr_input = input_file_ref
    if is_video:
        steps.append(
            {
                "step_id": "extract_audio",
                "op": "media.extract_audio",
                "params": {"input_file": input_file_ref, "sample_rate": 16000, "channels": 1},
            }
        )
        asr_input = "@step:extract_audio.audio_path"
    steps.append(
        {
            "step_id": "whisper_asr",
            "op": "asr.transcribe",
            "params": {
                "audio_file": asr_input,
                "input_file": asr_input,
                "language": str(language or "zh").strip() or "zh",
            },
        }
    )
    return {
        "job_id": job_id,
        "skill_id": "copy-local-media-transcribe",
        "ensure_packs": ensure_packs,
        "steps": steps,
    }


def try_client_transcribe_media(
    app,
    user: User | None,
    *,
    media_path: Path,
    language: str = "zh",
    force_cloud: bool = False,
    timeout_sec: float = 360.0,
) -> dict[str, Any] | None:
    """Attempt client-first Whisper transcription on user's online thick client.

    Returns `{text, segments, words, source, node_name, elapsed_sec}` on success,
    or `None` when `force_cloud=True` or no online ASR thick client is available.
    """
    if force_cloud or app is None or user is None or not Path(media_path).is_file():
        return None
    from .service import enqueue_agent_workshop_command

    with app.state.Session() as db:
        client_info = find_online_asr_client(db, user)
        if not client_info:
            return None

    # Stage symlink/copy in data_dir/asr-staging/<token> so agent can fetch via authorized internal route
    token = f"asr_{uid()[:16]}"
    ext = Path(media_path).suffix.lower() or ".wav"
    is_video = ext in (".mp4", ".mov", ".webm", ".mkv", ".avi")
    staging_dir = (app.state.data_dir / "asr-staging" / token).resolve()
    staging_dir.mkdir(parents=True, exist_ok=True)
    staged_name = f"media{ext}"
    staged_path = staging_dir / staged_name
    try:
        import hashlib
        import shutil

        shutil.copy2(media_path, staged_path)
        sha256 = hashlib.sha256(staged_path.read_bytes()).hexdigest()
        size_bytes = staged_path.stat().st_size
        asset_id = f"asr_staging__{token}__{staged_name}"
        asset_token = f"$ASSET:{asset_id}"
        job_id = f"asr-{token}"
        action_id = f"asr-{token}-{uid()[:6]}"
        plan = build_local_asr_transcribe_plan(
            data_dir=app.state.data_dir,
            job_id=job_id,
            input_file_ref=asset_token,
            language=language,
            is_video=is_video,
            platform_key=client_info["platform_key"],
        )
        media_refs = [
            {
                "token": asset_token,
                "asset_id": asset_id,
                "filename": staged_name,
                "sha256": sha256,
                "size_bytes": size_bytes,
                "bytes": size_bytes,
                "download_path": f"/internal/agents/assets/{asset_id}",
            }
        ]
        with app.state.Session() as db:
            cmd = enqueue_agent_workshop_command(
                app,
                db,
                node_id=client_info["node_id"],
                action_id=action_id,
                tool_name="skill_plan_run",
                arguments={
                    "job_id": job_id,
                    "plan": plan,
                    "ensure_packs": plan["ensure_packs"],
                },
                media_refs=media_refs,
            )
            cmd_id = cmd.id

        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout_sec:
            with app.state.Session() as db:
                row = db.get(AgentCommand, cmd_id)
                if not row:
                    return None
                st = str(row.status or "")
                res = dict(row.result_json or {})
            if st == "succeeded":
                payload = res.get("payload") if isinstance(res.get("payload"), dict) else {}
                text = str(payload.get("transcript_text") or payload.get("text") or "").strip()
                if not text and isinstance(payload.get("outputs"), list):
                    for out_item in payload["outputs"]:
                        if isinstance(out_item, dict) and out_item.get("modality") == "text":
                            cand = str(out_item.get("text") or "").strip()
                            if cand and not cand.startswith("【本机音频抽取已完成】"):
                                text = cand
                                break
                segments = payload.get("segments") if isinstance(payload.get("segments"), list) else []
                words = payload.get("words") if isinstance(payload.get("words"), list) else []
                if text or segments or words:
                    return {
                        "text": text,
                        "segments": segments,
                        "words": words,
                        "source": "thick_client_whisper",
                        "node_name": client_info["node_name"],
                        "elapsed_sec": round(time.monotonic() - t0, 2),
                    }
                return None
            if st in ("failed", "cancelled", "expired"):
                return None
            time.sleep(0.6)
        return None
    finally:
        import shutil

        shutil.rmtree(staging_dir, ignore_errors=True)
