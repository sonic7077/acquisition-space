"""Unified pre-publish lifecycle (`WAITING_MEDIA` / `BLOCKED_MEDIA_FAILED`) on top of the
single formal `publish_service` (`schedules` + `PublishTarget` + `PublishAttempt`).

Allows operators to configure publishing for a formal export while it is still rendering
(defaulting to draft box `mode="draft"`, opt-in `mode="publish"` for auto-publish), syncs
the earliest deadline into Phase 3's deadline scheduler, runs an automated quality gate
before activating the publish target, and enforces the 30-minute catchup window.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
import mimetypes
from pathlib import Path
import shutil
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified

from ..db import (
    AgentCommand,
    PlatformAccount,
    PublishAttempt,
    PublishEvent,
    PublishTarget,
    Record,
    User,
    now,
    uid,
)
from ..operations.service import PLATFORM_CODE_MAP, _record_publish_event
from ..permissions import has_feature
from .deadline_scheduler import (
    evaluate_and_apply_node_deadline_schedule,
    parse_iso_utc,
)

LOG = logging.getLogger("acquisition.local_workshop.pre_publish")

JOB_KIND = "workshop_jobs"
TREE_NODE_KIND = "draft_media_tree_nodes"
DEFAULT_CATCHUP_MINUTES = 30
IMMEDIATE_TIMEOUT_HOURS = 6


def _get_catchup_minutes(db) -> int:
    settings = db.get(Record, "system-settings")
    ex = (settings.payload or {}).get("executor", {}) if settings else {}
    return max(5, int(ex.get("catchup_minutes", DEFAULT_CATCHUP_MINUTES) or DEFAULT_CATCHUP_MINUTES))


def _sync_job_earliest_deadline(app, db, *, job_id: str, node_id: str | None = None) -> str | None:
    """Recompute the earliest active publish deadline across all WAITING_MEDIA targets bound to `job_id`."""
    if not job_id:
        return None
    jrow = db.get(Record, job_id)
    if not jrow or jrow.kind != JOB_KIND:
        return None
    targets = db.scalars(
        select(PublishTarget).where(PublishTarget.status.in_(("WAITING_MEDIA", "QUEUED")))
    ).all()
    deadlines: list[datetime] = []
    for t in targets:
        snap = t.approved_snapshot_json if isinstance(t.approved_snapshot_json, dict) else {}
        binding = snap.get("pending_media_binding") if isinstance(snap.get("pending_media_binding"), dict) else {}
        if str(binding.get("job_id") or "") != job_id:
            continue
        dt = parse_iso_utc(t.prepublish_at_utc or t.planned_at_utc)
        if dt is not None:
            deadlines.append(dt)

    earliest_iso = min(deadlines).isoformat() if deadlines else None
    jp = dict(jrow.payload or {})
    if jp.get("publish_deadline_at") != earliest_iso:
        jp["publish_deadline_at"] = earliest_iso
        jrow.payload = jp
        flag_modified(jrow, "payload")
        jrow.updated_at = now()
        db.commit()

    eff_node_id = str(node_id or jp.get("node_id") or "")
    if eff_node_id:
        try:
            evaluate_and_apply_node_deadline_schedule(app, db, eff_node_id)
        except Exception:
            LOG.debug("重算截止时间调度跳过: node_id=%s", eff_node_id, exc_info=True)
    return earliest_iso


def quality_check_export_outputs(
    outputs: list[dict[str, Any]],
    *,
    expected_duration_sec: float | None = None,
    expect_video: bool = False,
) -> dict[str, Any]:
    """Automated quality gate preventing blind publishing of broken/empty/truncated outputs."""
    issues: list[str] = []
    if not outputs:
        return {"ok": False, "issues": ["正式成品产物为空"]}
    has_video = False
    for out in outputs:
        if not isinstance(out, dict):
            continue
        size_bytes = int(out.get("size_bytes") or 0)
        if size_bytes <= 0:
            issues.append(f"成品文件为空 ({out.get('filename') or 'unknown'})")
        mod = str(out.get("modality") or "")
        if mod == "video":
            has_video = True
            dur = out.get("duration_sec")
            if dur is not None and expected_duration_sec and expected_duration_sec > 2.0:
                diff = abs(float(dur) - float(expected_duration_sec))
                if diff > max(2.5, float(expected_duration_sec) * 0.2):
                    issues.append(
                        f"成片时长异常（实测 {float(dur):.1f}s vs 预期 {float(expected_duration_sec):.1f}s）"
                    )
            if out.get("has_audio") is False:
                issues.append("成片缺少有效音轨")
            if out.get("blank_frame_detected") is True:
                issues.append("成片抽帧检测到异常纯黑屏")
    if expect_video and not has_video:
        issues.append("缺少正式视频输出文件")
    return {"ok": len(issues) == 0, "issues": issues}


def create_waiting_media_publish(
    app,
    db,
    user: User,
    *,
    draft: Record,
    tree_node_row: Record,
    export_entry: dict[str, Any],
    platform: str,
    account_id: str | None,
    planned_at: str | None,
    mode: str = "draft",
    schedule_mode: str | None = None,
    prepublish_lead_minutes: int | None = None,
    platform_options: dict[str, Any] | None = None,
    title: str = "",
    tags: list[str] | None = None,
    comment: str | None = None,
) -> dict[str, Any]:
    """Create a real `schedules` + `PublishTarget(WAITING_MEDIA)` + `PublishAttempt(WAITING_MEDIA)`
    bound to a formal export that is currently rendering (or queued/preparing).
    """
    if not (has_feature(db, user, "ops-tasks") or has_feature(db, user, "ops-calendar")):
        raise HTTPException(403, "当前角色没有配置发布任务的权限")

    clean_mode = "publish" if str(mode or "draft").strip().lower() == "publish" else "draft"
    if platform not in ("抖音", "视频号", "小红书", "哔哩哔哩", "公众号", "朋友圈"):
        raise HTTPException(422, f"不支持的发布平台: {platform}")
    if platform == "公众号":
        clean_mode = "draft"

    acc_obj: PlatformAccount | None = None
    acc_name = "朋友圈人工发布"
    if account_id:
        acc_obj = db.get(PlatformAccount, account_id)
        if not acc_obj or not acc_obj.active:
            raise HTTPException(404, "目标平台账号不存在或已停用")
        if PLATFORM_CODE_MAP.get(platform) and PLATFORM_CODE_MAP.get(platform) != acc_obj.platform:
            raise HTTPException(422, "所选发布账号与目标发布渠道不匹配")
        acc_name = acc_obj.nickname or acc_obj.id
    elif platform != "朋友圈":
        raise HTTPException(422, f"请选择「{platform}」发布账号")

    immediate = not bool((planned_at or "").strip())
    if immediate:
        planned_utc_dt = datetime.now(timezone.utc)
        eff_schedule_mode = "immediate_draft" if clean_mode == "draft" else "auto_publish"
    else:
        parsed_dt = parse_iso_utc(planned_at)
        if parsed_dt is None:
            raise HTTPException(422, "发布时间格式无效，请包含有效时间与时区")
        planned_utc_dt = parsed_dt
        eff_schedule_mode = schedule_mode or ("scheduled_draft" if clean_mode == "draft" else "auto_publish")

    lead_min = max(0, min(1440, int(prepublish_lead_minutes if prepublish_lead_minutes is not None else 120)))
    prepublish_dt = (
        planned_utc_dt - timedelta(minutes=lead_min)
        if (clean_mode == "publish" and not immediate)
        else planned_utc_dt
    )

    dp = draft.payload or {}
    draft_ver = int(dp.get("version") or 1)
    tp = dict(tree_node_row.payload or {})
    mod = str(tp.get("modality") or "video")
    content_type = "wechat_draft" if platform == "公众号" else ("video" if mod == "video" else "pics")
    require_server_upload = platform == "公众号"

    ts = now()
    sched_id = uid()
    target_id = uid()
    attempt_id = uid()
    export_id = str(export_entry.get("export_id") or "")
    job_id = str(export_entry.get("job_id") or "")

    binding = {
        "tree_node_id": tree_node_row.id,
        "export_id": export_id,
        "job_id": job_id,
        "preset_id": str(export_entry.get("preset_id") or ""),
        "preset_label": str(export_entry.get("preset_label") or ""),
        "require_server_upload": require_server_upload,
        "immediate_on_ready": immediate,
        "expected_duration_sec": float(((tp.get("timeline_bundle") or {}).get("duration_sec")) or 0.0) or None,
        "draft_version_snapshot": draft_ver,
    }

    snapshot = {
        "draft_id": draft.id,
        "draft_version": draft_ver,
        "title": (title or dp.get("title") or "未命名发布").strip()[:120],
        "body": str(dp.get("publish_copy") or dp.get("body") or ""),
        "platform": platform,
        "content_type": content_type,
        "platform_options": dict(platform_options or {}),
        "tags": list(tags or []),
        "comment": comment or "",
        "pending_media_binding": binding,
    }
    snap_hash = hashlib.sha256(
        json.dumps(snapshot, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()

    sched_payload = {
        "draft_id": draft.id,
        "version": draft_ver,
        "platform": platform,
        "account_id": account_id or "",
        "account": acc_name,
        "planned_at": planned_utc_dt.isoformat(),
        "execution_mode": clean_mode,
        "schedule_mode": eff_schedule_mode,
        "prepublish_lead_minutes": lead_min,
        "schedule_owner": "server",
        "content_type": content_type,
        "status": "waiting_media",
        "publish_task_id": target_id,
        "pending_media_binding": binding,
        "snapshot": snapshot,
        "created_by": user.id,
    }
    db.add(
        Record(
            id=sched_id,
            kind="schedules",
            ip_id=draft.ip_id,
            owner_id=user.id,
            payload=sched_payload,
            created_at=ts,
            updated_at=ts,
        )
    )

    target = PublishTarget(
        id=target_id,
        schedule_id=sched_id,
        ip_id=draft.ip_id,
        draft_id=draft.id,
        draft_version=draft_ver,
        account_id=account_id or "",
        platform=PLATFORM_CODE_MAP.get(platform, platform),
        content_type=content_type,
        schedule_owner="server",
        approved_snapshot_json=snapshot,
        snapshot_hash=snap_hash,
        planned_at_utc=planned_utc_dt.isoformat(),
        execution_mode=clean_mode,
        schedule_mode=eff_schedule_mode,
        prepublish_lead_minutes=lead_min,
        prepublish_at_utc=prepublish_dt.isoformat(),
        status="WAITING_MEDIA",
        created_by=user.id,
        created_at=ts,
        updated_at=ts,
    )
    db.add(target)

    attempt = PublishAttempt(
        id=attempt_id,
        target_id=target_id,
        attempt_no=1,
        idempotency_key=f"prepub:{target_id}:{export_id}",
        state="WAITING_MEDIA",
        node_id=str(export_entry.get("agent_node_id") or tp.get("agent_node_id") or "") or None,
        verification_status="pending",
        verification_detail="等待正式成品渲染与质检完成后自动入队",
        created_at=ts,
        updated_at=ts,
    )
    db.add(attempt)

    _record_publish_event(
        db,
        target=target,
        attempt_id=attempt_id,
        event_type="WAITING_MEDIA_CREATED",
        status_after="waiting_media",
        actor=user.id,
        created_at=ts,
        detail={
            "export_id": export_id,
            "job_id": job_id,
            "mode": clean_mode,
            "require_server_upload": require_server_upload,
        },
    )

    # Flag WeChat server upload requirement onto queued workshop job / AgentCommand
    if require_server_upload and job_id:
        jrow = db.get(Record, job_id)
        if jrow and jrow.kind == JOB_KIND:
            jp = dict(jrow.payload or {})
            jp["require_server_upload"] = True
            jrow.payload = jp
            flag_modified(jrow, "payload")
            jrow.updated_at = ts
            act_id = str(jp.get("action_id") or "")
            if act_id:
                cmd = db.scalar(
                    select(AgentCommand).where(
                        AgentCommand.action_id == act_id,
                        AgentCommand.status == "queued",
                    )
                )
                if cmd and isinstance(cmd.arguments_json, dict):
                    args_mut = dict(cmd.arguments_json)
                    args_mut["require_server_upload"] = True
                    cmd.arguments_json = args_mut
                    flag_modified(cmd, "arguments_json")
                    cmd.updated_at = ts

    # Attach summary entry onto the export inside the media tree node
    summary_item = {
        "schedule_id": sched_id,
        "target_id": target_id,
        "attempt_id": attempt_id,
        "platform": platform,
        "account_id": account_id or "",
        "account_name": acc_name,
        "mode": clean_mode,
        "schedule_mode": eff_schedule_mode,
        "planned_at": planned_utc_dt.isoformat(),
        "immediate_on_ready": immediate,
        "require_server_upload": require_server_upload,
        "status": "WAITING_MEDIA",
        "created_at": ts,
    }
    pre_list = list(export_entry.get("pre_publish_targets") or [])
    pre_list.append(summary_item)
    export_entry["pre_publish_targets"] = pre_list
    if require_server_upload:
        export_entry["require_server_upload"] = True

    exports = list(tp.get("final_exports") or [])
    for idx, ex in enumerate(exports):
        if str(ex.get("export_id") or "") == export_id:
            exports[idx] = export_entry
            break
    tp["final_exports"] = exports
    tp["updated_at"] = ts
    tree_node_row.payload = tp
    flag_modified(tree_node_row, "payload")
    tree_node_row.updated_at = ts
    db.commit()

    # Immediately sync publish deadline into Phase 3 deadline scheduler!
    if job_id:
        _sync_job_earliest_deadline(
            app,
            db,
            job_id=job_id,
            node_id=str(export_entry.get("agent_node_id") or tp.get("agent_node_id") or ""),
        )

    return summary_item


def update_waiting_media_publish(
    app,
    db,
    user: User,
    *,
    tree_node_row: Record,
    export_id: str,
    target_id: str,
    planned_at: str | None = None,
    mode: str | None = None,
    account_id: str | None = None,
    cancel: bool = False,
) -> dict[str, Any]:
    """Modify or cancel a WAITING_MEDIA / BLOCKED_MEDIA_FAILED pre-publish target before publication."""
    target = db.get(PublishTarget, target_id)
    if not target:
        raise HTTPException(404, "预配置发布任务不存在")
    if target.status not in ("WAITING_MEDIA", "BLOCKED_MEDIA_FAILED"):
        raise HTTPException(409, f"当前发布任务状态为 {target.status}，无法在此处修改")

    att = db.scalar(
        select(PublishAttempt)
        .where(PublishAttempt.target_id == target_id)
        .order_by(PublishAttempt.created_at.desc())
    )
    sched = db.get(Record, target.schedule_id)
    ts = now()

    if cancel:
        target.status = "CANCELLED"
        target.updated_at = ts
        if att:
            att.state = "CANCELLED"
            att.updated_at = ts
        if sched:
            sp = dict(sched.payload or {})
            sp["status"] = "cancelled"
            sched.payload = sp
            flag_modified(sched, "payload")
            sched.updated_at = ts
        _record_publish_event(
            db,
            target=target,
            attempt_id=att.id if att else None,
            event_type="CANCELLED",
            status_after="cancelled",
            actor=user.id,
            created_at=ts,
            detail={"reason": "user_cancelled_pre_publish"},
        )
    else:
        if mode in ("draft", "publish"):
            eff_mode = "draft" if target.platform == "GongZhongHao" else mode
            target.execution_mode = eff_mode
            target.schedule_mode = "scheduled_draft" if eff_mode == "draft" else "auto_publish"
            if sched:
                sp = dict(sched.payload or {})
                sp["execution_mode"] = eff_mode
                sp["schedule_mode"] = target.schedule_mode
                sched.payload = sp
                flag_modified(sched, "payload")
        if planned_at:
            pdt = parse_iso_utc(planned_at)
            if pdt is None:
                raise HTTPException(422, "发布时间格式无效")
            target.planned_at_utc = pdt.isoformat()
            lead = int(target.prepublish_lead_minutes or 120)
            target.prepublish_at_utc = (
                (pdt - timedelta(minutes=lead)).isoformat()
                if target.execution_mode == "publish"
                else pdt.isoformat()
            )
            if sched:
                sp = dict(sched.payload or {})
                sp["planned_at"] = pdt.isoformat()
                sched.payload = sp
                flag_modified(sched, "payload")
        if account_id:
            acc = db.get(PlatformAccount, account_id)
            if not acc or not acc.active:
                raise HTTPException(404, "目标平台账号不存在")
            target.account_id = account_id
            if sched:
                sp = dict(sched.payload or {})
                sp["account_id"] = account_id
                sp["account"] = acc.nickname or acc.id
                sched.payload = sp
                flag_modified(sched, "payload")
        target.updated_at = ts

    # Mirror updated status/fields into media tree export summary
    tp = dict(tree_node_row.payload or {})
    exports = list(tp.get("final_exports") or [])
    job_id = ""
    updated_summary: dict[str, Any] = {"target_id": target_id, "status": target.status}
    for exp in exports:
        if str(exp.get("export_id") or "") == export_id:
            job_id = str(exp.get("job_id") or "")
            for item in exp.get("pre_publish_targets") or []:
                if str(item.get("target_id") or "") == target_id:
                    item["status"] = target.status
                    item["mode"] = target.execution_mode
                    item["planned_at"] = target.planned_at_utc
                    if account_id:
                        item["account_id"] = account_id
                    updated_summary = dict(item)
                    break
    tp["final_exports"] = exports
    tp["updated_at"] = ts
    tree_node_row.payload = tp
    flag_modified(tree_node_row, "payload")
    tree_node_row.updated_at = ts
    db.commit()

    if job_id:
        _sync_job_earliest_deadline(app, db, job_id=job_id)

    return updated_summary


def _attach_export_outputs_to_assets(
    app,
    db,
    *,
    draft: Record,
    owner_id: str,
    tree_node_id: str,
    tree_payload: dict[str, Any],
    export_entry: dict[str, Any],
) -> list[dict[str, Any]]:
    """Register formal export outputs into `assets` table (idempotent if already attached)."""
    existing_ids = list(export_entry.get("attached_asset_ids") or [])
    if existing_ids:
        existing_recs = []
        for aid in existing_ids:
            ar = db.get(Record, aid)
            if ar and ar.kind == "assets":
                existing_recs.append({"id": ar.id, **(ar.payload or {})})
        if existing_recs:
            return existing_recs

    outputs = list(export_entry.get("outputs") or [])
    if not outputs:
        return []
    dp = draft.payload or {}
    cur_ver = int(dp.get("version") or 1)
    mod = str(tree_payload.get("modality") or "card")
    ts = now()
    assets_dir = Path(app.state.data_dir) / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    tree_root = Path(app.state.data_dir) / "media-studio-tree"
    storage_mgr = getattr(app.state, "storage", None)

    attached_ids: list[str] = []
    attached_records: list[dict[str, Any]] = []
    for idx, out in enumerate(outputs):
        out_mod = str(out.get("modality") or ("video" if mod == "video" else "image"))
        out_role = str(out.get("role") or ("video" if out_mod == "video" else "image"))
        asset_type = "video" if out_mod == "video" else (out_role if out_role in ("cover", "cover2") else "image")
        asset_id = uid()
        filename = Path(str(out.get("filename") or f"{asset_id}.bin")).name
        if out.get("storage_mode") == "local_path" and out.get("local_path"):
            asset_payload: dict[str, Any] = {
                "draft_id": draft.id,
                "draft_version": cur_ver,
                "type": asset_type,
                "filename": filename,
                "bytes": int(out.get("size_bytes") or 0),
                "storage_mode": "local_path",
                "local_path": str(out["local_path"]),
                "local_asset_id": str(out.get("local_asset_id") or ""),
                "owner_node_id": str(export_entry.get("agent_node_id") or tree_payload.get("agent_node_id") or ""),
                "source": "unified_media_studio",
                "tree_node_id": tree_node_id,
                "export_id": str(export_entry.get("export_id") or ""),
                "preset_id": str(export_entry.get("preset_id") or ""),
                "sort_order": idx if asset_type == "image" else 0,
            }
        else:
            rel = str(out.get("server_rel_path") or "")
            src_file = (tree_root / rel).resolve()
            if not src_file.is_file() or not str(src_file).startswith(str(tree_root.resolve())):
                continue
            ext = src_file.suffix.lower() or (".mp4" if asset_type == "video" else ".png")
            stored_name = f"{asset_id}{ext}"
            local_target = assets_dir / stored_name
            ct = mimetypes.guess_type(filename)[0] or ("video/mp4" if asset_type == "video" else "image/png")
            storage_meta: dict[str, Any] = {}
            if storage_mgr is not None:
                storage_meta = storage_mgr.save_file(
                    f"assets/{stored_name}",
                    src_file,
                    local_target=local_target,
                    content_type=ct,
                    db=db,
                )
            else:
                shutil.copy2(src_file, local_target)
            asset_payload = {
                "draft_id": draft.id,
                "draft_version": cur_ver,
                "type": asset_type,
                "filename": filename,
                "stored_name": stored_name,
                "bytes": src_file.stat().st_size,
                "storage_mode": "server",
                "source": "unified_media_studio",
                "tree_node_id": tree_node_id,
                "export_id": str(export_entry.get("export_id") or ""),
                "preset_id": str(export_entry.get("preset_id") or ""),
                "sort_order": idx if asset_type == "image" else 0,
                **storage_meta,
            }
        db.add(
            Record(
                id=asset_id,
                kind="assets",
                ip_id=draft.ip_id,
                owner_id=owner_id,
                payload=asset_payload,
                created_at=ts,
                updated_at=ts,
            )
        )
        attached_ids.append(asset_id)
        attached_records.append({"id": asset_id, **asset_payload})

    export_entry["attached_asset_ids"] = attached_ids
    return attached_records


def settle_waiting_media_publishes(
    app,
    db,
    *,
    tree_node_row: Record,
    export_entry: dict[str, Any],
    export_status: str,
    error_message: str | None = None,
    now_dt: datetime | None = None,
) -> list[dict[str, Any]]:
    """Activate, block, or expire all WAITING_MEDIA PublishTargets bound to a settled formal export."""
    pre_items = list(export_entry.get("pre_publish_targets") or [])
    if not pre_items:
        return []

    ref_now = now_dt or datetime.now(timezone.utc)
    ts = ref_now.isoformat()
    tp = dict(tree_node_row.payload or {})
    draft = db.get(Record, str(tp.get("draft_id") or ""))
    catchup_min = _get_catchup_minutes(db)
    catchup_cutoff = ref_now - timedelta(minutes=catchup_min)
    results: list[dict[str, Any]] = []

    qc_result = {"ok": False, "issues": [error_message or "正式成品生成失败"]}
    attached_assets: list[dict[str, Any]] = []
    if export_status == "succeeded":
        expected_dur = float(((tp.get("timeline_bundle") or {}).get("duration_sec")) or 0.0) or None
        qc_result = quality_check_export_outputs(
            list(export_entry.get("outputs") or []),
            expected_duration_sec=expected_dur,
            expect_video=(str(tp.get("modality") or "") == "video"),
        )
        export_entry["quality_check"] = qc_result
        if qc_result["ok"] and draft is not None:
            attached_assets = _attach_export_outputs_to_assets(
                app,
                db,
                draft=draft,
                owner_id=tree_node_row.owner_id or draft.owner_id or "",
                tree_node_id=tree_node_row.id,
                tree_payload=tp,
                export_entry=export_entry,
            )

    for item in pre_items:
        tid = str(item.get("target_id") or "")
        if not tid:
            continue
        target = db.get(PublishTarget, tid)
        if not target or target.status != "WAITING_MEDIA":
            continue
        att = db.scalar(
            select(PublishAttempt)
            .where(PublishAttempt.target_id == tid)
            .order_by(PublishAttempt.created_at.desc())
        )
        sched = db.get(Record, target.schedule_id)

        if export_status != "succeeded" or not qc_result["ok"]:
            reason = (
                f"自动质检未通过：{'；'.join(qc_result['issues'])}"
                if export_status == "succeeded"
                else f"正式成品未就绪：{error_message or export_status}"
            )
            target.status = "BLOCKED_MEDIA_FAILED"
            target.last_error_stage = "media_render"
            target.updated_at = ts
            if att:
                att.state = "BLOCKED_MEDIA_FAILED"
                att.error_class = "MEDIA_QUALITY_FAILED" if export_status == "succeeded" else "MEDIA_RENDER_FAILED"
                att.error_message = reason
                att.updated_at = ts
            if sched:
                sp = dict(sched.payload or {})
                sp["status"] = "blocked_media_failed"
                sp["blocked_reason"] = reason
                sched.payload = sp
                flag_modified(sched, "payload")
                sched.updated_at = ts
            _record_publish_event(
                db,
                target=target,
                attempt_id=att.id if att else None,
                event_type="BLOCKED_MEDIA_FAILED",
                status_after="blocked",
                actor="system:media-studio",
                created_at=ts,
                detail={"reason": reason, "export_id": export_entry.get("export_id")},
            )
            item["status"] = "BLOCKED_MEDIA_FAILED"
            item["blocked_reason"] = reason
            results.append({"target_id": tid, "status": "BLOCKED_MEDIA_FAILED", "reason": reason})
            continue

        # Enforce WeChat server-hosted asset constraint
        if target.platform == "GongZhongHao" and any(a.get("storage_mode") == "local_path" for a in attached_assets):
            reason = "公众号发布要求资产托管在服务端，当前成品为本机路径且尚未上传服务端，已拦截发布"
            target.status = "BLOCKED_MEDIA_FAILED"
            target.last_error_stage = "wechat_upload_required"
            target.updated_at = ts
            if att:
                att.state = "BLOCKED_MEDIA_FAILED"
                att.error_class = "WECHAT_LOCAL_PATH_FORBIDDEN"
                att.error_message = reason
                att.updated_at = ts
            item["status"] = "BLOCKED_MEDIA_FAILED"
            item["blocked_reason"] = reason
            results.append({"target_id": tid, "status": "BLOCKED_MEDIA_FAILED", "reason": reason})
            continue

        # Check 30-minute catchup window for scheduled publish
        snap = dict(target.approved_snapshot_json or {})
        binding = dict(snap.get("pending_media_binding") or {})
        immediate = bool(binding.get("immediate_on_ready"))
        planned_dt = parse_iso_utc(target.planned_at_utc)

        if not immediate and planned_dt is not None and planned_dt < catchup_cutoff:
            reason = f"成片就绪时已超过计划发布时间 {catchup_min} 分钟追发窗口，请重新排期"
            target.status = "MISSED"
            target.last_error_stage = "waiting_media"
            target.updated_at = ts
            if att:
                att.state = "MISSED"
                att.error_class = "CATCHUP_EXPIRED"
                att.error_message = reason
                att.updated_at = ts
            if sched:
                sp = dict(sched.payload or {})
                sp["status"] = "missed"
                sched.payload = sp
                flag_modified(sched, "payload")
                sched.updated_at = ts
            _record_publish_event(
                db,
                target=target,
                attempt_id=att.id if att else None,
                event_type="EXPIRED",
                status_after="failed",
                actor="system:media-studio",
                created_at=ts,
                detail={"reason": reason},
            )
            item["status"] = "MISSED"
            item["blocked_reason"] = reason
            results.append({"target_id": tid, "status": "MISSED", "reason": reason})
            continue

        # Immediate-on-ready timeout guard (> 6 hours downgrades auto-publish to draft for safety)
        created_dt = parse_iso_utc(target.created_at)
        if immediate and target.execution_mode == "publish" and created_dt is not None:
            if (ref_now - created_dt) > timedelta(hours=IMMEDIATE_TIMEOUT_HOURS):
                target.execution_mode = "draft"
                target.schedule_mode = "immediate_draft"
                item["mode"] = "draft"
                item["downgraded_reason"] = f"等待超过 {IMMEDIATE_TIMEOUT_HOURS} 小时，已自动降级为推送草稿箱待确认"

        # Fill real media assets into snapshot & schedule, then activate -> QUEUED
        video_a = next((a for a in attached_assets if a.get("type") == "video"), None)
        image_as = [a for a in attached_assets if a.get("type") == "image"]
        cover_a = next((a for a in attached_assets if a.get("type") == "cover"), None)
        primary_a = video_a or (image_as[0] if image_as else None)
        snap["media"] = {
            "asset_id": primary_a["id"] if primary_a else None,
            "cover_asset_id": cover_a["id"] if cover_a else None,
            "image_asset_ids": [a["id"] for a in image_as],
            "attached_assets": attached_assets,
        }
        if draft is not None and int((draft.payload or {}).get("version") or 1) != int(target.draft_version or 1):
            snap["draft_version_drifted"] = True
            item["draft_version_drifted"] = True
        target.approved_snapshot_json = snap
        flag_modified(target, "approved_snapshot_json")
        target.status = "QUEUED"
        target.last_error_stage = None
        target.updated_at = ts
        if att:
            att.state = "QUEUED"
            att.error_class = None
            att.error_message = None
            att.verification_detail = "正式成品已通过自动质检并绑定，已进入正式发布调度队列"
            att.updated_at = ts
        if sched:
            sp = dict(sched.payload or {})
            sp["status"] = "pending"
            if primary_a:
                sp["asset_id"] = primary_a["id"]
            if cover_a:
                sp["cover_asset_id"] = cover_a["id"]
            if image_as:
                sp["image_asset_ids"] = [a["id"] for a in image_as]
            sched.payload = sp
            flag_modified(sched, "payload")
            sched.updated_at = ts
        _record_publish_event(
            db,
            target=target,
            attempt_id=att.id if att else None,
            event_type="MEDIA_READY_ACTIVATED",
            status_after="queued",
            actor="system:media-studio",
            created_at=ts,
            detail={
                "export_id": export_entry.get("export_id"),
                "attached_count": len(attached_assets),
                "mode": target.execution_mode,
            },
        )
        item["status"] = "QUEUED"
        item["blocked_reason"] = None
        results.append({"target_id": tid, "status": "QUEUED", "mode": target.execution_mode})

    export_entry["pre_publish_targets"] = pre_items
    exports = list(tp.get("final_exports") or [])
    for idx, ex in enumerate(exports):
        if str(ex.get("export_id") or "") == str(export_entry.get("export_id") or ""):
            exports[idx] = export_entry
            break
    tp["final_exports"] = exports
    tp["updated_at"] = ts
    tree_node_row.payload = tp
    flag_modified(tree_node_row, "payload")
    tree_node_row.updated_at = ts
    db.commit()
    return results


def reactivate_blocked_publishes_for_retry(
    app,
    db,
    *,
    tree_node_row: Record,
    export_entry: dict[str, Any],
    new_job_id: str,
) -> int:
    """When a failed formal export is retried, restore any BLOCKED_MEDIA_FAILED targets back to WAITING_MEDIA."""
    pre_items = list(export_entry.get("pre_publish_targets") or [])
    if not pre_items:
        return 0
    ts = now()
    restored = 0
    for item in pre_items:
        tid = str(item.get("target_id") or "")
        if not tid:
            continue
        target = db.get(PublishTarget, tid)
        if not target or target.status != "BLOCKED_MEDIA_FAILED":
            continue
        snap = dict(target.approved_snapshot_json or {})
        binding = dict(snap.get("pending_media_binding") or {})
        binding["job_id"] = new_job_id
        snap["pending_media_binding"] = binding
        target.approved_snapshot_json = snap
        flag_modified(target, "approved_snapshot_json")
        target.status = "WAITING_MEDIA"
        target.last_error_stage = None
        target.updated_at = ts
        att = db.scalar(
            select(PublishAttempt)
            .where(PublishAttempt.target_id == tid)
            .order_by(PublishAttempt.created_at.desc())
        )
        if att:
            att.state = "WAITING_MEDIA"
            att.error_class = None
            att.error_message = None
            att.verification_detail = "已触发正式成品断点重试，等待成片就绪后自动恢复"
            att.updated_at = ts
        sched = db.get(Record, target.schedule_id)
        if sched:
            sp = dict(sched.payload or {})
            sp["status"] = "waiting_media"
            sp.pop("blocked_reason", None)
            sched.payload = sp
            flag_modified(sched, "payload")
            sched.updated_at = ts
        item["status"] = "WAITING_MEDIA"
        item.pop("blocked_reason", None)
        restored += 1

    if restored > 0:
        tp = dict(tree_node_row.payload or {})
        exports = list(tp.get("final_exports") or [])
        for idx, ex in enumerate(exports):
            if str(ex.get("export_id") or "") == str(export_entry.get("export_id") or ""):
                ex["pre_publish_targets"] = pre_items
                exports[idx] = ex
                break
        tp["final_exports"] = exports
        tp["updated_at"] = ts
        tree_node_row.payload = tp
        flag_modified(tree_node_row, "payload")
        tree_node_row.updated_at = ts
        db.commit()
        _sync_job_earliest_deadline(app, db, job_id=new_job_id)
    return restored
