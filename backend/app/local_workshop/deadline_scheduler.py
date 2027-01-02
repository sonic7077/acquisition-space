"""Video render duration estimation, dual-queue routing, and deadline-aware preemptive scheduling.

Independent module covering:
1. `estimate_video_render_sec`: computes and persists estimated render duration using per-node
   EWMA historical `avg_fps` (fallback to hardware baseline) * safety factor (1.2).
2. `resolve_queue_routing`: routes tasks into `skill_fast` vs `skill_slow` (with automatic
   degradation to legacy `skill_exec` + priority ordering for un-upgraded clients).
3. `compute_edd_priority`: Earliest-Deadline-First dynamic priority mapping for `skill_slow`.
4. `simulate_node_deadline_schedule`: rolls forward projected completion times across active +
   queued jobs and decides whether to preempt a running low-priority job when a queued job's
   projected completion breaches `publish_deadline_at - 20min`, enforced by 4 anti-thrashing guards.
5. `evaluate_and_apply_node_deadline_schedule`: persists updated priorities/warnings on DB
   records and dispatches `skill_plan_pause` via `instant_read` when preemption is warranted.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
import math
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified

from ..db import AgentCommand, ExecutorNode, Record, now, uid
from ..operations.transport import classify_command_routing

LOG = logging.getLogger("acquisition.local_workshop.deadline_scheduler")

FAST_QUEUE_THRESHOLD_SEC = 60
DEADLINE_BUFFER_SEC = 20 * 60  # 20 minutes safety margin before planned publish
MIN_REMAINING_FOR_PREEMPT_SEC = 60
MAX_PROGRESS_FOR_PREEMPT_PCT = 90
DEADLINE_DOMINANCE_MARGIN_SEC = 15 * 60  # 15 minutes
MAX_PREEMPTIONS_PER_JOB = 2
SAFETY_FACTOR = 1.2

NODE_PERF_KIND = "workshop_node_render_perf"
WORKSHOP_JOB_KIND = "workshop_jobs"

# Priority tiers (smaller number = higher priority in AgentCommand.priority.asc())
PRIO_FAST_IMAGE = 20
PRIO_FAST_PLUGIN = 25
PRIO_FAST_DEMO = 30
PRIO_FAST_SHORT_FINAL = 40
PRIO_SLOW_URGENT_BASE = 1000       # [1000 .. 1999] urgent deadline jobs ordered by deadline
PRIO_SLOW_SCHEDULED_BASE = 2000    # [2000 .. 49999] EDD scheduled jobs ordered by deadline
PRIO_SLOW_UNSCHEDULED = 50000      # unscheduled slow jobs FIFO by created_at

# Conservative baseline render FPS (frames rendered per wall-clock second) by engine when no history exists
_ENGINE_BASE_FPS: dict[str, float] = {
    "flat": 14.0,
    "markmap": 12.0,
    "lanshu": 10.0,
    "pixel": 8.0,
    "assemble": 24.0,
    "polish": 28.0,
}

_ENGINE_PREPROCESS_SEC: dict[str, float] = {
    "flat": 4.0,
    "markmap": 8.0,
    "lanshu": 10.0,
    "pixel": 12.0,
    "assemble": 3.0,
    "polish": 2.0,
}


def parse_iso_utc(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).strip().replace("Z", "+00:00"))
        return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def _perf_bucket_key(engine: str, width: int, height: int) -> str:
    eng = str(engine or "flat").strip().lower()
    pixels = max(1, int(width or 1920) * int(height or 1080))
    if pixels <= 640 * 480:
        res_tier = "sd"
    elif pixels <= 1280 * 720:
        res_tier = "hd"
    else:
        res_tier = "fhd"
    return f"{eng}:{res_tier}"


def _node_perf_record_id(node_id: str) -> str:
    return f"node-perf:{node_id}"


def record_node_render_perf(
    db,
    *,
    node_id: str,
    engine: str,
    width: int,
    height: int,
    avg_fps: float,
    render_elapsed_sec: float = 0.0,
    frame_count: int = 0,
) -> dict[str, Any]:
    """Update per-node EWMA rendering FPS (window of last 10 runs) for future duration estimation."""
    if not node_id or avg_fps <= 0.05:
        return {}
    rec_id = _node_perf_record_id(node_id)
    bkey = _perf_bucket_key(engine, width, height)
    ts = now()
    row = db.get(Record, rec_id)
    payload = dict(row.payload or {}) if (row and row.kind == NODE_PERF_KIND) else {"node_id": node_id, "buckets": {}}
    buckets = dict(payload.get("buckets") or {})
    entry = dict(buckets.get(bkey) or {})
    samples = [float(x) for x in (entry.get("samples") or []) if isinstance(x, (int, float)) and x > 0.05]
    samples.append(round(float(avg_fps), 3))
    samples = samples[-10:]

    # Exponentially weighted moving average (alpha=0.35 favors recent host load)
    ewma = samples[0]
    for s in samples[1:]:
        ewma = 0.35 * s + 0.65 * ewma

    entry.update({
        "engine": str(engine or "flat").lower(),
        "samples": samples,
        "sample_count": len(samples),
        "ewma_fps": round(ewma, 3),
        "last_elapsed_sec": round(float(render_elapsed_sec or 0.0), 2),
        "last_frame_count": int(frame_count or 0),
        "updated_at": ts,
    })
    buckets[bkey] = entry
    payload["buckets"] = buckets
    payload["updated_at"] = ts

    if row is None:
        db.add(Record(id=rec_id, kind=NODE_PERF_KIND, payload=payload, created_at=ts, updated_at=ts))
    else:
        row.payload = payload
        flag_modified(row, "payload")
        row.updated_at = ts
    db.flush()
    return entry


def _hardware_baseline_fps(node: ExecutorNode | None, engine: str, width: int, height: int) -> float:
    base = _ENGINE_BASE_FPS.get(str(engine or "flat").lower(), 12.0)
    caps = (node.capabilities_json or {}) if node is not None else {}
    cores = int(caps.get("cpu_cores") or 0)
    ram_gb = float(caps.get("ram_gb") or 0.0)
    hw_enc = bool(caps.get("hw_encoders"))

    factor = 1.0
    if cores >= 12 and ram_gb >= 24.0:
        factor *= 1.45
    elif cores >= 8 and ram_gb >= 16.0:
        factor *= 1.15
    elif 0 < cores <= 4 or (0.0 < ram_gb < 12.0):
        factor *= 0.72
    if hw_enc:
        factor *= 1.12

    pixels = max(1, int(width or 1920) * int(height or 1080))
    res_scale = (1920 * 1080) / float(pixels)
    # Resolution scaling is sub-linear due to browser overhead
    res_factor = max(0.55, min(2.4, math.sqrt(res_scale)))
    return round(max(2.0, base * factor * res_factor), 2)


def estimate_video_render_sec(
    db,
    *,
    node: ExecutorNode | None,
    engine: str,
    duration_sec: float,
    fps: int,
    width: int,
    height: int,
    render_tier: str = "final",
    client_preprocess: bool = False,
) -> dict[str, Any]:
    """Estimate and return video render duration (seconds) using EWMA history or hardware baseline."""
    eng = str(engine or "flat").strip().lower()
    eff_dur = max(1.0, float(duration_sec or 15.0))
    eff_fps = max(8, min(60, int(fps or (12 if render_tier == "demo" else 30))))
    eff_w = max(240, int(width or (640 if render_tier == "demo" else 1920)))
    eff_h = max(180, int(height or (360 if render_tier == "demo" else 1080)))
    total_frames = max(1, int(round(eff_dur * eff_fps)))

    rate_source = "hardware_baseline"
    fps_rate = _hardware_baseline_fps(node, eng, eff_w, eff_h)

    if db is not None and node is not None:
        rec = db.get(Record, _node_perf_record_id(node.id))
        if rec and rec.kind == NODE_PERF_KIND:
            bkey = _perf_bucket_key(eng, eff_w, eff_h)
            bentry = ((rec.payload or {}).get("buckets") or {}).get(bkey)
            if isinstance(bentry, dict) and float(bentry.get("ewma_fps") or 0) > 0.2:
                fps_rate = float(bentry["ewma_fps"])
                rate_source = "ewma_history"

    preprocess_sec = _ENGINE_PREPROCESS_SEC.get(eng, 5.0)
    if client_preprocess:
        preprocess_sec += 6.0 if eng == "lanshu" else 3.0
    if render_tier == "demo":
        preprocess_sec *= 0.6

    encode_overhead = 3.0 if render_tier == "demo" else 6.0
    raw_sec = preprocess_sec + (total_frames / max(0.5, fps_rate)) + encode_overhead
    est_sec = max(5, int(math.ceil(raw_sec * SAFETY_FACTOR)))

    return {
        "estimated_render_sec": est_sec,
        "total_frames": total_frames,
        "fps_rate_used": round(fps_rate, 2),
        "rate_source": rate_source,
        "safety_factor": SAFETY_FACTOR,
    }


def compute_edd_priority(
    *,
    publish_deadline_at: str | None,
    deadline_urgent: bool = False,
    now_dt: datetime | None = None,
) -> int:
    """Map a slow-queue job's deadline into a strictly monotonic integer priority (smaller = earlier)."""
    dl_dt = parse_iso_utc(publish_deadline_at)
    if dl_dt is None:
        return PRIO_SLOW_URGENT_BASE if deadline_urgent else PRIO_SLOW_UNSCHEDULED
    ref_dt = now_dt or datetime.now(timezone.utc)
    delta_min = int((dl_dt - ref_dt).total_seconds() // 60)
    if deadline_urgent:
        # [1000 .. 1999] ordered by earliest deadline (supports overdue up to -200m and ahead up to +799m)
        return PRIO_SLOW_URGENT_BASE + max(0, min(999, delta_min + 200))
    # [2000 .. 49999] ordered by earliest deadline down to 1-min resolution (~33 days ahead)
    return PRIO_SLOW_SCHEDULED_BASE + max(0, min(47999, delta_min + 200))


def node_supports_dual_skill_lanes(node: ExecutorNode | None) -> bool:
    if node is None:
        return False
    caps = node.capabilities_json if isinstance(node.capabilities_json, dict) else {}
    lanes = caps.get("supported_lanes")
    if not isinstance(lanes, (list, tuple, set)):
        return False
    lane_set = {str(x).strip() for x in lanes}
    return "skill_fast" in lane_set and "skill_slow" in lane_set


def resolve_queue_routing(
    node: ExecutorNode | None,
    *,
    render_tier: str,
    primary_modality: str,
    estimated_render_sec: int | None = None,
    publish_deadline_at: str | None = None,
    tool_name: str = "skill_plan_run",
    deadline_urgent: bool = False,
    fast_threshold_sec: int = FAST_QUEUE_THRESHOLD_SEC,
    now_dt: datetime | None = None,
) -> dict[str, Any]:
    """Classify a workshop command into logical queue (`fast`|`slow`), effective lane, and priority."""
    tier = str(render_tier or "final").strip().lower()
    mod = str(primary_modality or "image").strip().lower()

    if tool_name != "skill_plan_run":
        logical_queue = "fast"
        priority = PRIO_FAST_PLUGIN
        reason = "plugin_maintenance"
    elif mod != "video":
        logical_queue = "fast"
        priority = PRIO_FAST_IMAGE
        reason = "image_modality_fast"
    elif tier == "demo":
        logical_queue = "fast"
        priority = PRIO_FAST_DEMO
        reason = "video_demo_interactive"
    elif estimated_render_sec is not None and int(estimated_render_sec) <= int(fast_threshold_sec):
        logical_queue = "fast"
        priority = PRIO_FAST_SHORT_FINAL
        reason = f"short_video_est_le_{fast_threshold_sec}s"
    else:
        logical_queue = "slow"
        priority = compute_edd_priority(
            publish_deadline_at=publish_deadline_at,
            deadline_urgent=deadline_urgent,
            now_dt=now_dt,
        )
        reason = "deadline_urgent" if deadline_urgent else ("edd_scheduled" if publish_deadline_at else "slow_background")

    if node_supports_dual_skill_lanes(node):
        effective_lane = "skill_fast" if logical_queue == "fast" else "skill_slow"
    else:
        # Legacy agent compatibility: route to skill_exec while retaining priority ordering
        effective_lane = "skill_exec"

    return {
        "queue_lane": logical_queue,
        "effective_lane": effective_lane,
        "priority": priority,
        "routing_reason": reason,
    }


def _estimate_running_remaining_sec(job: dict[str, Any], now_dt: datetime) -> int:
    raw_eta = job.get("eta_seconds")
    if isinstance(raw_eta, (int, float)) and raw_eta >= 0:
        eta_ts = parse_iso_utc(job.get("eta_updated_at"))
        age = max(0.0, (now_dt - eta_ts).total_seconds()) if eta_ts else 0.0
        return max(0, int(round(float(raw_eta) - age)))
    est_total = max(30, int(job.get("estimated_render_sec") or 180))
    pct = max(0, min(100, int(job.get("percent") or 0)))
    return max(0, int(round(est_total * (100 - pct) / 100.0)))


def simulate_node_deadline_schedule(
    running_jobs: list[dict[str, Any]],
    queued_jobs: list[dict[str, Any]],
    *,
    now_dt: datetime | None = None,
    buffer_sec: int = DEADLINE_BUFFER_SEC,
    min_remaining_sec: int = MIN_REMAINING_FOR_PREEMPT_SEC,
    max_progress_pct: int = MAX_PROGRESS_FOR_PREEMPT_PCT,
    dominance_margin_sec: int = DEADLINE_DOMINANCE_MARGIN_SEC,
    max_preemptions: int = MAX_PREEMPTIONS_PER_JOB,
) -> dict[str, Any]:
    """Pure simulation of slow-queue projected completion times and deadline preemption decisions.

    Returns:
      - `ordered_queued`: queued slow jobs sorted by EDD (earliest publish_deadline_at first, unscheduled last)
      - `projections`: dict[job_id -> {projected_finish_at, target_finish_at, slack_sec, at_risk, unrecoverable_risk}]
      - `urgent_job_ids`: list of queued job_ids breaching `publish_deadline_at - buffer_sec`
      - `at_risk_warnings`: list of {job_id, title, publish_deadline_at, projected_finish_at, unrecoverable}
      - `preempt_action`: None or {pause_job_id, urgent_job_id, reason, running_remaining_sec, urgent_slack_sec}
      - `guard_skips`: list of {pause_job_id, urgent_job_id, guard} explaining why preemption was skipped
    """
    ref_now = now_dt or datetime.now(timezone.utc)

    # Focus on slow-lane video jobs for deadline scheduling
    slow_running = [j for j in running_jobs if str(j.get("queue_lane") or "slow") == "slow"]
    slow_queued = [j for j in queued_jobs if str(j.get("queue_lane") or "slow") == "slow"]

    def _edd_sort_key(j: dict[str, Any]) -> tuple[int, str, str]:
        dl = parse_iso_utc(j.get("publish_deadline_at"))
        if dl is not None:
            return (0, dl.isoformat(), str(j.get("created_at") or ""))
        return (1, "9999-12-31T23:59:59+00:00", str(j.get("created_at") or ""))

    ordered_queued = sorted(slow_queued, key=_edd_sort_key)

    # Cumulative time cursor starts after currently running slow job finishes
    running_job = slow_running[0] if slow_running else None
    running_rem_sec = _estimate_running_remaining_sec(running_job, ref_now) if running_job else 0
    cursor_dt = ref_now + timedelta(seconds=running_rem_sec)

    projections: dict[str, dict[str, Any]] = {}
    urgent_jobs: list[dict[str, Any]] = []
    at_risk_warnings: list[dict[str, Any]] = []

    for j in ordered_queued:
        jid = str(j.get("job_id") or "")
        est_sec = max(10, int(j.get("estimated_render_sec") or 180))
        proj_finish = cursor_dt + timedelta(seconds=est_sec)
        cursor_dt = proj_finish

        dl_dt = parse_iso_utc(j.get("publish_deadline_at"))
        target_finish = (dl_dt - timedelta(seconds=int(buffer_sec))) if dl_dt is not None else None
        slack_sec = int((target_finish - proj_finish).total_seconds()) if target_finish is not None else None
        at_risk = bool(slack_sec is not None and slack_sec < 0)

        # Even if started RIGHT NOW, would it still breach target_finish?
        immediate_finish = ref_now + timedelta(seconds=est_sec)
        unrecoverable = bool(target_finish is not None and immediate_finish > target_finish)

        projections[jid] = {
            "estimated_render_sec": est_sec,
            "projected_finish_at": proj_finish.isoformat(),
            "publish_deadline_at": dl_dt.isoformat() if dl_dt else None,
            "target_finish_at": target_finish.isoformat() if target_finish else None,
            "slack_sec": slack_sec,
            "at_risk": at_risk,
            "unrecoverable_risk": unrecoverable,
        }
        if at_risk:
            urgent_jobs.append(j)
            at_risk_warnings.append({
                "job_id": jid,
                "title": str(j.get("title") or jid),
                "publish_deadline_at": dl_dt.isoformat() if dl_dt else "",
                "target_finish_at": target_finish.isoformat() if target_finish else "",
                "projected_finish_at": proj_finish.isoformat(),
                "slack_sec": slack_sec,
                "unrecoverable": unrecoverable,
                "code": "DEADLINE_AT_RISK",
            })

    preempt_action: dict[str, Any] | None = None
    guard_skips: list[dict[str, Any]] = []

    if running_job is not None and urgent_jobs:
        r_jid = str(running_job.get("job_id") or "")
        r_pct = int(running_job.get("percent") or 0)
        r_preempt_cnt = int(running_job.get("preempted_count") or 0)
        r_dl = parse_iso_utc(running_job.get("publish_deadline_at"))

        # Pick earliest-deadline urgent candidate
        cand = urgent_jobs[0]
        c_jid = str(cand.get("job_id") or "")
        c_dl = parse_iso_utc(cand.get("publish_deadline_at"))
        c_proj = projections[c_jid]

        # Guard 1: Don't interrupt a running job that is almost finished
        if running_rem_sec <= min_remaining_sec or r_pct >= max_progress_pct:
            guard_skips.append({
                "pause_job_id": r_jid,
                "urgent_job_id": c_jid,
                "guard": "almost_finished",
                "detail": f"当前任务剩余 {running_rem_sec}s / 进度 {r_pct}%，等待其自然完成",
            })
        # Guard 2: Don't preempt a running job whose deadline is earlier or within dominance margin (15 min)
        elif r_dl is not None and c_dl is not None and r_dl <= (c_dl + timedelta(seconds=dominance_margin_sec)):
            guard_skips.append({
                "pause_job_id": r_jid,
                "urgent_job_id": c_jid,
                "guard": "running_deadline_dominant",
                "detail": "正在执行的任务截止时间更早或相近（15分钟内），不触发抢占",
            })
        # Guard 3: Anti-starvation cap (allow bypass only if urgent job is <= 40 min from deadline)
        elif r_preempt_cnt >= max_preemptions and not (
            c_dl is not None and (c_dl - ref_now).total_seconds() <= (buffer_sec + 1200)
        ):
            guard_skips.append({
                "pause_job_id": r_jid,
                "urgent_job_id": c_jid,
                "guard": "max_preemptions_reached",
                "detail": f"正在执行的任务已被抢占 {r_preempt_cnt} 次，触发防饿死保护",
            })
        else:
            preempt_action = {
                "pause_job_id": r_jid,
                "urgent_job_id": c_jid,
                "reason": "deadline_preempt",
                "running_remaining_sec": running_rem_sec,
                "urgent_slack_sec": c_proj["slack_sec"],
                "unrecoverable_risk": c_proj["unrecoverable_risk"],
            }

    return {
        "evaluated_at": ref_now.isoformat(),
        "buffer_sec": int(buffer_sec),
        "running_job_id": str(running_job.get("job_id") or "") if running_job else None,
        "running_remaining_sec": running_rem_sec,
        "ordered_queued_ids": [str(j.get("job_id") or "") for j in ordered_queued],
        "projections": projections,
        "urgent_job_ids": [str(j.get("job_id") or "") for j in urgent_jobs],
        "at_risk_warnings": at_risk_warnings,
        "preempt_action": preempt_action,
        "guard_skips": guard_skips,
    }


def evaluate_and_apply_node_deadline_schedule(
    app,
    db,
    node_id: str,
    *,
    now_dt: datetime | None = None,
    dispatch_pause: bool = True,
) -> dict[str, Any]:
    """Recompute EDD priorities, persist deadline risk flags, and enqueue `skill_plan_pause` if needed."""
    if not node_id:
        return {"evaluated": False}
    ref_now = now_dt or datetime.now(timezone.utc)
    rows = db.scalars(
        select(Record).where(Record.kind == WORKSHOP_JOB_KIND).order_by(Record.created_at.asc())
    ).all()

    node_rows: list[Record] = []
    running_jobs: list[dict[str, Any]] = []
    queued_jobs: list[dict[str, Any]] = []
    row_by_job_id: dict[str, Record] = {}

    for r in rows:
        p = dict(r.payload or {})
        if str(p.get("node_id") or "") != node_id:
            continue
        st = str(p.get("status") or "")
        if st not in ("running", "queued"):
            continue
        node_rows.append(r)
        jid = str(p.get("job_id") or r.id)
        row_by_job_id[jid] = r
        if st == "running":
            running_jobs.append(p)
        elif st == "queued":
            queued_jobs.append(p)

    sim = simulate_node_deadline_schedule(running_jobs, queued_jobs, now_dt=ref_now)
    urgent_set = set(sim["urgent_job_ids"])
    ts = now()
    dirty = False

    # Update EDD priorities on queued AgentCommands & risk metadata on workshop_jobs
    for jid, proj in sim["projections"].items():
        r = row_by_job_id.get(jid)
        if not r:
            continue
        p = dict(r.payload or {})
        is_urgent = jid in urgent_set
        new_prio = compute_edd_priority(
            publish_deadline_at=p.get("publish_deadline_at"),
            deadline_urgent=is_urgent,
            now_dt=ref_now,
        )
        changed_job = False
        for k, v in (
            ("queue_priority", new_prio),
            ("projected_finish_at", proj["projected_finish_at"]),
            ("deadline_target_finish_at", proj["target_finish_at"]),
            ("deadline_slack_sec", proj["slack_sec"]),
            ("deadline_at_risk", proj["at_risk"]),
            ("deadline_unrecoverable_risk", proj["unrecoverable_risk"]),
            ("deadline_urgent", is_urgent),
        ):
            if p.get(k) != v:
                p[k] = v
                changed_job = True
        if changed_job:
            r.payload = p
            flag_modified(r, "payload")
            r.updated_at = ts
            dirty = True

        action_id = str(p.get("action_id") or "")
        if action_id:
            cmd = db.scalar(
                select(AgentCommand).where(
                    AgentCommand.action_id == action_id,
                    AgentCommand.status == "queued",
                )
            )
            if cmd and int(cmd.priority or 0) != new_prio:
                cmd.priority = new_prio
                cmd.updated_at = ts
                dirty = True

    preempt = sim.get("preempt_action")
    pause_command_id: str | None = None
    if preempt and dispatch_pause:
        pause_jid = preempt["pause_job_id"]
        pause_row = row_by_job_id.get(pause_jid)
        if pause_row is not None:
            pp = dict(pause_row.payload or {})
            if not pp.get("preempt_pause_requested"):
                pause_action_id = f"workshop-pause-{pause_jid}-{uid()[:6]}"
                lane, prio, ttl_sec, req_rl = classify_command_routing("skill_plan_pause")
                expires_at = (
                    (datetime.now(timezone.utc) + timedelta(seconds=ttl_sec)).isoformat()
                    if ttl_sec
                    else None
                )
                pause_cmd = AgentCommand(
                    id=uid(),
                    action_id=pause_action_id,
                    node_id=node_id,
                    tool_name="skill_plan_pause",
                    arguments_json={
                        "job_id": pause_jid,
                        "reason": preempt["reason"],
                        "urgent_job_id": preempt["urgent_job_id"],
                    },
                    media_refs_json=[],
                    lane=lane,
                    priority=prio,
                    expires_at=expires_at,
                    requires_rate_limit=req_rl,
                    status="queued",
                    created_at=ts,
                    updated_at=ts,
                )
                db.add(pause_cmd)
                pause_command_id = pause_cmd.id
                pp["preempt_pause_requested"] = True
                pp["preempt_pause_reason"] = f"已礼让紧急发布任务（{preempt['urgent_job_id']}），等待当前分片完成后暂停"
                pp["detail"] = pp["preempt_pause_reason"]
                pause_row.payload = pp
                flag_modified(pause_row, "payload")
                pause_row.updated_at = ts
                dirty = True
                relay_bus = getattr(app.state, "relay_bus", None) if app is not None else None
                if relay_bus is not None:
                    relay_bus.notify_command(node_id, lane=lane)

    if dirty:
        db.commit()

    return {
        "evaluated": True,
        "node_id": node_id,
        "pause_command_id": pause_command_id,
        **sim,
    }
