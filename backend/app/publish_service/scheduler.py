"""Three-stage scheduled publish loop (async callback catchup -> offline wakeup -> prepublish -> publish -> reconcile)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging

from sqlalchemy import select

logger = logging.getLogger(__name__)

from ..db import ExecutorNode, PlatformAccount, PublishAttempt, PublishTarget, Record
from ..operations.service import VcatOperationsService, _record_publish_event


def _mark_missed(db, att: PublishAttempt, target: PublishTarget, *, message: str, current_utc: str, stage: str) -> None:
    att.state = "MISSED"
    att.error_class = "CATCHUP_EXPIRED"
    att.error_message = message
    att.updated_at = current_utc
    target.status = "MISSED"
    target.last_error_stage = stage
    _record_publish_event(
        db,
        target=target,
        attempt_id=att.id,
        event_type="EXPIRED",
        status_after="failed",
        actor="system:publish-service",
        created_at=current_utc,
        detail={"stage": stage, "error_message": message},
    )


def run_once(app, *, now_dt: datetime | None = None) -> bool:
    Session = app.state.Session
    current_dt = now_dt or datetime.now(timezone.utc)
    current_utc = current_dt.isoformat()
    (app.state.data_dir / "publish-worker-heartbeat").write_text(current_utc)
    service = getattr(app.state, "ops_service", None) or VcatOperationsService(app)
    worked = False

    # 0a. Crash-safe catchup: finalize any SUBMITTING attempts whose AgentCommand already completed
    if service.reconcile_finished_submitting_commands(now_dt=current_dt) > 0:
        worked = True

    execute_ids: list[str] = []
    prepublish_ids: list[str] = []
    promote_items: list[tuple[str, dict | None]] = []
    resume_draft_pub_ids: list[str] = []

    with Session() as db:
        db.connection().exec_driver_sql("BEGIN IMMEDIATE")
        settings = db.get(Record, "system-settings")
        ex = settings.payload.get("executor", {}) if settings else {}
        catchup_minutes = int(ex.get("catchup_minutes", 30))
        catchup_cutoff = (current_dt - timedelta(minutes=catchup_minutes)).isoformat()

        # 0b. Recover expired SUBMITTING leases -> UNKNOWN (never auto-retry)
        for att in db.scalars(select(PublishAttempt).where(PublishAttempt.state == "SUBMITTING")):
            if att.lease_until and att.lease_until < current_utc:
                att.state = "UNKNOWN"
                att.error_class = "LEASE_TIMEOUT"
                att.error_message = "发布执行租约超时，结果未知，请先核对任务列表"
                att.verification_status = "verifying"
                att.verification_detail = "提交租约超时，系统将自动反查本机发布端任务列表确认结果"
                att.updated_at = current_utc
                target = db.get(PublishTarget, att.target_id)
                if target:
                    target.status = "UNKNOWN"
                worked = True

        # 0b.5. Expire WAITING_MEDIA attempts whose planned_at exceeded the catchup window (e.g. 30 min)
        for att in db.scalars(
            select(PublishAttempt)
            .where(PublishAttempt.state == "WAITING_MEDIA")
            .order_by(PublishAttempt.updated_at)
        ):
            target = db.get(PublishTarget, att.target_id)
            if not target:
                continue
            snap = target.approved_snapshot_json if isinstance(target.approved_snapshot_json, dict) else {}
            binding = snap.get("pending_media_binding") if isinstance(snap.get("pending_media_binding"), dict) else {}
            if binding.get("immediate_on_ready"):
                continue
            if target.planned_at_utc and target.planned_at_utc < catchup_cutoff:
                _mark_missed(
                    db,
                    att,
                    target,
                    message=f"已超过计划发布时间 {catchup_minutes} 分钟追发窗口，正式成品仍未渲染完成，请重新排期",
                    current_utc=current_utc,
                    stage="waiting_media",
                )
                sched = db.get(Record, target.schedule_id)
                if sched:
                    sp = dict(sched.payload or {})
                    sp["status"] = "missed"
                    sched.payload = sp
                    sched.updated_at = current_utc
                worked = True

        # 1. Process retryable prepublish draft failures inside [T-lead, planned_at]
        for att in db.scalars(
            select(PublishAttempt)
            .where(PublishAttempt.state == "RETRYABLE_FAILED")
            .order_by(PublishAttempt.updated_at)
        ):
            if att.error_class == "LOCAL_FILE_MISSING":
                continue
            target = db.get(PublishTarget, att.target_id)
            if not target:
                continue
            if (
                (target.schedule_mode or "auto_publish") != "auto_publish"
                or target.execution_mode != "publish"
                or target.last_error_stage != "draft"
                or not target.next_draft_retry_at_utc
            ):
                continue
            if current_utc >= target.planned_at_utc:
                att.state = "REJECTED"
                att.error_message = att.error_message or "已到达计划发布时间，停止草稿自动重试"
                att.updated_at = current_utc
                target.status = "REJECTED"
                target.next_draft_retry_at_utc = None
                _record_publish_event(
                    db,
                    target=target,
                    attempt_id=att.id,
                    event_type="DRAFT_FAILED",
                    status_after="failed",
                    actor="system:publish-service",
                    created_at=current_utc,
                    detail={"error_message": att.error_message, "reason": "window_exhausted"},
                )
                worked = True
                continue
            if target.next_draft_retry_at_utc <= current_utc:
                att.attempt_no += 1
                att.state = "QUEUED"
                att.error_class = None
                att.error_message = None
                att.updated_at = current_utc
                target.status = "QUEUED"
                target.next_draft_retry_at_utc = None
                prepublish_ids.append(att.id)
                worked = True

        # 1.5. Auto-wakeup WAITING_CLIENT_ONLINE attempts once the operator's local agent is back online
        waiting_atts = list(
            db.scalars(
                select(PublishAttempt)
                .where(PublishAttempt.state == "WAITING_CLIENT_ONLINE")
                .order_by(PublishAttempt.updated_at)
            )
        )
        for att in waiting_atts:
            if att.error_class in ("ACCOUNT_DISABLED", "LOCAL_FILE_MISSING"):
                continue
            target = db.get(PublishTarget, att.target_id)
            if not target:
                continue
            acc = db.get(PlatformAccount, target.account_id)
            if not acc or not acc.active or (acc.account_status or "active") != "active":
                continue
            node = service.resolve_background_node_for_target(db, acc, target)
            if not node or not service.router.is_node_ready(node):
                continue
            att.node_id = node.id
            att.node_name_snapshot = node.name

            mode = target.schedule_mode or ("immediate_draft" if target.execution_mode == "draft" else "auto_publish")
            is_publish_draft = bool(att.idempotency_key.startswith("publish-draft:") and (att.vendor_draft_id or target.vcat_draft_id))
            is_draft_stage = (not is_publish_draft) and (
                target.last_error_stage == "draft"
                or target.execution_mode == "draft"
                or (mode == "auto_publish" and not (att.vendor_draft_id or target.vcat_draft_id))
            )

            if is_draft_stage:
                if mode == "auto_publish" and target.execution_mode == "publish":
                    if target.planned_at_utc < catchup_cutoff:
                        _mark_missed(
                            db,
                            att,
                            target,
                            message=f"执行端重新上线时已超过 {catchup_minutes} 分钟追发窗口，请重新安排排期",
                            current_utc=current_utc,
                            stage="draft",
                        )
                        worked = True
                        continue
                    att.attempt_no += 1
                    att.state = "QUEUED"
                    att.error_class = None
                    att.error_message = None
                    att.updated_at = current_utc
                    target.status = "QUEUED"
                    target.last_error_stage = None
                    prepublish_ids.append(att.id)
                    worked = True
                else:
                    if mode == "scheduled_draft" and target.planned_at_utc < catchup_cutoff:
                        _mark_missed(
                            db,
                            att,
                            target,
                            message=f"执行端重新上线时已超过 {catchup_minutes} 分钟追发窗口，请重新安排排期",
                            current_utc=current_utc,
                            stage="draft",
                        )
                        worked = True
                        continue
                    att.attempt_no += 1
                    att.state = "QUEUED"
                    att.error_class = None
                    att.error_message = None
                    att.updated_at = current_utc
                    target.status = "QUEUED"
                    target.last_error_stage = None
                    execute_ids.append(att.id)
                    worked = True
            elif is_publish_draft:
                if target.planned_at_utc < catchup_cutoff:
                    _mark_missed(
                        db,
                        att,
                        target,
                        message=f"执行端重新上线时已超过 {catchup_minutes} 分钟追发窗口，请重新安排排期",
                        current_utc=current_utc,
                        stage="publish",
                    )
                    worked = True
                    continue
                if target.planned_at_utc <= current_utc:
                    att.attempt_no += 1
                    att.state = "QUEUED"
                    att.error_class = None
                    att.error_message = None
                    att.updated_at = current_utc
                    target.status = "QUEUED"
                    target.last_error_stage = None
                    resume_draft_pub_ids.append(att.id)
                    worked = True
            else:
                if target.schedule_owner == "platform":
                    if target.planned_at_utc <= current_utc:
                        _mark_missed(
                            db,
                            att,
                            target,
                            message="执行端重新上线时平台定时已过期，请重新安排排期",
                            current_utc=current_utc,
                            stage="publish",
                        )
                        worked = True
                        continue
                    att.attempt_no += 1
                    att.state = "QUEUED"
                    att.error_class = None
                    att.error_message = None
                    att.updated_at = current_utc
                    target.status = "QUEUED"
                    target.last_error_stage = None
                    execute_ids.append(att.id)
                    worked = True
                else:
                    if target.planned_at_utc < catchup_cutoff:
                        _mark_missed(
                            db,
                            att,
                            target,
                            message=f"执行端重新上线时已超过 {catchup_minutes} 分钟追发窗口，请重新安排排期",
                            current_utc=current_utc,
                            stage="publish",
                        )
                        worked = True
                        continue
                    if target.planned_at_utc <= current_utc:
                        att.attempt_no += 1
                        att.state = "QUEUED"
                        att.error_class = None
                        att.error_message = None
                        att.updated_at = current_utc
                        target.status = "QUEUED"
                        target.last_error_stage = None
                        execute_ids.append(att.id)
                        worked = True

        # 2. Pick QUEUED attempts across modes
        for att in db.scalars(select(PublishAttempt).where(PublishAttempt.state == "QUEUED").order_by(PublishAttempt.created_at)):
            if att.id in execute_ids or att.id in prepublish_ids or att.id in resume_draft_pub_ids:
                continue
            target = db.get(PublishTarget, att.target_id)
            if not target:
                continue
            mode = target.schedule_mode or ("immediate_draft" if target.execution_mode == "draft" else "auto_publish")

            if mode == "scheduled_draft":
                if target.planned_at_utc > current_utc:
                    continue
                if target.planned_at_utc < catchup_cutoff:
                    _mark_missed(
                        db,
                        att,
                        target,
                        message=f"超过 {catchup_minutes} 分钟追发窗口，请重新安排排期",
                        current_utc=current_utc,
                        stage="draft",
                    )
                    worked = True
                    continue
                execute_ids.append(att.id)
                continue

            if target.execution_mode == "draft":
                execute_ids.append(att.id)
                continue

            if target.schedule_owner == "platform":
                if target.planned_at_utc <= current_utc:
                    _mark_missed(
                        db,
                        att,
                        target,
                        message="平台定时提交已超过计划时间，请重新安排排期",
                        current_utc=current_utc,
                        stage="publish",
                    )
                    worked = True
                    continue
                execute_ids.append(att.id)
                continue

            # execution_mode == "publish" and schedule_owner == "server"
            if target.planned_at_utc < catchup_cutoff:
                _mark_missed(
                    db,
                    att,
                    target,
                    message=f"超过 {catchup_minutes} 分钟追发窗口，请重新安排排期",
                    current_utc=current_utc,
                    stage="publish",
                )
                worked = True
                continue

            if mode == "auto_publish" and target.prepublish_at_utc:
                if target.prepublish_at_utc <= current_utc:
                    prepublish_ids.append(att.id)
                continue

            # Legacy rows without prepublish_at_utc wait directly until planned_at_utc
            if target.planned_at_utc <= current_utc:
                execute_ids.append(att.id)

        # 3. Promote due DRAFT_PUSHED attempts into formal publish via vcat_publish_draft
        for att in db.scalars(
            select(PublishAttempt)
            .where(PublishAttempt.state == "DRAFT_PUSHED")
            .order_by(PublishAttempt.created_at)
        ):
            target = db.get(PublishTarget, att.target_id)
            if not target or target.platform == "GongZhongHao":
                continue
            if (
                (target.schedule_mode or "auto_publish") != "auto_publish"
                or target.execution_mode != "publish"
                or target.schedule_owner != "server"
            ):
                continue
            if not (target.prepublish_at_utc or target.vcat_draft_id):
                continue
            if not (att.vendor_draft_id or target.vcat_draft_id):
                continue
            promo_key = f"publish-draft:{att.id}"
            if db.scalar(select(PublishAttempt.id).where(PublishAttempt.idempotency_key == promo_key)):
                continue
            if target.planned_at_utc > current_utc:
                continue
            if target.planned_at_utc < catchup_cutoff:
                _mark_missed(
                    db,
                    att,
                    target,
                    message=f"超过 {catchup_minutes} 分钟追发窗口，请重新安排排期",
                    current_utc=current_utc,
                    stage="publish",
                )
                worked = True
                continue
            opts = (target.approved_snapshot_json or {}).get("platform_options") or None
            promote_items.append((att.id, opts))

        db.commit()

    for att_id in execute_ids:
        try:
            service.execute_attempt(att_id, actor=None)
            worked = True
        except Exception:
            logger.exception("Scheduled execute_attempt failed for attempt %s", att_id)

    for att_id in prepublish_ids:
        try:
            service.execute_prepublish_draft(att_id, actor=None, now_dt=current_dt)
            worked = True
        except Exception:
            logger.exception("Scheduled execute_prepublish_draft failed for attempt %s", att_id)

    for att_id in resume_draft_pub_ids:
        try:
            service.execute_publish_draft_attempt(att_id, actor=None, now_dt=current_dt)
            worked = True
        except Exception:
            logger.exception("Scheduled execute_publish_draft_attempt failed for attempt %s", att_id)

    for att_id, opts in promote_items:
        try:
            service.publish_draft(
                None,
                att_id,
                confirm=True,
                schedule_owner="server",
                platform_options=opts,
                now_dt=current_dt,
            )
            worked = True
        except Exception:
            logger.exception("Scheduled publish_draft promotion failed for attempt %s", att_id)

    try:
        rec = service.reconcile_active_attempts(actor=None, min_interval_sec=5.0, limit=15)
        if rec.get("reconciled", 0) > 0:
            worked = True
    except Exception:
        logger.exception("Scheduled reconcile_active_attempts failed")

    try:
        if service.precheck_upcoming_targets(now_dt=current_dt) > 0:
            worked = True
    except Exception:
        logger.exception("Scheduled precheck_upcoming_targets failed")

    try:
        if service.probe_idle_accounts(now_dt=current_dt) > 0:
            worked = True
    except Exception:
        logger.exception("Scheduled probe_idle_accounts failed")

    return worked
