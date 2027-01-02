"""Independent verification suite (V3-1 ~ V3-5) for Phase 3:
Video render duration estimation (`estimated_render_sec`), EWMA self-calibration,
fast-queue short-video threshold routing, Earliest-Deadline-First (EDD) slow-queue
ordering, 20-minute buffer deadline preemption with 4 anti-thrashing guards, and
client pause/checkpoint/resume integrity.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import threading

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "executor"))

from app.db import AgentCommand, ExecutorNode, Record, now, uid
from app.local_workshop.deadline_scheduler import (
    DEADLINE_BUFFER_SEC,
    FAST_QUEUE_THRESHOLD_SEC,
    PRIO_FAST_SHORT_FINAL,
    compute_edd_priority,
    estimate_video_render_sec,
    evaluate_and_apply_node_deadline_schedule,
    record_node_render_perf,
    resolve_queue_routing,
    simulate_node_deadline_schedule,
)
from app.main import create_app


def _make_node(db, *, node_id: str | None = None, dual_lanes: bool = True, cores: int = 8, ram_gb: float = 16.0) -> ExecutorNode:
    nid = node_id or f"node-{uid()[:8]}"
    caps = {
        "cpu_cores": cores,
        "ram_gb": ram_gb,
        "hw_encoders": ["h264_videotoolbox"],
        "local_port": 18899,
        "platform_key": "macos_arm64",
    }
    if dual_lanes:
        caps["supported_lanes"] = ["instant_read", "throttled", "heavy_publish", "skill_fast", "skill_slow", "skill_exec"]
    node = ExecutorNode(
        id=nid,
        name=f"Node-{nid[-4:]}",
        node_scope="client_local",
        transport_mode="agent_relay",
        status="online",
        secret_hash="test-hash",
        capabilities_json=caps,
        last_heartbeat_at=now(),
    )
    db.add(node)
    db.commit()
    return node


def test_v3_1_duration_estimation_ewma_and_short_video_fast_routing(tmp_path):
    """V3-1: Hardware baseline estimation, EWMA history convergence, and <=60s short final -> skill_fast."""
    app = create_app(tmp_path)
    with app.state.Session() as db:
        node = _make_node(db, cores=8, ram_gb=16.0)

        # 1. Baseline estimate without history
        est_base = estimate_video_render_sec(
            db, node=node, engine="flat", duration_sec=60.0, fps=30, width=1920, height=1080, render_tier="final"
        )
        assert est_base["rate_source"] == "hardware_baseline"
        assert est_base["total_frames"] == 1800
        assert est_base["estimated_render_sec"] > FAST_QUEUE_THRESHOLD_SEC

        # 2. Record faster historical avg_fps samples -> EWMA converges upward -> estimated seconds drop
        for sample_fps in (45.0, 48.0, 50.0, 52.0):
            record_node_render_perf(
                db,
                node_id=node.id,
                engine="flat",
                width=1920,
                height=1080,
                avg_fps=sample_fps,
                render_elapsed_sec=36.0,
                frame_count=1800,
            )
        db.commit()

        est_hist = estimate_video_render_sec(
            db, node=node, engine="flat", duration_sec=60.0, fps=30, width=1920, height=1080, render_tier="final"
        )
        assert est_hist["rate_source"] == "ewma_history"
        assert est_hist["fps_rate_used"] >= 45.0
        assert est_hist["estimated_render_sec"] < est_base["estimated_render_sec"]

        # 3. Short final video with estimated_render_sec <= 60s automatically routes to skill_fast
        est_short = estimate_video_render_sec(
            db, node=node, engine="flat", duration_sec=10.0, fps=30, width=1920, height=1080, render_tier="final"
        )
        assert est_short["estimated_render_sec"] <= FAST_QUEUE_THRESHOLD_SEC
        route_short = resolve_queue_routing(
            node,
            render_tier="final",
            primary_modality="video",
            estimated_render_sec=est_short["estimated_render_sec"],
        )
        assert route_short["queue_lane"] == "fast"
        assert route_short["effective_lane"] == "skill_fast"
        assert route_short["priority"] == PRIO_FAST_SHORT_FINAL

        # 4. Long final video routes to skill_slow
        route_long = resolve_queue_routing(
            node,
            render_tier="final",
            primary_modality="video",
            estimated_render_sec=240,
        )
        assert route_long["queue_lane"] == "slow"
        assert route_long["effective_lane"] == "skill_slow"


def test_v3_2_edd_dynamic_priority_ordering_and_reschedule(tmp_path):
    """V3-2: Slow-queue jobs order strictly by earliest publish_deadline_at (unscheduled last),
    and changing a deadline dynamically reorders queued AgentCommands immediately."""
    app = create_app(tmp_path)
    base_now = datetime(2027, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    dl_1800 = (base_now + timedelta(hours=6)).isoformat()
    dl_1500 = (base_now + timedelta(hours=3)).isoformat()
    dl_1400 = (base_now + timedelta(hours=2)).isoformat()

    p15 = compute_edd_priority(publish_deadline_at=dl_1500, now_dt=base_now)
    p18 = compute_edd_priority(publish_deadline_at=dl_1800, now_dt=base_now)
    p_none = compute_edd_priority(publish_deadline_at=None, now_dt=base_now)
    assert p15 < p18 < p_none

    with app.state.Session() as db:
        node = _make_node(db)
        jobs_spec = [
            ("job-1800", dl_1800, "2027-01-01T11:50:00+00:00"),
            ("job-none", None, "2027-01-01T11:51:00+00:00"),
            ("job-1500", dl_1500, "2027-01-01T11:52:00+00:00"),
        ]
        for jid, dl, created in jobs_spec:
            act_id = f"workshop-{jid}"
            db.add(
                AgentCommand(
                    id=uid(),
                    action_id=act_id,
                    node_id=node.id,
                    tool_name="skill_plan_run",
                    arguments_json={"job_id": jid},
                    media_refs_json=[],
                    lane="skill_slow",
                    priority=50000,
                    status="queued",
                    created_at=created,
                )
            )
            db.add(
                Record(
                    id=jid,
                    kind="workshop_jobs",
                    payload={
                        "job_id": jid,
                        "action_id": act_id,
                        "node_id": node.id,
                        "status": "queued",
                        "queue_lane": "slow",
                        "estimated_render_sec": 180,
                        "publish_deadline_at": dl,
                        "created_at": created,
                    },
                    created_at=created,
                    updated_at=created,
                )
            )
        db.commit()

        res1 = evaluate_and_apply_node_deadline_schedule(app, db, node.id, now_dt=base_now)
        assert res1["ordered_queued_ids"] == ["job-1500", "job-1800", "job-none"]

        cmds = db.query(AgentCommand).filter(AgentCommand.node_id == node.id).order_by(AgentCommand.priority.asc()).all()
        assert [c.arguments_json["job_id"] for c in cmds] == ["job-1500", "job-1800", "job-none"]

        # Move job-1800 earlier to 14:00 -> jumps to front immediately!
        j18 = db.get(Record, "job-1800")
        p = dict(j18.payload)
        p["publish_deadline_at"] = dl_1400
        j18.payload = p
        db.commit()

        res2 = evaluate_and_apply_node_deadline_schedule(app, db, node.id, now_dt=base_now)
        assert res2["ordered_queued_ids"] == ["job-1800", "job-1500", "job-none"]
        cmds2 = db.query(AgentCommand).filter(AgentCommand.node_id == node.id).order_by(AgentCommand.priority.asc()).all()
        assert [c.arguments_json["job_id"] for c in cmds2] == ["job-1800", "job-1500", "job-none"]


def test_v3_3_twenty_minute_buffer_preemption_triggers_pause_command(tmp_path):
    """V3-3: Running unscheduled 10-min job A (20% done -> 480s left); queued 5-min job B due in 24 min
    breaches (planned_at - 20min) -> server dispatches `skill_plan_pause` on instant_read lane."""
    app = create_app(tmp_path)
    base_now = datetime(2027, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    dl_b = (base_now + timedelta(minutes=24)).isoformat()  # target finish = +4 min (240s)

    with app.state.Session() as db:
        node = _make_node(db)
        db.add(
            Record(
                id="job-A",
                kind="workshop_jobs",
                payload={
                    "job_id": "job-A",
                    "action_id": "workshop-job-A",
                    "node_id": node.id,
                    "status": "running",
                    "queue_lane": "slow",
                    "percent": 20,
                    "estimated_render_sec": 600,
                    "publish_deadline_at": None,
                    "preempted_count": 0,
                    "created_at": (base_now - timedelta(minutes=5)).isoformat(),
                },
            )
        )
        db.add(
            AgentCommand(
                id=uid(),
                action_id="workshop-job-B",
                node_id=node.id,
                tool_name="skill_plan_run",
                arguments_json={"job_id": "job-B"},
                media_refs_json=[],
                lane="skill_slow",
                priority=50000,
                status="queued",
            )
        )
        db.add(
            Record(
                id="job-B",
                kind="workshop_jobs",
                payload={
                    "job_id": "job-B",
                    "action_id": "workshop-job-B",
                    "node_id": node.id,
                    "status": "queued",
                    "queue_lane": "slow",
                    "estimated_render_sec": 300,
                    "publish_deadline_at": dl_b,
                    "created_at": base_now.isoformat(),
                },
            )
        )
        db.commit()

        res = evaluate_and_apply_node_deadline_schedule(app, db, node.id, now_dt=base_now)
        assert res["preempt_action"] is not None
        assert res["preempt_action"]["pause_job_id"] == "job-A"
        assert res["preempt_action"]["urgent_job_id"] == "job-B"
        assert res["pause_command_id"] is not None

        pause_cmd = db.get(AgentCommand, res["pause_command_id"])
        assert pause_cmd is not None
        assert pause_cmd.tool_name == "skill_plan_pause"
        assert pause_cmd.lane == "instant_read"
        assert pause_cmd.arguments_json["job_id"] == "job-A"

        # Job B marked deadline_at_risk & urgent priority
        jb = db.get(Record, "job-B")
        assert jb.payload["deadline_at_risk"] is True
        assert jb.payload["deadline_urgent"] is True


def test_v3_4_four_anti_thrashing_guards():
    """V3-4: Verify all 4 preemption guards independently."""
    base_now = datetime(2027, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    dl_urgent = (base_now + timedelta(minutes=25)).isoformat()

    queued_b = [{
        "job_id": "job-B",
        "title": "紧急发布视频",
        "queue_lane": "slow",
        "estimated_render_sec": 280,
        "publish_deadline_at": dl_urgent,
        "created_at": base_now.isoformat(),
    }]

    # Guard 1: Running job almost finished (remaining <= 60s or pct >= 90%) -> skip preempt
    sim_g1 = simulate_node_deadline_schedule(
        [{"job_id": "job-A", "queue_lane": "slow", "estimated_render_sec": 500, "percent": 92, "preempted_count": 0}],
        queued_b,
        now_dt=base_now,
    )
    assert sim_g1["preempt_action"] is None
    assert sim_g1["guard_skips"][0]["guard"] == "almost_finished"

    # Guard 2: Running job has earlier or within 15-min deadline -> skip preempt
    sim_g2 = simulate_node_deadline_schedule(
        [{
            "job_id": "job-A",
            "queue_lane": "slow",
            "estimated_render_sec": 600,
            "percent": 20,
            "publish_deadline_at": (base_now + timedelta(minutes=30)).isoformat(),  # within 15 min of 25 min
            "preempted_count": 0,
        }],
        queued_b,
        now_dt=base_now,
    )
    assert sim_g2["preempt_action"] is None
    assert sim_g2["guard_skips"][0]["guard"] == "running_deadline_dominant"

    # Guard 3: Anti-starvation cap (already preempted 2 times, urgent job is >40 min away) -> skip preempt
    far_urgent_q = [{
        "job_id": "job-C",
        "title": "稍后发布视频",
        "queue_lane": "slow",
        "estimated_render_sec": 1800,
        "publish_deadline_at": (base_now + timedelta(minutes=55)).isoformat(),
        "created_at": base_now.isoformat(),
    }]
    sim_g3 = simulate_node_deadline_schedule(
        [{"job_id": "job-A", "queue_lane": "slow", "estimated_render_sec": 1200, "percent": 20, "preempted_count": 2}],
        far_urgent_q,
        now_dt=base_now,
    )
    assert sim_g3["preempt_action"] is None
    assert sim_g3["guard_skips"][0]["guard"] == "max_preemptions_reached"

    # Guard 4: Unrecoverable risk (even starting now breaches target_finish) -> STILL preempts AND emits DEADLINE_AT_RISK warning
    impossible_q = [{
        "job_id": "job-D",
        "title": "极临期视频",
        "queue_lane": "slow",
        "estimated_render_sec": 600,
        "publish_deadline_at": (base_now + timedelta(minutes=22)).isoformat(),  # target finish = +2min < 10min est
        "created_at": base_now.isoformat(),
    }]
    sim_g4 = simulate_node_deadline_schedule(
        [{"job_id": "job-A", "queue_lane": "slow", "estimated_render_sec": 600, "percent": 10, "preempted_count": 0}],
        impossible_q,
        now_dt=base_now,
    )
    assert sim_g4["preempt_action"] is not None
    assert sim_g4["at_risk_warnings"]
    assert sim_g4["at_risk_warnings"][0]["code"] == "DEADLINE_AT_RISK"
    assert sim_g4["at_risk_warnings"][0]["unrecoverable"] is True


def test_v3_5_skill_runner_pause_saves_checkpoint_and_resumes_reusing_steps(tmp_path):
    """V3-5: SkillRunner paused mid-plan preserves scratch_dir + checkpoint.json,
    and resuming skips already-completed steps (`reused_steps`) with 0 duplicate work."""
    import skill_runtime as sr

    pm = sr.PluginManager(tmp_path)
    assets = sr.LocalAssetRegistry(tmp_path)
    runner = sr.SkillRunner(tmp_path, pm, assets)

    step1_calls = 0
    step2_calls = 0
    orig_cards = runner._op_render_social_cards

    def _tracked_cards(job_id, params, output_dir):
        nonlocal step1_calls, step2_calls
        if params.get("tag") == "step1":
            step1_calls += 1
            # Trigger deadline pause right after step 1 finishes
            runner.pause_job(job_id, reason="deadline_preempt")
        else:
            step2_calls += 1
        return orig_cards(job_id, params, output_dir)

    runner._op_render_social_cards = _tracked_cards  # type: ignore[method-assign]

    plan = {
        "protocol_version": "v2",
        "job_id": "job-v35",
        "skill_id": "workshop-social-card-local",
        "pack_requirements": {},
        "steps": [
            {
                "step_id": "card_part_1",
                "op": "image.render_social_cards",
                "params": {
                    "tag": "step1",
                    "cards": [{"heading": "第一段", "bullets": ["要点A"]}],
                    "render_tier": "final",
                },
            },
            {
                "step_id": "card_part_2",
                "op": "image.render_social_cards",
                "params": {
                    "tag": "step2",
                    "cards": [{"heading": "第二段", "bullets": ["要点B"]}],
                    "render_tier": "final",
                },
            },
        ],
    }

    # First run: step 1 completes, then pause_ev triggers before step 2 -> PAUSED_PREEMPTED & scratch preserved
    res1 = runner.run_plan(
        job_id="job-v35",
        plan=plan,
        ensure_packs=[],
        download_pack_fn=lambda *a, **k: None,
        progress_cb=lambda *a: None,
        queue_lane="slow",
    )
    assert res1["status"] == "PAUSED_PREEMPTED"
    assert res1["paused_preempted"] is True
    assert step1_calls == 1
    assert step2_calls == 0

    cp_file = assets.scratch_dir / "job-v35" / "checkpoint.json"
    assert cp_file.is_file()
    cp_json = json.loads(cp_file.read_text(encoding="utf-8"))
    assert "card_part_1" in cp_json.get("completed_steps", {})

    # Second run: resume_from_job_id="job-v35" -> skips card_part_1 completely, executes only card_part_2!
    res2 = runner.run_plan(
        job_id="job-v35",
        plan=plan,
        ensure_packs=[],
        download_pack_fn=lambda *a, **k: None,
        progress_cb=lambda *a: None,
        resume_from_job_id="job-v35",
        queue_lane="slow",
    )
    assert res2.get("paused_preempted") is not True
    assert "card_part_1" in res2["metrics"]["reused_steps"]
    assert step1_calls == 1  # NOT re-executed!
    assert step2_calls == 1
    assert len(res2["outputs"]) >= 2
    # Scratch directory cleaned after clean completion
    assert not (assets.scratch_dir / "job-v35").exists()
