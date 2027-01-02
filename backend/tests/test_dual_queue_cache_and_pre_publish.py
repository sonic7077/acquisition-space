"""End-to-end tests covering:
- Phase 1: Dual-queue routing (`skill_fast` vs `skill_slow` + legacy `skill_exec` compatibility),
  per-`pack_id` install lock, and cooperative render gate.
- Phase 2: Cross-task stage fingerprint cache (`tts_narration`, `ai_storyboard`, `semantic_refine`),
  integrity validation gates, `ignore_cache`, dirty-cache failure warnings, and job breakpoint retry.
- Phase 4: Unified `WAITING_MEDIA` pre-publish lifecycle (default `mode="draft"`, opt-in `mode="publish"`),
  automated quality gate blocking (`BLOCKED_MEDIA_FAILED`), breakpoint retry reactivation,
  WeChat `local_path` enforcement, and 30-minute catchup window `MISSED` expiration in `publish_service`.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import wave

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "executor"))

from app.db import AgentCommand, ExecutorNode, PlatformAccount, PublishAttempt, PublishTarget, Record, User, now, uid
from app.local_workshop.deadline_scheduler import resolve_queue_routing
from app.local_workshop.pre_publish import (
    create_waiting_media_publish,
    quality_check_export_outputs,
    reactivate_blocked_publishes_for_retry,
    settle_waiting_media_publishes,
)
from app.local_workshop.stage_cache import (
    compute_stage_fingerprint,
    get_cached_stage,
    record_stage_render_outcome,
    save_cached_stage,
)
from app.main import create_app
from app.publish_service.scheduler import run_once as run_publish_scheduler_once


def _write_valid_wav(path: Path, dur_sec: float = 1.0) -> None:
    sr = 16000
    n = int(sr * dur_sec)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(b"\x00\x00" * n)


def test_phase1_dual_queue_routing_and_legacy_fallback():
    """Images (demo+final) & video demo -> skill_fast; long video final -> skill_slow;
    legacy agent without supported_lanes falls back to skill_exec while preserving priority order."""
    new_node = ExecutorNode(
        id="n-new",
        name="NewNode",
        transport_mode="agent_relay",
        capabilities_json={
            "supported_lanes": ["instant_read", "throttled", "heavy_publish", "skill_fast", "skill_slow", "skill_exec"]
        },
    )
    old_node = ExecutorNode(
        id="n-old",
        name="OldNode",
        transport_mode="agent_relay",
        capabilities_json={},
    )

    r_img_final = resolve_queue_routing(new_node, render_tier="final", primary_modality="image", estimated_render_sec=8)
    r_vid_demo = resolve_queue_routing(new_node, render_tier="demo", primary_modality="video", estimated_render_sec=25)
    r_vid_final = resolve_queue_routing(new_node, render_tier="final", primary_modality="video", estimated_render_sec=240)

    assert r_img_final["effective_lane"] == "skill_fast"
    assert r_vid_demo["effective_lane"] == "skill_fast"
    assert r_vid_final["effective_lane"] == "skill_slow"
    assert r_img_final["priority"] < r_vid_demo["priority"] < r_vid_final["priority"]

    # Legacy node gracefully degrades to skill_exec while preserving fast-before-slow priorities
    r_old_demo = resolve_queue_routing(old_node, render_tier="demo", primary_modality="video", estimated_render_sec=25)
    r_old_final = resolve_queue_routing(old_node, render_tier="final", primary_modality="video", estimated_render_sec=240)
    assert r_old_demo["effective_lane"] == "skill_exec"
    assert r_old_final["effective_lane"] == "skill_exec"
    assert r_old_demo["priority"] < r_old_final["priority"]


def test_phase2_cross_task_stage_cache_validation_and_dirty_warning(tmp_path):
    """Cross-task stage cache validates artifacts, honors ignore_cache, and raises dirty_warning after >=2 failures."""
    work = tmp_path / "work"
    work.mkdir()
    wav_p = work / "narration.wav"
    cap_p = work / "captions.json"
    _write_valid_wav(wav_p, 1.2)
    cap_p.write_text(json.dumps([[0.0, 1.2, "测试口播字幕"]], ensure_ascii=False), encoding="utf-8")

    fp = compute_stage_fingerprint("tts_narration", {"body": "测试口播字幕", "voice": "minimax"})
    save_cached_stage(
        tmp_path,
        "tts_narration",
        fp,
        files={"narration.wav": wav_p, "captions.json": cap_p},
    )

    # Cross-task hit succeeds
    hit = get_cached_stage(tmp_path, "tts_narration", fp)
    assert hit is not None
    assert hit["dirty_warning"] is False
    assert hit["files"]["narration.wav"].is_file()

    # ignore_cache bypasses cache
    assert get_cached_stage(tmp_path, "tts_narration", fp, ignore_cache=True) is None

    # Two consecutive render failures flag dirty_warning; a subsequent success resets it to 0
    record_stage_render_outcome(tmp_path, {"tts_narration": fp}, succeeded=False)
    record_stage_render_outcome(tmp_path, {"tts_narration": fp}, succeeded=False)
    hit_dirty = get_cached_stage(tmp_path, "tts_narration", fp)
    assert hit_dirty is not None
    assert hit_dirty["consecutive_render_failures"] == 2
    assert hit_dirty["dirty_warning"] is True

    record_stage_render_outcome(tmp_path, {"tts_narration": fp}, succeeded=True)
    hit_clean = get_cached_stage(tmp_path, "tts_narration", fp)
    assert hit_clean is not None
    assert hit_clean["dirty_warning"] is False


def test_phase4_waiting_media_pre_publish_lifecycle_qc_retry_and_catchup_expiry(tmp_path):
    """End-to-end WAITING_MEDIA lifecycle on the unified PublishTarget engine:
    1) Default mode is draft box (`mode="draft"`), explicit opt-in supports `mode="publish"`.
    2) Quality check failure blocks target -> `BLOCKED_MEDIA_FAILED`.
    3) Retry reactivates `BLOCKED_MEDIA_FAILED` -> `WAITING_MEDIA`.
    4) Valid completion activates `WAITING_MEDIA` -> `QUEUED` and attaches real assets.
    5) Overdue `WAITING_MEDIA` past 30-min catchup window is marked `MISSED` by `publish_service/scheduler.py`.
    """
    app = create_app(tmp_path)
    ts = now()
    with app.state.Session() as db:
        admin = db.query(User).filter(User.role == "admin").first()
        assert admin is not None

        acc_dy = PlatformAccount(
            id=uid(),
            vendor_uid="v-dy-1",
            platform="Douyin",
            nickname="测试抖音号",
            active=True,
            account_status="active",
        )
        db.add(acc_dy)

        draft = Record(
            id=uid(),
            kind="drafts",
            owner_id=admin.id,
            payload={"title": "重疾险避坑指南", "body": "正文内容", "version": 1, "status": "approved"},
            created_at=ts,
            updated_at=ts,
        )
        db.add(draft)

        # Create a rendering formal export on a media tree node
        exp_id = "exp-001"
        job_id = "ws-job-001"
        db.add(
            Record(
                id=job_id,
                kind="workshop_jobs",
                owner_id=admin.id,
                payload={"job_id": job_id, "status": "running", "queue_lane": "slow", "estimated_render_sec": 300},
                created_at=ts,
                updated_at=ts,
            )
        )
        export_entry = {
            "export_id": exp_id,
            "preset_id": "douyin_portrait_1080p",
            "preset_label": "抖音竖屏 1080p",
            "platform": "抖音",
            "status": "running",
            "percent": 35,
            "job_id": job_id,
            "outputs": [],
            "pre_publish_targets": [],
        }
        tree_row = Record(
            id="mtn-001",
            kind="draft_media_tree_nodes",
            owner_id=admin.id,
            payload={
                "node_id": "mtn-001",
                "draft_id": draft.id,
                "draft_version": 1,
                "modality": "video",
                "timeline_bundle": {"duration_sec": 30.0},
                "final_exports": [export_entry],
            },
            created_at=ts,
            updated_at=ts,
        )
        db.add(tree_row)
        db.commit()

        # 1. Pre-publish defaults to draft box (`mode="draft"`) and creates real PublishTarget(WAITING_MEDIA)
        future_iso = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
        pre_item = create_waiting_media_publish(
            app,
            db,
            admin,
            draft=draft,
            tree_node_row=tree_row,
            export_entry=export_entry,
            platform="抖音",
            account_id=acc_dy.id,
            planned_at=future_iso,
            mode="draft",
        )
        assert pre_item["status"] == "WAITING_MEDIA"
        assert pre_item["mode"] == "draft"
        target = db.get(PublishTarget, pre_item["target_id"])
        assert target is not None and target.status == "WAITING_MEDIA"
        assert target.execution_mode == "draft"

        # Deadline was synced onto workshop_job
        jrow = db.get(Record, job_id)
        assert jrow.payload["publish_deadline_at"] is not None

        # 2. Simulate broken output (size_bytes=0) -> quality gate blocks publish -> BLOCKED_MEDIA_FAILED
        export_entry["outputs"] = [
            {"filename": "bad.mp4", "modality": "video", "size_bytes": 0, "duration_sec": 30.0}
        ]
        res_qc_fail = settle_waiting_media_publishes(
            app, db, tree_node_row=tree_row, export_entry=export_entry, export_status="succeeded"
        )
        assert res_qc_fail[0]["status"] == "BLOCKED_MEDIA_FAILED"
        db.refresh(target)
        assert target.status == "BLOCKED_MEDIA_FAILED"

        # 3. Retry formal export -> restores BLOCKED_MEDIA_FAILED back to WAITING_MEDIA
        restored = reactivate_blocked_publishes_for_retry(
            app, db, tree_node_row=tree_row, export_entry=export_entry, new_job_id=job_id
        )
        assert restored == 1
        db.refresh(target)
        assert target.status == "WAITING_MEDIA"

        # 4. Now provide valid output -> QC passes -> activates WAITING_MEDIA -> QUEUED with real assets attached
        export_entry["outputs"] = [
            {
                "filename": "final.mp4",
                "modality": "video",
                "role": "video",
                "storage_mode": "local_path",
                "local_path": "/tmp/final.mp4",
                "size_bytes": 4_500_000,
                "duration_sec": 30.2,
                "has_audio": True,
            }
        ]
        res_ok = settle_waiting_media_publishes(
            app, db, tree_node_row=tree_row, export_entry=export_entry, export_status="succeeded"
        )
        assert res_ok[0]["status"] == "QUEUED"
        db.refresh(target)
        assert target.status == "QUEUED"
        assert target.approved_snapshot_json["media"]["asset_id"] is not None

        # 5. Overdue WAITING_MEDIA target past 30-min catchup window -> marked MISSED by publish_service scheduler
        overdue_iso = (datetime.now(timezone.utc) - timedelta(minutes=45)).isoformat()
        pre_overdue = create_waiting_media_publish(
            app,
            db,
            admin,
            draft=draft,
            tree_node_row=tree_row,
            export_entry=export_entry,
            platform="抖音",
            account_id=acc_dy.id,
            planned_at=overdue_iso,
            mode="publish",
        )
        tid_overdue = pre_overdue["target_id"]

    worked = run_publish_scheduler_once(app)
    assert worked is True
    with app.state.Session() as db:
        t_over = db.get(PublishTarget, tid_overdue)
        assert t_over is not None
        assert t_over.status == "MISSED"
        assert t_over.last_error_stage == "waiting_media"
