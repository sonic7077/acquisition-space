"""Unified Xiaovmao operations service across server-connected and client-local modes."""
from __future__ import annotations

from contextvars import ContextVar
import copy
from dataclasses import replace as dc_replace
from datetime import date, datetime, timedelta, timezone
import hashlib
import hmac
import html as html_lib
import ipaddress
import json
import os
import re
import secrets
import socket
import threading
import time
from typing import Any, Callable
from urllib.parse import urlencode, urlparse
from zoneinfo import ZoneInfo

from fastapi import HTTPException
import httpx
from sqlalchemy import select

from ..db import (
    AgentCommand,
    AgentPairCode,
    AuthChallenge,
    ExecutorNode,
    MetricSnapshot,
    PlatformAccount,
    PublishAttempt,
    PublishEvent,
    PublishTarget,
    PublishedPost,
    Record,
    User,
    VcatActionLog,
    business_today,
    live_record,
    now,
    uid,
)
from ..knowledge import verified_document
from ..permissions import has_feature
from ..pixel_media import manual_media, package_assets, package_for
from ..security import active_ip, approver, can_access_owner, can_ip, can_record, require_ip, require_record
from ..writing import draft_checks, video_publish_copy
from .agent_installer import (
    CURRENT_AGENT_VERSION,
    DEFAULT_PROTOCOL_SCHEME,
    DEFAULT_VCAT_DOWNLOAD_URL,
    GUI_INSTALLER_SPECS,
    SUPPORTED_AGENT_OS,
    default_agent_download_urls,
    find_local_gui_installer,
    get_current_agent_package_meta,
    is_agent_version_ahead,
    is_agent_version_outdated,
    read_current_agent_script,
    render_install_script,
    render_uninstall_script,
    render_upgrade_script,
    resolve_agent_download_urls,
    resolve_gui_installers,
    validate_download_urls,
)
from .qr import render_qr_png
from .transport import (
    MediaRef,
    TransportRouter,
    VcatActionCommand,
    VcatActionResult,
    clean_metric_number,
    compute_media_lease_seconds,
    get_current_local_node_id,
    reap_stale_agent_commands,
    sanitize_summary,
    sign_local_ticket,
)
from .wechat_draft import (
    fetch_official_account_posts,
    fetch_official_account_stats,
    get_official_account_publish_status,
    push_official_account_draft,
    submit_official_account_publish,
    verify_official_account,
)

WECHAT_CRED_KIND = "wechat_account_creds"


def _mask_app_id(app_id: str) -> str:
    s = (app_id or "").strip()
    if len(s) <= 8:
        return s
    return f"{s[:4]}****{s[-4:]}"

SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
DAILY_LIMIT_PER_ACCOUNT = 3
ACTIVE_DAILY_ATTEMPT_STATES = {
    "QUEUED",
    "WAITING_CLIENT_ONLINE",
    "SUBMITTING",
    "ACCEPTED",
    "PUBLISHING",
    "PLATFORM_SCHEDULED",
    "REVIEWING",
    "DRAFT_PUSHED",
    "PUBLISHED",
    "UNKNOWN",
}
IN_FLIGHT_PUBLISH_STATES = (
    "QUEUED",
    "WAITING_CLIENT_ONLINE",
    "SUBMITTING",
    "ACCEPTED",
    "PUBLISHING",
    "REVIEWING",
    "UNKNOWN",
    "PLATFORM_SCHEDULED",
)
MISSING_REMOTE_TASK_TIMEOUT_SEC = 1800.0
MAX_RECONCILE_WINDOW_SEC = 86400.0
PLATFORM_CODE_MAP = {
    "抖音": "Douyin",
    "小红书": "XiaoHongShu",
    "视频号": "Channels",
    "哔哩哔哩": "Bili",
    "B站": "Bili",
    "公众号": "GongZhongHao",
}
PLATFORM_CN_MAP = {
    "Douyin": "抖音",
    "XiaoHongShu": "小红书",
    "Channels": "视频号",
    "Bili": "哔哩哔哩",
    "GongZhongHao": "公众号",
}
LOGIN_LINK_CHALLENGE_TYPES = ("new_account_iframe", "account_relogin")
CHANNELS_SUBTYPE_LABEL_MAP = {1: "视频号助手", 2: "带货助手"}


def _is_login_expired(login_status: str | None) -> bool:
    st = (login_status or "").strip().lower()
    if not st:
        return False
    return any(k in st for k in ("失效", "过期", "未登录", "离线", "移除", "invalid", "expired"))


_AUTH_SENSITIVE_MCP_TOOLS = frozenset(
    {
        "vcat_create_publish_task",
        "vcat_create_draft",
        "vcat_publish_draft",
        "vcat_refresh_account_stats",
        "vcat_start_post_sync",
        "vcat_list_comments",
        "vcat_list_message_sessions",
        "vcat_get_session_messages",
        "vcat_reply_comment",
        "vcat_send_message",
        "vcat_verify_account",
    }
)


def _is_login_expired_error(
    error_message: str | None,
    payload: Any = None,
    *,
    status: str | None = None,
) -> bool:
    """Detect explicit platform account login/cookie expiration errors without false positives on node offline."""
    if status in ("NODE_OFFLINE", "TIMEOUT", "UNKNOWN", "IN_PROGRESS"):
        return False
    chunks: list[str] = []
    if error_message:
        chunks.append(str(error_message))
    if isinstance(payload, dict):
        for k in ("message", "msg", "error", "detail", "reason", "loginStatus", "login_status", "code"):
            v = payload.get(k)
            if v is not None:
                chunks.append(str(v))
    elif isinstance(payload, str):
        chunks.append(payload)
    text = " ".join(chunks).strip().lower()
    if not text:
        return False
    # Exclude local executor / MCP token errors which belong to node_offline, not platform account login
    if any(
        noise in text
        for noise in (
            "本机发布端服务令牌",
            "vcat_mcp_token",
            "执行节点离线",
            "本机执行端",
            "本机媒体文件不存在",
            "local_file_missing",
            "connection refused",
            "timed out",
        )
    ):
        return False
    return any(
        kw in text
        for kw in (
            "登录失效",
            "登录已失效",
            "登录过期",
            "登录已过期",
            "账号已掉线",
            "账号离线",
            "账号未登录",
            "未登录",
            "请重新登录",
            "重新扫码登录",
            "cookie失效",
            "cookie已失效",
            "cookie过期",
            "cookie已过期",
            "cookie invalid",
            "cookie expired",
            "session expired",
            "login expired",
            "login invalid",
            "not logged in",
            "auth expired",
            "need relogin",
            "需要重新登录",
        )
    )


def _apply_account_login_status(
    acc: PlatformAccount,
    new_status: str,
    *,
    source: str,
    checked_at: str | None = None,
) -> bool:
    """Update PlatformAccount login_status & freshness metadata consistently. Returns True on valid<->expired flip."""
    ts = checked_at or now()
    clean_new = str(new_status or "").strip()
    if not clean_new:
        acc.login_checked_at = ts
        return False
    old_status = str(acc.login_status or "").strip()
    was_expired = _is_login_expired(old_status)
    now_expired = _is_login_expired(clean_new)
    flipped = (old_status != clean_new) and (was_expired != now_expired)
    acc.login_status = clean_new
    acc.login_checked_at = ts
    acc.login_status_source = source
    if now_expired:
        if not acc.login_expired_at:
            acc.login_expired_at = ts
    else:
        acc.login_expired_at = None
    if old_status != clean_new:
        acc.updated_at = ts
    return flipped


def _to_shanghai_schedule(utc_iso: str) -> str:
    dt = datetime.fromisoformat(utc_iso)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(SHANGHAI_TZ).strftime("%Y-%m-%d %H:%M")


def _shanghai_day_of(utc_iso: str) -> str:
    dt = datetime.fromisoformat(utc_iso)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(SHANGHAI_TZ).date().isoformat()


def _publish_snapshot_hash(snapshot: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(snapshot, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


def _parse_post_time_utc(raw_ts: str | None, fallback_utc: str | None = None) -> datetime | None:
    raw = str(raw_ts or "").strip()
    if raw:
        if re.fullmatch(r"\d+(\.\d+)?", raw):
            try:
                num = float(raw)
                if num > 1e12:
                    num /= 1000.0
                return datetime.fromtimestamp(num, tz=timezone.utc)
            except Exception:
                pass
        dt = _parse_iso(raw.replace("Z", "+00:00")) if ("T" in raw or "+" in raw or raw.endswith("Z")) else None
        if dt is not None:
            return dt.astimezone(timezone.utc)
        normalized = raw.replace("/", "-")
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
            try:
                parsed = datetime.strptime(normalized, fmt)
                return parsed.replace(tzinfo=SHANGHAI_TZ).astimezone(timezone.utc)
            except ValueError:
                continue
    return _parse_iso(fallback_utc)


def _calendar_status_for(target: PublishTarget | None, att: PublishAttempt | None) -> str:
    state = (att.state if att else None) or (target.status if target else None) or "QUEUED"
    if state == "PUBLISHED":
        return "published"
    if state == "DRAFT_PUSHED":
        return "draft_ready"
    if state in (
        "REJECTED",
        "MISSED",
        "UNKNOWN",
        "RETRYABLE_FAILED",
        "WAITING_CLIENT_ONLINE",
        "NEEDS_REVIEW",
        "CANCELLED",
    ):
        return "failed"
    return "pending"


def _record_publish_event(
    db,
    *,
    target: PublishTarget,
    event_type: str,
    status_after: str,
    actor: str | None,
    attempt_id: str | None = None,
    from_planned_at_utc: str | None = None,
    to_planned_at_utc: str | None = None,
    detail: dict[str, Any] | None = None,
    created_at: str | None = None,
) -> PublishEvent:
    ev = PublishEvent(
        id=uid(),
        schedule_id=target.schedule_id,
        target_id=target.id,
        attempt_id=attempt_id,
        event_type=event_type,
        from_planned_at_utc=from_planned_at_utc,
        to_planned_at_utc=to_planned_at_utc,
        status_after=status_after,
        actor=actor or "system:publish-service",
        detail_json=detail or {},
        created_at=created_at or now(),
    )
    db.add(ev)
    return ev


def _clean_legacy_login_status(status: str | None) -> str:
    raw = str(status or "未知")
    legacy_brand = "\u5c0fV\u732b"
    if legacy_brand in raw:
        return raw.replace(legacy_brand, "渠道推广器")
    return raw


def _format_elapsed(seconds: float) -> str:
    sec = max(0, int(seconds))
    if sec < 60:
        return f"{sec} 秒"
    mins, rem = divmod(sec, 60)
    if mins < 60:
        return f"{mins} 分 {rem} 秒" if rem else f"{mins} 分钟"
    hours, rem_m = divmod(mins, 60)
    return f"{hours} 小时 {rem_m} 分钟" if rem_m else f"{hours} 小时"


def _effective_node_status(n: ExecutorNode, *, active_poll: bool = False) -> str:
    cutoff = (datetime.now(timezone.utc) - timedelta(seconds=180)).isoformat()
    if n.status == "revoked":
        return "revoked"
    if active_poll:
        return "mcp_error" if n.status == "mcp_error" else "online"
    if not n.last_heartbeat_at or n.last_heartbeat_at < cutoff:
        return "offline"
    return n.status


def _account_availability(
    a: PlatformAccount,
    node: ExecutorNode | None,
    *,
    active_poll: bool = False,
) -> tuple[str, str]:
    if not a.active:
        if (a.account_status or "") == "deleted" or a.deleted_at:
            return "deleted", "该业务账号已逻辑删除，保留历史发布与数据记录"
        return "removed", "已在发布端移除，仅保留本地历史与审计"
    if (a.account_status or "active") == "disabled":
        return "disabled", "该业务账号已下线禁用，暂不参与发布与实时操作"
    if a.platform == "GongZhongHao":
        return "ready", "服务端直连微信官方接口，无需本机执行端"
    if not node or node.status == "revoked":
        return "node_offline", "当前账号暂无在线本机执行端（业务数据正常展示；请部署本机节点后再执行发布或同步）"
    eff = _effective_node_status(node, active_poll=active_poll)
    if eff == "mcp_error":
        return "node_offline", "本机执行端在线，但发布端服务异常或未登录会员（当前仅展示本地缓存）"
    if eff != "online":
        return "node_offline", "所属本机执行端当前离线（当前仅展示本地缓存）"
    if (a.login_status or "") == "登录有效":
        return "ready", "本机执行端在线且平台账号登录有效"
    return "platform_expired", f"平台账号状态为「{_clean_legacy_login_status(a.login_status)}」，建议重新扫码登录"


def _infer_os_key_from_node(node: ExecutorNode) -> str:
    caps = node.capabilities_json if isinstance(node.capabilities_json, dict) else {}
    os_plat = str(caps.get("os_platform") or "").strip().lower()
    if os_plat.startswith("win"):
        return "windows_x64"
    if os_plat == "linux":
        return "linux_x64"
    return "macos_arm64"


def _node_dict(
    n: ExecutorNode,
    *,
    active_poll: bool = False,
    queued_commands: int = 0,
    running_commands: int = 0,
) -> dict[str, Any]:
    hb_dt = _parse_iso(n.last_heartbeat_at)
    heartbeat_age_sec = max(0, int((datetime.now(timezone.utc) - hb_dt).total_seconds())) if hb_dt else None
    effective_status = _effective_node_status(n, active_poll=active_poll)
    caps = n.capabilities_json if isinstance(n.capabilities_json, dict) else {}
    channel = "long_poll" if (active_poll or caps.get("channel") == "long_poll") else "short_poll"
    local_port = int(caps.get("local_port") or 18899)
    agent_version = str(caps.get("agent_version") or "").strip() or None
    supports_self_upgrade = bool(caps.get("supports_self_upgrade"))
    supports_self_uninstall = bool(caps.get("supports_self_uninstall"))
    upgrade_available = (effective_status != "revoked") and is_agent_version_outdated(agent_version)
    version_ahead = (effective_status != "revoked") and is_agent_version_ahead(agent_version)
    agent_online = effective_status in ("online", "mcp_error")
    mcp_online = effective_status == "online"
    mcp_error = str(caps.get("mcp_error") or "").strip() or None
    if not mcp_online and not mcp_error:
        mcp_error = "本机发布端未开启或服务令牌异常" if agent_online else "本机执行端离线"
    if mcp_online:
        mcp_error = None
    return {
        "id": n.id,
        "name": n.name,
        "provider": n.provider or "vcat",
        "node_scope": "client_local",
        "owner_user_id": n.owner_user_id,
        "machine_id": getattr(n, "machine_id", None) or (str(caps.get("machine_id") or "").strip() or None),
        "transport_mode": "agent_relay",
        "status": effective_status,
        "agent_online": agent_online,
        "mcp_online": mcp_online,
        "mcp_ready": mcp_online,
        "mcp_error": mcp_error,
        "mcp_port_open": caps.get("mcp_port_open"),
        "mcp_token_configured": caps.get("mcp_token_configured"),
        "install_kind": str(caps.get("install_kind") or "script"),
        "hostname": str(caps.get("hostname") or "").strip() or None,
        "os_platform": str(caps.get("os_platform") or "").strip().lower() or None,
        "arch": str(caps.get("arch") or "").strip().lower() or None,
        "supports_gui_hot_upgrade": bool(caps.get("supports_gui_hot_upgrade")),
        "daemon_installed": caps.get("daemon_installed"),
        "heartbeat_age_sec": heartbeat_age_sec,
        "channel": channel,
        "active_poll": active_poll,
        "queued_commands": queued_commands,
        "running_commands": running_commands,
        "local_port": local_port,
        "is_default": bool(getattr(n, "is_default", False)),
        "revoked_at": n.revoked_at,
        "vcat_version": n.vcat_version,
        "agent_version": agent_version,
        "latest_agent_version": CURRENT_AGENT_VERSION,
        "upgrade_available": upgrade_available,
        "version_ahead": version_ahead,
        "supports_self_upgrade": supports_self_upgrade,
        "supports_self_uninstall": supports_self_uninstall,
        "last_heartbeat_at": n.last_heartbeat_at,
        "capabilities": caps,
        "updated_at": n.updated_at,
    }


def _account_dict(
    a: PlatformAccount,
    node: ExecutorNode | None = None,
    *,
    active_poll: bool = False,
) -> dict[str, Any]:
    avail_status, avail_reason = _account_availability(a, node, active_poll=active_poll)
    return {
        "id": a.id,
        "node_id": a.node_id,
        "node_name": node.name if node else None,
        "node_status": _effective_node_status(node, active_poll=active_poll) if node else "offline",
        "vendor_uid": a.vendor_uid,
        "platform": a.platform,
        "platform_name": a.platform_name or PLATFORM_CN_MAP.get(a.platform, a.platform),
        "nickname": a.nickname,
        "avatar": a.avatar,
        "source": a.source or "agent_sync",
        "group_name": a.group_name,
        "tags": a.tags_json or [],
        "remark": a.remark or "",
        "fans_total": a.fans_total,
        "team_id": a.team_id,
        "ip_id": a.ip_id,
        "login_status": _clean_legacy_login_status(a.login_status),
        "login_checked_at": a.login_checked_at,
        "last_active_probe_at": a.last_active_probe_at,
        "login_status_source": a.login_status_source or "",
        "login_expired_at": a.login_expired_at,
        "last_login_sub_type": a.last_login_sub_type,
        "availability_status": avail_status,
        "availability_reason": avail_reason,
        "account_status": a.account_status or ("removed" if not a.active else "active"),
        "disabled_at": a.disabled_at,
        "deleted_at": a.deleted_at,
        "is_verified": a.is_verified,
        "last_verified_at": a.last_verified_at,
        "verify_summary": a.verify_summary_json or {},
        "active": a.active,
        "removed_at": a.removed_at,
        "updated_at": a.updated_at,
    }


def _attempt_dict(att: PublishAttempt, target: PublishTarget | None = None, acc: PlatformAccount | None = None) -> dict[str, Any]:
    snap = (target.approved_snapshot_json or {}) if target else {}
    submit_dt = _parse_iso(att.submit_started_at)
    elapsed_sec = (
        max(0, int((datetime.now(timezone.utc) - submit_dt).total_seconds()))
        if submit_dt and att.state in ("SUBMITTING", "ACCEPTED", "PUBLISHING", "REVIEWING", "UNKNOWN")
        else None
    )
    return {
        "id": att.id,
        "target_id": att.target_id,
        "schedule_id": target.schedule_id if target else None,
        "ip_id": target.ip_id if target else None,
        "draft_id": target.draft_id if target else None,
        "draft_version": target.draft_version if target else None,
        "account_id": target.account_id if target else None,
        "account_nickname": acc.nickname if acc else None,
        "platform": target.platform if target else None,
        "content_type": target.content_type if target else None,
        "schedule_owner": target.schedule_owner if target else None,
        "execution_mode": target.execution_mode if target else None,
        "schedule_mode": (target.schedule_mode or "auto_publish") if target else None,
        "prepublish_lead_minutes": (target.prepublish_lead_minutes if target and target.prepublish_lead_minutes is not None else 120) if target else None,
        "prepublish_at_utc": target.prepublish_at_utc if target else None,
        "vcat_draft_id": (target.vcat_draft_id or att.vendor_draft_id) if target else att.vendor_draft_id,
        "draft_pushed_at_utc": target.draft_pushed_at_utc if target else None,
        "published_at_utc": target.published_at_utc if target else None,
        "draft_retry_count": (target.draft_retry_count or 0) if target else 0,
        "next_draft_retry_at_utc": target.next_draft_retry_at_utc if target else None,
        "last_error_stage": target.last_error_stage if target else None,
        "calendar_status": _calendar_status_for(target, att),
        "planned_at_utc": target.planned_at_utc if target else None,
        "title": snap.get("title") if target else None,
        "video_asset_id": snap.get("video_asset_id"),
        "video_filename": snap.get("video_filename"),
        "video_storage_mode": snap.get("video_storage_mode") or ("server" if snap.get("video_asset_id") else None),
        "video_local_path": snap.get("video_local_path"),
        "video_bytes": snap.get("video_bytes"),
        "cover_asset_id": snap.get("cover_asset_id"),
        "cover_filename": snap.get("cover_filename"),
        "cover2_asset_id": snap.get("cover2_asset_id"),
        "publish_copy": snap.get("desc") if target and target.platform != "GongZhongHao" else None,
        "image_count": len(snap.get("images") or []),
        "tags": snap.get("tags") or [],
        "comment": snap.get("comment") or "",
        "platform_options": snap.get("platform_options") or {},
        "attempt_no": att.attempt_no,
        "idempotency_key": att.idempotency_key,
        "state": att.state,
        "node_id": att.node_id,
        "node_name_snapshot": getattr(att, "node_name_snapshot", None),
        "submit_started_at": att.submit_started_at,
        "elapsed_sec": elapsed_sec,
        "vendor_local_id": att.vendor_local_id,
        "vendor_draft_id": att.vendor_draft_id,
        "vendor_batch_name": att.vendor_batch_name,
        "platform_post_id": att.platform_post_id,
        "evidence_url": att.evidence_url,
        "remote_status": att.remote_status,
        "verification_status": att.verification_status or "pending",
        "verification_detail": att.verification_detail,
        "last_verified_at": att.last_verified_at,
        "last_progress_at": att.last_progress_at,
        "verify_attempts": att.verify_attempts or 0,
        "error_class": att.error_class,
        "error_message": att.error_message,
        "version": att.version,
        "updated_at": att.updated_at,
    }


def _extract_remote_error(item: dict[str, Any]) -> str:
    keys = (
        "error",
        "errorMsg",
        "errorMessage",
        "errMsg",
        "failReason",
        "rejectReason",
        "reason",
        "statusDesc",
        "resultMsg",
        "message",
        "msg",
        "detail",
    )
    for k in keys:
        val = item.get(k)
        if val is None:
            continue
        if isinstance(val, str):
            clean = val.strip()
            if clean:
                return clean
        elif isinstance(val, dict):
            nested = _extract_remote_error(val)
            if nested:
                return nested
            return json.dumps(val, ensure_ascii=False)
        elif isinstance(val, list):
            parts = [str(x).strip() for x in val if x is not None and str(x).strip()]
            if parts:
                return "；".join(parts)
        else:
            s = str(val).strip()
            if s:
                return s
    return ""


def _extract_remote_local_id(payload: Any) -> str:
    if isinstance(payload, dict):
        for key in ("localId", "id", "taskId", "local_id"):
            val = payload.get(key)
            if val is not None and str(val).strip():
                return str(val).strip()
        for nested_key in ("task", "data", "result"):
            nested = payload.get(nested_key)
            if isinstance(nested, (dict, list)):
                found = _extract_remote_local_id(nested)
                if found:
                    return found
        for list_key in ("localIds", "tasks", "list", "items"):
            items = payload.get(list_key)
            if isinstance(items, list) and items:
                first = items[0]
                if isinstance(first, (str, int)) and str(first).strip():
                    return str(first).strip()
                found = _extract_remote_local_id(first)
                if found:
                    return found
    elif isinstance(payload, list) and payload:
        first = payload[0]
        if isinstance(first, (str, int)) and str(first).strip():
            return str(first).strip()
        return _extract_remote_local_id(first)
    return ""


def _parse_remote_time(value: Any) -> datetime | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        ts = float(value)
        if ts > 1e12:
            ts /= 1000.0
        if ts <= 0:
            return None
        try:
            return datetime.fromtimestamp(ts, tz=timezone.utc)
        except Exception:
            return None
    raw = str(value).strip()
    if not raw:
        return None
    if raw.isdigit():
        return _parse_remote_time(int(raw))
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=SHANGHAI_TZ)
        return dt.astimezone(timezone.utc)
    except Exception:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(raw, fmt).replace(tzinfo=SHANGHAI_TZ).astimezone(timezone.utc)
        except Exception:
            continue
    return None


def _norm_text(value: Any) -> str:
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value).strip())


def _extract_remote_media_text(item: dict[str, Any]) -> str:
    parts: list[str] = []
    sources: list[dict[str, Any]] = [item]
    for nested_key in ("content", "video", "media"):
        nested = item.get(nested_key)
        if isinstance(nested, dict):
            sources.append(nested)
    for src in sources:
        for key in ("videoPath", "videoName", "fileName", "file", "mediaPath", "path", "cover"):
            val = src.get(key)
            if isinstance(val, str) and val.strip():
                parts.append(val.strip().lower())
    return " ".join(parts)


def _match_remote_publish_task(
    tasks: list[dict[str, Any]],
    att: PublishAttempt,
    target: PublishTarget | None,
) -> dict[str, Any] | None:
    if att.vendor_local_id:
        lid = str(att.vendor_local_id)
        for item in tasks:
            if not isinstance(item, dict):
                continue
            cand = item.get("localId") or item.get("id") or item.get("taskId") or item.get("local_id")
            if cand is not None and str(cand) == lid:
                return item
    if att.vendor_batch_name:
        bname = str(att.vendor_batch_name).strip()
        for item in tasks:
            if not isinstance(item, dict):
                continue
            cand = item.get("batchSource") or item.get("batchName") or item.get("batch") or item.get("source")
            if cand is not None and str(cand).strip() == bname:
                return item
        for item in tasks:
            if not isinstance(item, dict):
                continue
            cand = item.get("batchSource") or item.get("batchName") or item.get("batch") or item.get("source")
            if cand is not None and bname and bname in str(cand):
                return item

    anchor_dt = _parse_iso(att.submit_started_at) or _parse_iso(att.created_at)
    if att.vendor_draft_id and att.state != "DRAFT_PUSHED":
        did = str(att.vendor_draft_id).strip()
        draft_hits: list[tuple[float, dict[str, Any]]] = []
        for item in tasks:
            if not isinstance(item, dict):
                continue
            cand = item.get("draftId") or item.get("draft_id")
            if cand is not None and str(cand).strip() == did:
                item_dt = _parse_remote_time(item.get("createTime") or item.get("createdAt") or item.get("create_time"))
                if item_dt is not None and anchor_dt is not None and (item_dt - anchor_dt).total_seconds() < -120:
                    continue
                diff = abs((item_dt - anchor_dt).total_seconds()) if (item_dt is not None and anchor_dt is not None) else 10**9
                draft_hits.append((diff, item))
        if draft_hits:
            draft_hits.sort(key=lambda x: x[0])
            return draft_hits[0][1]

    if not att.vendor_local_id and target:
        snap = target.approved_snapshot_json or {}
        snap_title = _norm_text(snap.get("title"))
        snap_desc = _norm_text(snap.get("desc"))
        video_asset_id = str(snap.get("video_asset_id") or "").strip().lower()
        video_hash = str(snap.get("video_hash") or "").strip().lower()
        video_local_path = str(snap.get("video_local_path") or "").strip().lower()
        video_filename = str(snap.get("video_filename") or "").strip().lower()
        first_image = (snap.get("images") or [None])[0]
        first_img_path = str(first_image.get("local_path") or "").strip().lower() if isinstance(first_image, dict) else ""
        first_img_name = str(first_image.get("filename") or "").strip().lower() if isinstance(first_image, dict) else ""
        scored: list[tuple[int, float, dict[str, Any]]] = []
        for item in tasks:
            if not isinstance(item, dict):
                continue
            item_dt = _parse_remote_time(
                item.get("createTime") or item.get("createdAt") or item.get("create_time") or item.get("executeTime")
            )
            if item_dt is not None and anchor_dt is not None and (item_dt - anchor_dt).total_seconds() < -120:
                continue

            score = 0
            media_text = _extract_remote_media_text(item)
            if video_local_path and video_local_path in media_text:
                score += 100
            elif first_img_path and first_img_path in media_text:
                score += 100
            elif video_asset_id and video_hash and f"{video_asset_id}_{video_hash[:12]}" in media_text:
                score += 100
            elif video_filename and video_filename in media_text:
                score += 60
            elif first_img_name and first_img_name in media_text:
                score += 60
            elif len(video_hash) >= 12 and video_hash[:12] in media_text:
                score += 60

            item_title = _norm_text(item.get("title"))
            if snap_title and item_title == snap_title:
                score += 80

            if snap_desc:
                desc_cands: list[str] = []
                for key in ("desc", "description", "content", "CAT_desc", "shortTitle", "title"):
                    val = item.get(key)
                    if isinstance(val, str) and val.strip():
                        desc_cands.append(_norm_text(val))
                if isinstance(item.get("content"), dict):
                    for key in ("desc", "title"):
                        val = item["content"].get(key)
                        if isinstance(val, str) and val.strip():
                            desc_cands.append(_norm_text(val))
                if any(c == snap_desc for c in desc_cands):
                    score += 70
                elif any(len(c) >= 12 and len(snap_desc) >= 12 and (c in snap_desc or snap_desc in c) for c in desc_cands):
                    score += 50

            if score > 0:
                diff = abs((item_dt - anchor_dt).total_seconds()) if (item_dt is not None and anchor_dt is not None) else 10**9
                scored.append((-score, diff, item))
        if scored:
            scored.sort(key=lambda x: (x[0], x[1]))
            return scored[0][2]
    return None


def _apply_remote_publish_task(
    att: PublishAttempt,
    target: PublishTarget,
    matched: dict[str, Any],
) -> None:
    st = str(
        matched.get("status")
        or matched.get("statusText")
        or matched.get("state")
        or matched.get("publishStatus")
        or ""
    ).strip()
    st_low = st.lower()
    post_id = (
        matched.get("postId")
        or matched.get("workId")
        or matched.get("exportId")
        or matched.get("feedId")
        or matched.get("itemId")
    )
    url = (
        matched.get("url")
        or matched.get("workUrl")
        or matched.get("publishUrl")
        or matched.get("shareUrl")
    )
    err_text = _extract_remote_error(matched)
    cand_local_id = matched.get("localId") or matched.get("id") or matched.get("taskId")
    if not att.vendor_local_id and cand_local_id:
        att.vendor_local_id = str(cand_local_id)

    att.remote_status = st or "unknown"
    att.last_verified_at = now()
    att.verify_attempts = (att.verify_attempts or 0) + 1

    if "cancel" in st_low or "取消" in st:
        att.state = "CANCELLED"
        target.status = "CANCELLED"
        att.verification_status = "confirmed_failed"
        att.verification_detail = "平台/渠道推广器发布任务已取消"
        return

    if (
        any(k in st_low for k in ("fail", "reject", "error"))
        or any(k in st for k in ("失败", "拒绝", "驳回", "违规", "异常", "不通过"))
        or (not st_low and bool(err_text))
    ):
        reason = err_text or "平台返回发布失败（请检查视频格式、标题文案或账号登录状态）"
        att.state = "REJECTED"
        target.status = "REJECTED"
        att.error_class = "PLATFORM_REJECTED"
        att.error_message = reason
        att.verification_status = "confirmed_failed"
        att.verification_detail = f"平台确认发布失败：{reason}"
        return

    if any(k in st_low for k in ("success", "published", "succeed")) or any(k in st for k in ("成功", "已发布")):
        if target.schedule_owner == "platform" and target.planned_at_utc > now() and not post_id and not url:
            att.state = "PLATFORM_SCHEDULED"
            target.status = "PLATFORM_SCHEDULED"
            att.verification_status = "confirmed_success"
            att.verification_detail = "已确认平台定时发布任务创建成功"
        else:
            att.state = "PUBLISHED"
            target.status = "PUBLISHED"
            if post_id:
                att.platform_post_id = str(post_id)
            if url:
                att.evidence_url = str(url)
            att.error_class = None
            att.error_message = None
            att.verification_status = "confirmed_success"
            att.verification_detail = "已查询确认发布成功"
        return

    if "review" in st_low or "audit" in st_low or "审核" in st:
        att.state = "REVIEWING"
        target.status = "REVIEWING"
        att.verification_status = "verifying"
        att.verification_detail = "视频已上传，平台审核中，系统持续查询确认结果"
        return

    if "localtiming" in st_low or "timing" in st_low or "定时" in st:
        att.state = "PLATFORM_SCHEDULED"
        target.status = "PLATFORM_SCHEDULED"
        att.verification_status = "confirmed_success"
        att.verification_detail = "已进入定时发布队列，等待到点发布"
        return

    if "pause" in st_low or "暂停" in st:
        att.state = "ACCEPTED"
        target.status = "ACCEPTED"
        att.verification_status = "verifying"
        att.verification_detail = "渠道推广器发布队列已暂停，请在客户端恢复"
        return

    if (
        "publish" in st_low
        or "upload" in st_low
        or "process" in st_low
        or "run" in st_low
        or "发布中" in st
        or "上传中" in st
    ):
        att.state = "PUBLISHING"
        target.status = "PUBLISHING"
        att.verification_status = "verifying"
        att.verification_detail = "正在上传视频并向平台提交，等待平台答复..."
        return

    att.state = "ACCEPTED"
    target.status = "ACCEPTED"
    att.verification_status = "verifying"
    att.verification_detail = "任务已进入渠道推广器发布队列，等待执行上传与平台确认..."


_MCP_EXEC_HINTS: ContextVar[dict[str, Any] | None] = ContextVar("vcat_mcp_exec_hints", default=None)


class VcatOperationsService:
    """Single business service shared by API routes and independent publish worker."""

    def __init__(self, app) -> None:
        self.app = app
        self.Session = app.state.Session
        self.router = TransportRouter(app)
        self._activate_jobs_lock = threading.Lock()
        self._activate_jobs: dict[str, dict[str, Any]] = {}
        self._dm_hb_lock = threading.Lock()
        self._dm_hb_inflight: set[str] = set()
        self._dm_hb_last_run: dict[str, float] = {}
        self._comment_hb_last_run: dict[str, float] = {}
        self._dm_hb_backoff_until: dict[str, float] = {}
        self._dm_hb_fail_streak: dict[str, int] = {}
        self._read_state_lock = threading.Lock()
        self._post_lookup_lock = threading.Lock()
        self._post_lookup_cache: dict[tuple[str, tuple[str, ...]], tuple[float, list[dict[str, str]]]] = {}
        self._comment_peer_post_cache: dict[tuple[str, str, str], dict[str, str]] = {}
        self._comment_peer_posts_loaded: set[str] = set()
        self._dm_session_post_cache: dict[tuple[str, str, str], dict[str, str]] = {}
        self._dm_post_links_loaded: set[str] = set()
        self._post_url_meta_lock = threading.Lock()
        self._post_url_meta_mem: dict[str, dict[str, Any]] = {}
        self._post_url_meta_loaded: bool = False
        self._post_copy_enrich_inflight: set[str] = set()
        self._dm_post_backfill_lock = threading.Lock()
        self._dm_post_backfill_inflight: set[str] = set()
        self._dm_post_backfill_tried: dict[tuple[str, str, str], float] = {}
        self._dm_dir_lock = threading.Lock()
        self._dm_dir_cache: dict[tuple[str, str, str], dict[str, Any]] = {}
        self._dm_dir_calib_inflight: set[str] = set()
        self._dm_dir_calib_tried: dict[tuple[str, str, str], float] = {}
        self._dm_thread_cache_lock = threading.Lock()
        self._dm_thread_cache: dict[tuple[str, str, str], tuple[float, dict[str, Any]]] = {}
        self._inflight_mcp_lock = threading.Lock()
        self._inflight_mcp: dict[str, tuple[threading.Event, list[Any]]] = {}
        self._view_cache_lock = threading.Lock()
        self._view_cache_mem: dict[tuple[str, str], dict[str, dict[str, Any]]] = {}

    def _settings(self, db) -> dict[str, Any]:
        row = db.get(Record, "system-settings")
        return row.payload if row else {}

    def _hard_delete_enabled(self, db) -> bool:
        env_flag = os.environ.get("ACQUISITION_ALLOW_HARD_DELETE", "").strip().lower()
        if env_flag in ("1", "true", "yes", "on"):
            return True
        ex = self._settings(db).get("executor", {})
        return bool(ex.get("allow_account_hard_delete", False))

    def _log_action(
        self,
        db,
        *,
        actor_id: str | None,
        node_id: str | None,
        account_id: str | None,
        action_type: str,
        tool_name: str,
        arguments: dict[str, Any],
        res: VcatActionResult,
        duration_ms: int,
    ) -> None:
        db.add(
            VcatActionLog(
                id=uid(),
                actor_id=actor_id,
                node_id=node_id,
                account_id=account_id,
                action_type=action_type,
                tool_name=tool_name,
                request_summary_json=sanitize_summary(arguments),
                result_status=res.status,
                error_message=sanitize_summary(res.error_message) if res.error_message else None,
                duration_ms=duration_ms,
            )
        )

    def _call_mcp_routed(
        self,
        *,
        lane: str | None = None,
        priority: int | None = None,
        ttl_sec: float | None = None,
        single_flight: bool = False,
        **kwargs: Any,
    ) -> tuple[ExecutorNode, VcatActionResult]:
        token = _MCP_EXEC_HINTS.set(
            {
                "lane": lane,
                "priority": priority,
                "ttl_sec": ttl_sec,
                "single_flight": single_flight,
            }
        )
        try:
            return self._execute_mcp(**kwargs)
        finally:
            _MCP_EXEC_HINTS.reset(token)

    def _execute_mcp(
        self,
        *,
        actor: User | None,
        node_id: str | None,
        account_id: str | None,
        action_type: str,
        tool_name: str,
        arguments: dict[str, Any],
        media_refs: list[MediaRef] | None = None,
        requires_rate_limit: bool = True,
        sync_wait_sec: float = 20.0,
        timeout_sec: int = 60,
        action_id: str | None = None,
        owner_user_id: str | None = None,
        preferred_node_id: str | None = None,
        lane: str | None = None,
        priority: int | None = None,
        ttl_sec: float | None = None,
        single_flight: bool = False,
    ) -> tuple[ExecutorNode, VcatActionResult]:
        hints = _MCP_EXEC_HINTS.get() or {}
        if lane is None and hints.get("lane") is not None:
            lane = hints["lane"]
        if priority is None and hints.get("priority") is not None:
            priority = hints["priority"]
        if ttl_sec is None and hints.get("ttl_sec") is not None:
            ttl_sec = hints["ttl_sec"]
        if not single_flight and hints.get("single_flight"):
            single_flight = True
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            resolved_owner_id = owner_user_id
            resolved_preferred_nid = preferred_node_id
            if account_id:
                acc_row = db.get(PlatformAccount, account_id)
                if acc_row:
                    if not acc_row.active:
                        raise HTTPException(409, "目标业务账号已删除或已移除，无法执行实时操作")
                    if (acc_row.account_status or "active") == "disabled":
                        raise HTTPException(409, "该业务账号已下线禁用，请先上线启用后再执行")
                    if not resolved_owner_id:
                        resolved_owner_id = acc_row.owner_user_id or acc_row.bound_by
                    if not resolved_preferred_nid and acc_row.node_id:
                        resolved_preferred_nid = acc_row.node_id
            try:
                node = self.router.resolve_node(
                    db,
                    node_id=node_id,
                    actor=actor,
                    owner_user_id=resolved_owner_id,
                    preferred_node_id=resolved_preferred_nid,
                )
            except PermissionError as exc:
                raise HTTPException(403, str(exc)) from None
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from None
            transport = self.router.transport_for(db, node, sync_wait_sec=sync_wait_sec)
            resolved_node_id = node.id
            db.commit()

        sf_key: str | None = None
        sf_event: threading.Event | None = None
        sf_holder: list[Any] | None = None
        if single_flight and not media_refs and not action_id:
            try:
                canon_args = json.dumps(arguments, sort_keys=True, ensure_ascii=False, default=str)
            except Exception:
                canon_args = str(arguments)
            sf_key = f"{resolved_node_id}:{tool_name}:{canon_args}"
            with self._inflight_mcp_lock:
                existing_sf = self._inflight_mcp.get(sf_key)
                if existing_sf is not None:
                    wait_ev, holder = existing_sf
                else:
                    wait_ev = None
                    holder = None
                    sf_event = threading.Event()
                    sf_holder = []
                    self._inflight_mcp[sf_key] = (sf_event, sf_holder)
            if wait_ev is not None and holder is not None:
                wait_ev.wait(timeout=max(float(sync_wait_sec) + 2.0, 25.0))
                if holder:
                    tag, val = holder[0]
                    if tag == "err":
                        raise val
                    return val

        cmd = VcatActionCommand(
            action_id=action_id or uid(),
            node_id=resolved_node_id,
            tool_name=tool_name,
            arguments=arguments,
            media_refs=media_refs or [],
            timeout_sec=timeout_sec,
            requires_rate_limit=requires_rate_limit,
            lane=lane,
            priority=priority,
            ttl_sec=ttl_sec,
        )
        try:
            t0 = time.monotonic()
            res = transport.execute(cmd)
            elapsed_ms = int((time.monotonic() - t0) * 1000)

            with self.Session() as db:
                db.connection().exec_driver_sql("BEGIN IMMEDIATE")
                node_row = db.get(ExecutorNode, resolved_node_id)
                if account_id:
                    acc_row = db.get(PlatformAccount, account_id)
                    if acc_row and acc_row.active and acc_row.platform != "GongZhongHao":
                        if not res.ok and _is_login_expired_error(
                            res.error_message, res.payload, status=res.status
                        ):
                            ts_err = now()
                            _apply_account_login_status(acc_row, "登录失效", source="action_error", checked_at=ts_err)
                            acc_row.last_active_probe_at = ts_err
                            if not res.error_class:
                                res = dc_replace(res, error_class="ACCOUNT_LOGIN_EXPIRED")
                        elif res.ok and tool_name in _AUTH_SENSITIVE_MCP_TOOLS:
                            ts_ok = now()
                            if _is_login_expired(acc_row.login_status):
                                _apply_account_login_status(acc_row, "登录有效", source="action_error", checked_at=ts_ok)
                            else:
                                acc_row.login_checked_at = ts_ok
                            acc_row.last_active_probe_at = ts_ok
                self._log_action(
                    db,
                    actor_id=actor.id if actor else None,
                    node_id=resolved_node_id,
                    account_id=account_id,
                    action_type=action_type,
                    tool_name=tool_name,
                    arguments=arguments,
                    res=res,
                    duration_ms=elapsed_ms,
                )
                db.commit()
                out_pair = (node_row or node, res)
            if sf_holder is not None:
                sf_holder.append(("ok", out_pair))
            return out_pair
        except Exception as exc:
            if sf_holder is not None:
                sf_holder.append(("err", exc))
            raise
        finally:
            if sf_key is not None and sf_event is not None:
                with self._inflight_mcp_lock:
                    cur = self._inflight_mcp.get(sf_key)
                    if cur is not None and cur[0] is sf_event:
                        self._inflight_mcp.pop(sf_key, None)
                sf_event.set()

    # ---------- Local Companion Agent Nodes & Pairing ----------

    def _can_access_node(self, db, actor: User, node: ExecutorNode, *, write=False) -> bool:
        return can_access_owner(db, actor, node.owner_user_id, write=write)

    def _owned_operation_node(self, actor: User, node_id: str | None) -> str | None:
        """Resolve the actor's local companion node (preferring X-Local-Node-Id, then default/ready node)."""
        with self.Session() as db:
            if node_id:
                node = db.get(ExecutorNode, node_id)
                if node and node.transport_mode == "agent_relay" and node.status != "revoked":
                    if actor.role == "admin" or node.owner_user_id == actor.id:
                        return node.id
                raise HTTPException(403, "该操作仅可在本人绑定的本机执行端执行")
            local_nid = get_current_local_node_id()
            if local_nid:
                local_node = db.get(ExecutorNode, local_nid)
                if not local_node or local_node.transport_mode != "agent_relay" or local_node.status == "revoked":
                    raise HTTPException(409, "当前电脑的本机执行端已解绑或未配对，请在本机重新配对后再操作")
                if actor.role != "admin" and local_node.owner_user_id != actor.id:
                    raise HTTPException(403, "当前电脑运行的是其他账号配对的执行端，请解绑后用本人账号重新配对")
                return local_node.id
            own = self.router.pick_best_owner_node(db, actor.id)
            if own:
                return own.id
            if actor.role == "admin":
                cand = db.scalar(
                    select(ExecutorNode.id)
                    .where(
                        ExecutorNode.transport_mode == "agent_relay",
                        ExecutorNode.status != "revoked",
                    )
                    .order_by(
                        ExecutorNode.is_default.desc(),
                        ExecutorNode.last_heartbeat_at.desc(),
                        ExecutorNode.created_at.desc(),
                    )
                )
                return cand
            return None

    def _resolve_display_node(
        self,
        acc: PlatformAccount,
        nodes: dict[str, ExecutorNode],
        *,
        actor: User | None = None,
    ) -> ExecutorNode | None:
        """Resolve the effective execution node for displaying account availability & status."""
        owner_id = acc.owner_user_id or acc.bound_by
        local_nid = get_current_local_node_id()
        if local_nid:
            local_node = nodes.get(local_nid)
            if (
                local_node
                and local_node.transport_mode == "agent_relay"
                and local_node.status != "revoked"
                and (
                    (owner_id and local_node.owner_user_id == owner_id)
                    or (actor is not None and (local_node.owner_user_id == actor.id or actor.role == "admin"))
                )
            ):
                return local_node

        target_owner = owner_id or (actor.id if actor is not None else None)
        own_nodes = [
            n
            for n in nodes.values()
            if n.transport_mode == "agent_relay"
            and n.status != "revoked"
            and target_owner
            and n.owner_user_id == target_owner
        ]
        if own_nodes:
            own_nodes.sort(
                key=lambda n: (
                    1 if self.router.is_node_ready(n) else 0,
                    1 if getattr(n, "is_default", False) else 0,
                    1 if (acc.node_id and n.id == acc.node_id) else 0,
                    n.last_heartbeat_at or "",
                    n.created_at or "",
                ),
                reverse=True,
            )
            return own_nodes[0]

        if acc.node_id:
            ref = nodes.get(acc.node_id)
            if ref and ref.status != "revoked":
                return ref
        return None

    def _promote_default_node_if_needed(self, db, owner_user_id: str | None, *, exclude_node_id: str | None = None) -> None:
        if not owner_user_id:
            return
        stmt = select(ExecutorNode).where(
            ExecutorNode.owner_user_id == owner_user_id,
            ExecutorNode.node_scope == "client_local",
            ExecutorNode.status != "revoked",
        )
        if exclude_node_id:
            stmt = stmt.where(ExecutorNode.id != exclude_node_id)
        remaining = list(
            db.scalars(
                stmt.order_by(
                    ExecutorNode.is_default.desc(),
                    ExecutorNode.last_heartbeat_at.desc(),
                    ExecutorNode.created_at.desc(),
                )
            )
        )
        if not remaining:
            return
        if not any(getattr(n, "is_default", False) for n in remaining):
            remaining[0].is_default = True
            remaining[0].updated_at = now()

    def set_default_node(self, actor: User, node_id: str) -> dict[str, Any]:
        relay_bus = getattr(self.app.state, "relay_bus", None)
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            node = db.get(ExecutorNode, node_id)
            if not node or node.transport_mode != "agent_relay":
                raise HTTPException(404, "执行节点不存在")
            if node.status == "revoked":
                raise HTTPException(409, "已吊销的节点不可设为默认执行端")
            if not self._can_manage_node(actor, node):
                raise HTTPException(403, "无权设置该执行节点为默认")
            ts = now()
            if node.owner_user_id:
                for sibling in db.scalars(
                    select(ExecutorNode).where(
                        ExecutorNode.owner_user_id == node.owner_user_id,
                        ExecutorNode.node_scope == "client_local",
                        ExecutorNode.id != node.id,
                    )
                ):
                    if getattr(sibling, "is_default", False):
                        sibling.is_default = False
                        sibling.updated_at = ts
            node.is_default = True
            node.updated_at = ts
            db.commit()
            active_poll = bool(relay_bus and relay_bus.is_long_polling(node.id))
            return _node_dict(node, active_poll=active_poll)

    COMMAND_TOOL_LABELS: dict[str, str] = {
        "vcat_list_accounts": "同步账号列表",
        "vcat_get_overview": "查询账号总览",
        "vcat_get_account_stats": "查询账号统计",
        "vcat_refresh_account_stats": "刷新账号统计",
        "vcat_get_publish_options": "查询发布表单选项",
        "vcat_list_publish_tasks": "查询发布任务",
        "vcat_get_publish_task_stat": "查询发布统计",
        "vcat_list_drafts": "查询草稿箱",
        "vcat_create_draft": "推送草稿箱",
        "vcat_create_publish_task": "提交发布任务",
        "vcat_publish_draft": "草稿转发布",
        "vcat_cancel_publish_task": "取消发布任务",
        "vcat_list_posts": "查询作品列表",
        "vcat_get_post": "查询作品详情",
        "vcat_get_post_daily": "查询作品分日数据",
        "vcat_get_post_trend": "查询作品趋势",
        "vcat_start_post_sync": "同步作品数据",
        "vcat_get_post_sync": "查询同步进度",
        "vcat_get_comment_summary": "查询评论概况",
        "vcat_list_comments": "拉取评论列表",
        "vcat_draft_reply": "生成回复草稿",
        "vcat_reply_comment": "回复评论",
        "vcat_like_comment": "点赞评论",
        "vcat_set_top_comment": "置顶评论",
        "vcat_get_unread_messages": "探测未读私信",
        "vcat_list_message_sessions": "拉取私信会话",
        "vcat_get_session_messages": "拉取私信记录",
        "vcat_send_message": "发送私信",
        "vcat_list_monitor_tasks": "查询监控任务",
        "vcat_set_monitor_status": "启停监控任务",
        "vcat_run_monitor_task": "执行监控任务",
        "vcat_get_flow_report": "查询流速报告",
        "vcat_list_verify_results": "查询账号诊断",
        "vcat_verify_account": "执行账号诊断",
        "vcat_get_verify_links": "获取扫脸验证链接",
        "vcat_list_punish_feeds": "查询异常作品",
        "vcat_hide_punish_post": "隐藏异常作品",
        "vcat_create_login_link": "生成上号链接",
        "vcat_list_login_links": "查询上号链接",
        "vcat_set_account_remark": "更新账号备注",
        "internal_self_upgrade": "执行端热升级",
        "internal_self_uninstall": "执行端卸载",
        "skill_plan_run": "本机内容渲染",
        "skill_plan_cancel": "取消本机渲染",
        "skill_plan_pause": "暂停礼让本机渲染",
        "plugin_install": "安装渲染插件包",
        "plugin_uninstall": "卸载渲染插件包",
        "plugin_prune_cache": "清理本机渲染缓存",
    }

    LANE_LABELS: dict[str, str] = {
        "instant_read": "秒返并发读",
        "throttled": "3秒交互通道",
        "heavy_publish": "重资产发布",
        "skill_fast": "快队列·预览/图片",
        "skill_slow": "慢队列·视频正片",
        "skill_exec": "本机渲染(兼容)",
    }

    def list_nodes(self, actor: User) -> dict[str, Any]:
        relay_bus = getattr(self.app.state, "relay_bus", None)
        with self.Session() as db:
            expired_q, reaped_l = reap_stale_agent_commands(db)
            if expired_q or reaped_l:
                db.commit()
            settings = self._settings(db)
            ex = settings.get("executor", {})
            rows = list(
                db.scalars(
                    select(ExecutorNode)
                    .where(ExecutorNode.transport_mode == "agent_relay")
                    .order_by(ExecutorNode.created_at.desc())
                )
            )
            pending_cmds = list(
                db.scalars(select(AgentCommand).where(AgentCommand.status.in_(("queued", "leased"))))
            )
            allow_hard_delete = self._hard_delete_enabled(db)

            queued_map: dict[str, int] = {}
            running_map: dict[str, int] = {}
            for cmd in pending_cmds:
                if cmd.status == "queued":
                    queued_map[cmd.node_id] = queued_map.get(cmd.node_id, 0) + 1
                elif cmd.status == "leased":
                    running_map[cmd.node_id] = running_map.get(cmd.node_id, 0) + 1

            users = {u.id: u for u in db.scalars(select(User))}
            local_nid = get_current_local_node_id()
            visible_nodes = []
            own_active_nodes = []
            for n in rows:
                if self._can_access_node(db, actor, n):
                    active_poll = bool(relay_bus and relay_bus.is_long_polling(n.id))
                    owner = users.get(n.owner_user_id) if n.owner_user_id else None
                    nd = _node_dict(
                        n,
                        active_poll=active_poll,
                        queued_commands=queued_map.get(n.id, 0),
                        running_commands=running_map.get(n.id, 0),
                    )
                    nd["owner_name"] = (owner.name or owner.username) if owner else None
                    nd["can_manage"] = self._can_manage_node(actor, n)
                    visible_nodes.append(nd)
                    if n.owner_user_id == actor.id and n.status != "revoked":
                        own_active_nodes.append(nd)
            my_node = None
            if local_nid:
                my_node = next((nd for nd in own_active_nodes if nd["id"] == local_nid), None)
            if my_node is None and own_active_nodes:
                own_sorted = sorted(
                    own_active_nodes,
                    key=lambda nd: (
                        1 if nd.get("status") == "online" else 0,
                        1 if nd.get("is_default") else 0,
                        nd.get("last_heartbeat_at") or "",
                    ),
                    reverse=True,
                )
                my_node = own_sorted[0]
            if my_node is None and actor.role == "admin":
                my_node = next((nd for nd in visible_nodes if nd["status"] != "revoked"), None)
            return {
                "my_node": my_node,
                "latest_agent_version": CURRENT_AGENT_VERSION,
                "allow_interaction_write": bool(ex.get("allow_interaction_write", False)),
                "allow_account_hard_delete": allow_hard_delete,
                "prepublish_lead_minutes": int(ex.get("prepublish_lead_minutes", 120)),
                "catchup_minutes": int(ex.get("catchup_minutes", 30)),
                "nodes": visible_nodes,
            }

    @classmethod
    def _serialize_agent_command(cls, cmd: AgentCommand, *, now_dt: datetime) -> dict[str, Any]:
        def _parse_iso(val: str | None) -> datetime | None:
            if not val:
                return None
            try:
                dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
                return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
            except Exception:
                return None

        created_dt = _parse_iso(cmd.created_at)
        finished_dt = _parse_iso(cmd.finished_at)
        age_sec = max(0, int((now_dt - created_dt).total_seconds())) if created_dt else None
        duration_ms = (
            max(0, int((finished_dt - created_dt).total_seconds() * 1000))
            if (created_dt and finished_dt)
            else None
        )
        res = cmd.result_json if isinstance(cmd.result_json, dict) else {}
        err_msg = sanitize_summary(res.get("error_message")) if res.get("error_message") else None
        lane = (cmd.lane or "throttled").strip() or "throttled"
        progress = cmd.progress_json if isinstance(cmd.progress_json, dict) else None
        return {
            "id": cmd.id,
            "action_id": cmd.action_id,
            "tool_name": cmd.tool_name,
            "tool_label": cls.COMMAND_TOOL_LABELS.get(cmd.tool_name, cmd.tool_name),
            "lane": lane,
            "lane_label": cls.LANE_LABELS.get(lane, lane),
            "priority": int(cmd.priority if cmd.priority is not None else 50),
            "status": cmd.status,
            "created_at": cmd.created_at,
            "updated_at": cmd.updated_at,
            "finished_at": cmd.finished_at,
            "expires_at": cmd.expires_at,
            "lease_until": cmd.lease_until,
            "age_sec": age_sec,
            "duration_ms": duration_ms,
            "progress": sanitize_summary(progress) if progress else None,
            "error_message": str(err_msg)[:200] if err_msg else None,
        }

    def list_node_commands(self, actor: User, node_id: str, *, limit: int = 20) -> dict[str, Any]:
        clamped = max(1, min(int(limit or 20), 60))
        with self.Session() as db:
            node = db.get(ExecutorNode, node_id)
            if not node or node.transport_mode != "agent_relay":
                raise HTTPException(404, "执行节点不存在")
            if not self._can_access_node(db, actor, node):
                raise HTTPException(403, "无权查看该执行节点的任务队列")
            expired_q, reaped_l = reap_stale_agent_commands(db, node_id=node.id)
            if expired_q or reaped_l:
                db.commit()
            now_dt = datetime.now(timezone.utc)
            active_rows = list(
                db.scalars(
                    select(AgentCommand)
                    .where(
                        AgentCommand.node_id == node.id,
                        AgentCommand.status.in_(("queued", "leased")),
                    )
                    .order_by(AgentCommand.priority.asc(), AgentCommand.created_at.asc())
                    .limit(100)
                )
            )
            recent_rows = list(
                db.scalars(
                    select(AgentCommand)
                    .where(
                        AgentCommand.node_id == node.id,
                        AgentCommand.status.notin_(("queued", "leased")),
                    )
                    .order_by(AgentCommand.created_at.desc())
                    .limit(clamped)
                )
            )
            active = [self._serialize_agent_command(r, now_dt=now_dt) for r in active_rows]
            recent = [self._serialize_agent_command(r, now_dt=now_dt) for r in recent_rows]
            queued_count = sum(1 for r in active if r["status"] == "queued")
            running_count = sum(1 for r in active if r["status"] == "leased")
            return {
                "node_id": node.id,
                "node_name": node.name,
                "can_manage": self._can_manage_node(actor, node),
                "queued_count": queued_count,
                "running_count": running_count,
                "active": active,
                "recent": recent,
            }

    def purge_stale_node_commands(self, actor: User, node_id: str) -> dict[str, Any]:
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            node = db.get(ExecutorNode, node_id)
            if not node or node.transport_mode != "agent_relay":
                db.commit()
                raise HTTPException(404, "执行节点不存在")
            if not self._can_manage_node(actor, node):
                db.commit()
                raise HTTPException(403, "无权清理该执行节点的队列积压")
            expired_q, reaped_l = reap_stale_agent_commands(db, node_id=node.id)
            ts = now()
            purged_queued = 0
            for cmd in db.scalars(
                select(AgentCommand).where(
                    AgentCommand.node_id == node.id,
                    AgentCommand.status == "queued",
                )
            ):
                eff_lane = (cmd.lane or "throttled").strip() or "throttled"
                if eff_lane == "heavy_publish":
                    continue
                cmd.status = "expired"
                cmd.finished_at = ts
                cmd.updated_at = ts
                cmd.result_json = {
                    "ok": False,
                    "status": "EXPIRED",
                    "error_message": "管理员手动清理排队积压",
                }
                purged_queued += 1
            remaining_active = len(
                list(
                    db.scalars(
                        select(AgentCommand.id).where(
                            AgentCommand.node_id == node.id,
                            AgentCommand.status.in_(("queued", "leased")),
                        )
                    )
                )
            )
            db.commit()
            return {
                "ok": True,
                "node_id": node.id,
                "expired_queued": expired_q + purged_queued,
                "reaped_leased": reaped_l,
                "remaining_active": remaining_active,
            }

    def issue_local_ticket(self, actor: User, node_id: str | None = None) -> dict[str, Any]:
        """Issue a short-lived HMAC ticket for same-machine browser -> 127.0.0.1 agent local file operations."""
        with self.Session() as db:
            try:
                node = self.router.resolve_node(db, node_id=node_id, actor=actor)
            except PermissionError as exc:
                raise HTTPException(403, str(exc)) from None
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from None
            if not node.secret_hash or node.status == "revoked":
                raise HTTPException(409, "本机执行端未配对或已吊销，请重新配对")
            ticket, expires_at = sign_local_ticket(
                node.secret_hash,
                user_id=actor.id,
                node_id=node.id,
                ttl_sec=120,
            )
            local_port = int((node.capabilities_json or {}).get("local_port") or 18899)
            return {
                "ticket": ticket,
                "expires_at": expires_at,
                "node_id": node.id,
                "node_name": node.name,
                "local_port": local_port,
            }

    def create_pair_code(self, actor: User, label: str = "") -> dict[str, Any]:
        with self.Session() as db:
            raw_code = "vcat_pair_" + secrets.token_urlsafe(18)
            expires = (datetime.now(timezone.utc) + timedelta(minutes=30)).isoformat()
            resolved_label = (label or f"{actor.name or actor.username}-本机执行端").strip()[:60]
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            row = AgentPairCode(
                id=uid(),
                code_hash=hashlib.sha256(raw_code.encode()).hexdigest(),
                node_scope="client_local",
                owner_user_id=actor.id,
                label=resolved_label,
                expires_at=expires,
                created_by=actor.id,
            )
            db.add(row)
            db.commit()
        safe_label = resolved_label.replace('"', '\\"')
        return {
            "pair_code": raw_code,
            "node_scope": "client_local",
            "expires_at": expires,
            "command_hint": (
                f"python3 executor/vcat_agent.py "
                f'--server <获客空间URL> --pair-token {raw_code} --node-name "{safe_label}"'
            ),
        }

    def rename_node(self, actor: User, node_id: str, name: str) -> dict[str, Any]:
        clean = name.strip()
        if not clean or len(clean) > 80:
            raise HTTPException(422, "节点名称长度须为 1 至 80 个字符")
        relay_bus = getattr(self.app.state, "relay_bus", None)
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            node = db.get(ExecutorNode, node_id)
            if not node or node.transport_mode != "agent_relay":
                raise HTTPException(404, "执行节点不存在")
            if not self._can_manage_node(actor, node):
                raise HTTPException(403, "无权修改该执行节点名称")
            node.name = clean
            node.updated_at = now()
            db.commit()
            return _node_dict(
                node,
                active_poll=bool(relay_bus and relay_bus.is_long_polling(node.id)),
            )

    def get_agent_deploy_config(self, actor: User, base_url: str) -> dict[str, Any]:
        with self.Session() as db:
            ex = self._settings(db).get("executor", {})
        custom_urls = ex.get("agent_download_urls") or {}
        custom_installer_urls = ex.get("agent_installer_urls") or {}
        vcat_download_url = (
            str(ex.get("vcat_download_url") or "").strip()
            or (os.environ.get("VCAT_DOWNLOAD_URL") or "").strip()
            or DEFAULT_VCAT_DOWNLOAD_URL
        )
        data_dir = getattr(self.app.state, "data_dir", None)
        installers = resolve_gui_installers(base_url, data_dir=data_dir, custom_installer_urls=custom_installer_urls)
        pkg_meta = get_current_agent_package_meta()
        return {
            "latest_agent_version": CURRENT_AGENT_VERSION,
            "expected_agent_version": pkg_meta["version"],
            "package_sha256": pkg_meta["sha256"],
            "supported_os": SUPPORTED_AGENT_OS,
            "default_urls": default_agent_download_urls(base_url),
            "custom_urls": custom_urls if actor.role == "admin" else {},
            "effective_urls": resolve_agent_download_urls(base_url, custom_urls),
            "installers": installers,
            "vcat_download_url": vcat_download_url,
            "protocol_scheme": DEFAULT_PROTOCOL_SCHEME,
            "protocol_start_url": f"{DEFAULT_PROTOCOL_SCHEME}://start",
            "keepalive_summary": [
                "第 1 层 · OS 原生守护：macOS LaunchAgent / Windows 登录自启与计划任务 / Linux systemd，随电脑启动常驻",
                "第 2 层 · 独立心跳与极简本机模型：15 秒独立后台心跳线程 + 出站长轮询 + 127.0.0.1:18899（选片、诊断与修复）",
                "第 3 层 · 断网自愈与一键修复：支持网页本机检查、自动重绑配对、令牌热写入与大视频流式下载每 20s 续租",
            ],
        }

    def create_agent_launch_session(
        self,
        actor: User,
        base_url: str,
        *,
        port: int | None = None,
        action: str = "start",
    ) -> dict[str, Any]:
        target_port = int(port) if port is not None else 18899
        if target_port < 1024 or target_port > 65535:
            raise HTTPException(422, "服务端口范围须在 1024 至 65535 之间")
        clean_action = (action or "start").strip().lower()
        if clean_action not in ("start", "change_port"):
            clean_action = "start"
        clean_base = (base_url or "").strip().rstrip("/")
        launch_id = "launch_" + secrets.token_urlsafe(12)
        launch_token = "ltok_" + secrets.token_urlsafe(18)
        token_hash = hashlib.sha256(launch_token.encode("utf-8")).hexdigest()
        now_dt = datetime.now(timezone.utc)
        created_at = now_dt.isoformat()
        expires_at = (now_dt + timedelta(minutes=5)).isoformat()
        purge_cutoff = (now_dt - timedelta(hours=1)).isoformat()

        payload = {
            "token_hash": token_hash,
            "status": "pending",
            "action": clean_action,
            "requested_port": target_port,
            "active_port": None,
            "suggested_port": None,
            "server_url": clean_base,
            "node_id": None,
            "node_name": None,
            "error_code": None,
            "message": None,
            "occupier": None,
            "created_at": created_at,
            "expires_at": expires_at,
            "updated_at": created_at,
        }
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            stale_rows = list(
                db.scalars(
                    select(Record).where(
                        Record.kind == "agent_launch_session",
                        Record.created_at < purge_cutoff,
                    )
                )
            )
            for stale in stale_rows:
                db.delete(stale)
            db.add(
                Record(
                    id=launch_id,
                    kind="agent_launch_session",
                    owner_id=actor.id,
                    payload=payload,
                    created_at=created_at,
                    updated_at=created_at,
                )
            )
            db.commit()

        query_params = {
            "server": clean_base,
            "launch_id": launch_id,
            "launch_token": launch_token,
            "port": str(target_port),
        }
        if clean_action == "change_port":
            query_params["change_port"] = "1"
        protocol_url = f"{DEFAULT_PROTOCOL_SCHEME}://start?{urlencode(query_params)}"
        return {
            "launch_id": launch_id,
            "status": "pending",
            "action": clean_action,
            "requested_port": target_port,
            "protocol_url": protocol_url,
            "expires_at": expires_at,
        }

    def get_agent_launch_session(self, actor: User, launch_id: str) -> dict[str, Any]:
        with self.Session() as db:
            row = db.get(Record, launch_id)
            if not row or row.kind != "agent_launch_session":
                raise HTTPException(404, "启动会话不存在或已过期")
            if actor.role != "admin" and row.owner_id != actor.id:
                raise HTTPException(403, "无权查看该启动会话")
            p = dict(row.payload or {})
            status = str(p.get("status") or "pending")
            expires_at = str(p.get("expires_at") or "")
            if status == "pending" and expires_at and expires_at < now():
                status = "expired"
            return {
                "launch_id": row.id,
                "status": status,
                "action": p.get("action") or "start",
                "requested_port": p.get("requested_port"),
                "active_port": p.get("active_port"),
                "suggested_port": p.get("suggested_port"),
                "node_id": p.get("node_id"),
                "node_name": p.get("node_name"),
                "error_code": p.get("error_code"),
                "message": p.get("message"),
                "occupier": p.get("occupier"),
                "expires_at": expires_at,
                "updated_at": p.get("updated_at") or row.updated_at,
            }

    def record_agent_launch_report(
        self,
        *,
        launch_id: str,
        launch_token: str,
        status: str,
        error_code: str | None = None,
        message: str | None = None,
        requested_port: int | None = None,
        active_port: int | None = None,
        suggested_port: int | None = None,
        node_id: str | None = None,
        node_name: str | None = None,
        occupier: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        clean_status = (status or "").strip().lower()
        if clean_status not in ("started", "port_occupied", "failed"):
            raise HTTPException(422, "无效的启动回执状态")
        provided_hash = hashlib.sha256((launch_token or "").strip().encode("utf-8")).hexdigest()
        ts = now()
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            row = db.get(Record, launch_id)
            if not row or row.kind != "agent_launch_session":
                raise HTTPException(404, "启动会话不存在或已过期")
            p = dict(row.payload or {})
            expected_hash = str(p.get("token_hash") or "")
            if not expected_hash or not hmac.compare_digest(expected_hash, provided_hash):
                raise HTTPException(401, "启动回执令牌无效")
            expires_at = str(p.get("expires_at") or "")
            if expires_at and expires_at < ts:
                raise HTTPException(410, "启动会话已过期")

            safe_occupier: dict[str, Any] | None = None
            if isinstance(occupier, dict):
                safe_occupier = {}
                for key in ("kind", "port", "pid", "process_name", "server_url", "node_id", "node_name", "summary"):
                    val = occupier.get(key)
                    if val is None:
                        continue
                    if isinstance(val, (int, bool)):
                        safe_occupier[key] = val
                    else:
                        safe_occupier[key] = str(sanitize_summary(str(val), key_hint=key))[:240]

            p["status"] = clean_status
            if requested_port is not None:
                p["requested_port"] = int(requested_port)
            if active_port is not None:
                p["active_port"] = int(active_port)
            if suggested_port is not None:
                p["suggested_port"] = int(suggested_port)
            if node_id is not None:
                p["node_id"] = str(node_id).strip()[:120] or None
            if node_name is not None:
                p["node_name"] = str(sanitize_summary(str(node_name)))[:120] or None
            p["error_code"] = (str(error_code).strip()[:64] if error_code else None)
            p["message"] = str(sanitize_summary(str(message)))[:500] if message else None
            p["occupier"] = safe_occupier
            p["updated_at"] = ts
            row.payload = p
            row.updated_at = ts
            db.commit()
        return {"ok": True, "launch_id": launch_id, "status": clean_status}

    def resolve_gui_installer_download(self, os_key: str, base_url: str) -> dict[str, Any]:
        if os_key not in SUPPORTED_AGENT_OS:
            raise HTTPException(422, f"不支持的操作系统类型: {os_key}")
        spec = GUI_INSTALLER_SPECS.get(os_key)
        if not spec:
            raise HTTPException(404, f"{SUPPORTED_AGENT_OS[os_key]['label']} 暂不提供图形化安装包，请使用命令行脚本模式")
        with self.Session() as db:
            ex = self._settings(db).get("executor", {})
        custom_installer_urls = ex.get("agent_installer_urls") or {}
        data_dir = getattr(self.app.state, "data_dir", None)
        info = resolve_gui_installers(base_url, data_dir=data_dir, custom_installer_urls=custom_installer_urls).get(os_key) or {}
        if info.get("source") == "external_url" and info.get("external_url"):
            return {"mode": "redirect", "url": info["external_url"], "filename": info["filename"]}
        local_file = find_local_gui_installer(data_dir, os_key)
        # Prefer Tencent COS 302 direct download when COS is active and synced with matching size
        if data_dir is not None:
            try:
                from pathlib import Path as _Path
                from ..local_workshop.packs import resolve_cos_agent_installer_redirect

                cos_url = resolve_cos_agent_installer_redirect(
                    _Path(data_dir),
                    os_key,
                    local_file=local_file,
                )
                if cos_url:
                    return {
                        "mode": "redirect",
                        "url": cos_url,
                        "filename": spec["filename"],
                        "storage_mode": "oss",
                    }
            except Exception:
                pass
        if local_file is not None:
            return {
                "mode": "file",
                "path": local_file,
                "filename": spec["filename"],
                "media_type": spec["media_type"],
            }
        raise HTTPException(404, f"服务端尚未托管 {spec['filename']}，请联系管理员上传图形化安装包或展开下方脚本模式安装")

    def create_agent_uninstall_plan(self, actor: User, *, os_key: str) -> dict[str, Any]:
        if os_key not in SUPPORTED_AGENT_OS:
            raise HTTPException(422, f"不支持的操作系统类型: {os_key}")
        script_filename, script_content, one_line = render_uninstall_script(os_key=os_key)
        return {
            "ok": True,
            "mode": "uninstall_script",
            "os_key": os_key,
            "os_label": SUPPORTED_AGENT_OS[os_key]["label"],
            "script_filename": script_filename,
            "script_content": script_content,
            "one_line_command": one_line,
            "message": "该卸载脚本将同时清理新版图形化安装包与历史命令行安装的进程、自启守护、状态目录及环境变量，绝不触碰本地素材与渠道推广器数据。",
        }

    def create_agent_deploy_plan(
        self,
        actor: User,
        *,
        os_key: str,
        label: str,
        download_url: str | None,
        server_url: str,
        poll_wait: float = 25.0,
    ) -> dict[str, Any]:
        if os_key not in SUPPORTED_AGENT_OS:
            raise HTTPException(422, f"不支持的操作系统类型: {os_key}")
        clean_server = server_url.strip().rstrip("/")
        if not clean_server:
            raise HTTPException(422, "服务端访问地址不能为空")
        parsed_srv = urlparse(clean_server)
        if parsed_srv.scheme not in ("http", "https") or not parsed_srv.netloc:
            raise HTTPException(422, "服务端访问地址须为有效 HTTP/HTTPS URL")

        if not self._validate_clean_url(clean_server):
            raise HTTPException(422, "服务端访问地址包含非法字符或内嵌凭据")
        with self.Session() as db:
            custom_urls = self._settings(db).get("executor", {}).get("agent_download_urls") or {}
        effective_urls = resolve_agent_download_urls(clean_server, custom_urls)
        if download_url and actor.role != "admin":
            raise HTTPException(403, "仅管理员可自定义 Agent 安装包下载地址")
        resolved_download_url = (download_url or "").strip() or effective_urls[os_key]
        try:
            validate_download_urls({os_key: resolved_download_url})
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

        pair = self.create_pair_code(actor, label)
        node_name = (label or f"{actor.name or actor.username}-本机执行端").strip()
        script_filename, script_content, one_line = render_install_script(
            os_key=os_key,
            download_url=resolved_download_url,
            server_url=clean_server,
            agent_mode="client_local",
            pair_code=pair["pair_code"],
            node_name=node_name,
            poll_wait=poll_wait,
        )
        return {
            "os_key": os_key,
            "os_label": SUPPORTED_AGENT_OS[os_key]["label"],
            "keepalive_detail": SUPPORTED_AGENT_OS[os_key]["keepalive"],
            "node_scope": "client_local",
            "node_name": node_name,
            "pair_code": pair["pair_code"],
            "expires_at": pair["expires_at"],
            "download_url": resolved_download_url,
            "package_url": f"{clean_server}/api/ops/agent/package?os={os_key}",
            "script_filename": script_filename,
            "script_content": script_content,
            "one_line_command": one_line,
            "protocol_start_url": f"{DEFAULT_PROTOCOL_SCHEME}://start",
        }

    def probe_node(self, actor: User, node_id: str) -> dict[str, Any]:
        relay_bus = getattr(self.app.state, "relay_bus", None)
        _, res = self._execute_mcp(
            actor=actor,
            node_id=node_id,
            account_id=None,
            action_type="probe_node",
            tool_name="vcat_list_accounts",
            arguments={"page": 1, "pageSize": 1},
            requires_rate_limit=False,
        )
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            n = db.get(ExecutorNode, node_id)
            if n and n.status != "revoked":
                caps = dict(n.capabilities_json or {})
                if res.ok:
                    ts = now()
                    n.status = "online"
                    n.last_heartbeat_at = ts
                    caps["mcp_ready"] = True
                    caps["mcp_error"] = None
                    n.capabilities_json = caps
                    n.updated_at = ts
                elif res.status not in ("NODE_OFFLINE", "TIMEOUT", "IN_PROGRESS") and res.error_message:
                    caps["mcp_ready"] = False
                    caps["mcp_error"] = str(res.error_message)[:240]
                    n.capabilities_json = caps
                    n.updated_at = now()
            db.commit()
            active_poll = bool(relay_bus and n and relay_bus.is_long_polling(n.id))
            return {
                "node": _node_dict(n, active_poll=active_poll) if n else None,
                "ok": res.ok,
                "status": res.status,
                "error": res.error_message,
            }

    def uninstall_node_agent(
        self,
        actor: User,
        node_id: str,
        *,
        os_key: str | None = None,
        remove_record: bool = False,
        revoke_server_node: bool = True,
    ) -> dict[str, Any]:
        """One-click uninstall supporting BOTH GUI installer and legacy CLI installs."""
        relay_bus = getattr(self.app.state, "relay_bus", None)
        with self.Session() as db:
            node = db.get(ExecutorNode, node_id)
            if not node or node.transport_mode != "agent_relay":
                raise HTTPException(404, "执行节点不存在")
            if not self._can_manage_node(actor, node):
                raise HTTPException(403, "无权卸载该执行节点")
            caps = node.capabilities_json if isinstance(node.capabilities_json, dict) else {}
            active_poll = bool(relay_bus and relay_bus.is_long_polling(node.id))
            eff_status = _effective_node_status(node, active_poll=active_poll)
            agent_online = eff_status in ("online", "mcp_error")
            supports_self_uninstall = bool(caps.get("supports_self_uninstall"))
            supports_self_upgrade = bool(caps.get("supports_self_upgrade"))
            resolved_os = os_key if (os_key in SUPPORTED_AGENT_OS) else _infer_os_key_from_node(node)
            node_name = node.name
            install_kind = str(caps.get("install_kind") or "script")
            was_revoked = node.status == "revoked"

        remote_ok = False
        remote_error: str | None = None
        if agent_online and supports_self_uninstall and not was_revoked:
            _, res = self._execute_mcp(
                actor=actor,
                node_id=node_id,
                account_id=None,
                action_type="self_uninstall_agent",
                tool_name="internal_self_uninstall",
                arguments={"delay_sec": 1.5},
                requires_rate_limit=False,
                sync_wait_sec=20.0,
                timeout_sec=20,
            )
            remote_ok = bool(res.ok)
            remote_error = res.error_message

        revoked = was_revoked
        deleted = False
        delete_skipped_reason: str | None = None
        if (remote_ok or revoke_server_node) and not was_revoked:
            self.revoke_node(actor, node_id)
            revoked = True
        if remove_record and revoked:
            try:
                self.delete_node(actor, node_id)
                deleted = True
            except HTTPException as exc:
                delete_skipped_reason = str(exc.detail)

        if remote_ok:
            return {
                "ok": True,
                "mode": "remote_self_uninstall",
                "node_id": node_id,
                "node_name": node_name,
                "install_kind": install_kind,
                "revoked": revoked,
                "deleted": deleted,
                "delete_skipped_reason": delete_skipped_reason,
                "message": f"已向「{node_name}」下发一键卸载指令并解除服务端绑定，本机守护与残留文件将在数秒内自动清理完毕。",
            }

        script_filename, script_content, one_line = render_uninstall_script(os_key=resolved_os)
        if agent_online and not supports_self_uninstall:
            reason = (
                "该节点为历史旧版命令行执行端（尚未内置远程自卸载接口）。"
                + ("您可先点击「一键升级」到最新版再远程卸载，或直接在本机运行下方一行卸载命令彻底清理。" if supports_self_upgrade else "请在本机运行下方一行卸载命令彻底清理。")
            )
        elif remote_error:
            reason = f"远程触发自卸载未收到回执（{remote_error}），请在本机运行下方一行卸载命令完成清理。"
        else:
            reason = "该节点当前离线，已同步解除服务端绑定；请在本机运行下方一行卸载命令（兼容新版图形化与历史命令行安装）清理残留。"

        return {
            "ok": True,
            "mode": "uninstall_script",
            "node_id": node_id,
            "node_name": node_name,
            "install_kind": install_kind,
            "os_key": resolved_os,
            "os_label": SUPPORTED_AGENT_OS[resolved_os]["label"],
            "supports_self_upgrade": supports_self_upgrade,
            "revoked": revoked,
            "deleted": deleted,
            "delete_skipped_reason": delete_skipped_reason,
            "script_filename": script_filename,
            "script_content": script_content,
            "one_line_command": one_line,
            "message": reason,
        }

    def upgrade_node_agent(
        self,
        actor: User,
        node_id: str,
        *,
        server_url: str = "",
        os_key: str | None = None,
        restart: bool = True,
    ) -> dict[str, Any]:
        """Trigger one-click remote self-upgrade (v3+) or generate clean in-place upgrade script (offline/legacy)."""
        clean_server = (server_url or "").strip().rstrip("/")
        relay_bus = getattr(self.app.state, "relay_bus", None)
        with self.Session() as db:
            node = db.get(ExecutorNode, node_id)
            if not node or node.transport_mode != "agent_relay":
                raise HTTPException(404, "执行节点不存在")
            if node.status == "revoked":
                raise HTTPException(409, "已吊销的节点无法升级，请重新部署配对")
            if not self._can_manage_node(actor, node):
                raise HTTPException(403, "无权升级该执行节点")
            caps = node.capabilities_json if isinstance(node.capabilities_json, dict) else {}
            active_poll = bool(relay_bus and relay_bus.is_long_polling(node.id))
            eff_status = _effective_node_status(node, active_poll=active_poll)
            agent_online = eff_status in ("online", "mcp_error")
            supports_self_upgrade = bool(caps.get("supports_self_upgrade"))
            install_kind = str(caps.get("install_kind") or "").strip().lower()
            supports_gui_hot_upgrade = bool(caps.get("supports_gui_hot_upgrade"))
            current_ver = str(caps.get("agent_version") or "").strip() or None
            resolved_os = os_key if (os_key in SUPPORTED_AGENT_OS) else _infer_os_key_from_node(node)
            node_name = node.name

        remote_upgrade_fallback_reason: str | None = None
        gui_permission_fallback = False
        can_try_remote_upgrade = (
            agent_online
            and supports_self_upgrade
            and (install_kind != "gui_app" or supports_gui_hot_upgrade)
        )
        if can_try_remote_upgrade:
            _, expected_sha = read_current_agent_script()
            _, res = self._execute_mcp(
                actor=actor,
                node_id=node_id,
                account_id=None,
                action_type="self_upgrade_agent",
                tool_name="internal_self_upgrade",
                arguments={
                    "target_version": CURRENT_AGENT_VERSION,
                    "package_path": "/internal/agents/package",
                    "expected_sha256": expected_sha,
                    "restart": bool(restart),
                },
                requires_rate_limit=False,
                sync_wait_sec=45.0,
                timeout_sec=45,
            )
            if res.ok:
                payload = res.payload if isinstance(res.payload, dict) else {}
                return {
                    "ok": True,
                    "mode": "remote_self_upgrade",
                    "node_id": node_id,
                    "node_name": node_name,
                    "previous_version": current_ver,
                    "target_version": CURRENT_AGENT_VERSION,
                    "restarting": bool(payload.get("restarting", restart)),
                    "sha256": payload.get("sha256") or expected_sha,
                    "message": f"节点「{node_name}」已完成远程自升级（目标版本 v{CURRENT_AGENT_VERSION}），守护进程将在数秒内自动重启并恢复在线",
                }
            err_text = str(res.error_message or "")
            is_unsupported = any(
                kw in err_text
                for kw in ("拒绝执行未授权工具", "未授权工具", "internal_self_upgrade", "unknown tool", "not allowed")
            )
            is_perm_denied = any(
                kw in err_text.lower()
                for kw in ("permission denied", "errno 13", "read-only file system", "operation not permitted")
            )
            if is_perm_denied:
                gui_permission_fallback = True
                remote_upgrade_fallback_reason = (
                    f"检测到该电脑运行的是旧版图形安装包（v{current_ver or '历史版本'}），无法直接写入系统应用目录。"
                    f"请下载下方最新版图形安装包（v{CURRENT_AGENT_VERSION}）覆盖安装一次（自动保留原有配对凭据与访问令牌，无需重新配对）；"
                    "装完本次后，后续版本即可直接支持一键静默热升级。"
                )
            elif is_unsupported:
                with self.Session() as db:
                    db.connection().exec_driver_sql("BEGIN IMMEDIATE")
                    n_row = db.get(ExecutorNode, node_id)
                    if n_row and n_row.status != "revoked":
                        c = dict(n_row.capabilities_json or {})
                        c["supports_self_upgrade"] = False
                        n_row.capabilities_json = c
                        n_row.updated_at = now()
                    db.commit()
                remote_upgrade_fallback_reason = (
                    "检测到该电脑当前运行的本机执行端为历史旧版（不支持远程自升级指令），请升级至最新版执行端（保留原配对凭据与令牌）。"
                )
            else:
                raise HTTPException(502, err_text or "远程触发 Agent 自动升级失败")

        if not clean_server:
            raise HTTPException(422, "缺少服务端访问地址，无法生成升级指引")
        with self.Session() as db:
            ex = self._settings(db).get("executor", {})
            custom_urls = ex.get("agent_download_urls") or {}
            custom_installer_urls = ex.get("agent_installer_urls") or {}
        data_dir = getattr(self.app.state, "data_dir", None)
        installers = resolve_gui_installers(
            clean_server,
            data_dir=data_dir,
            custom_installer_urls=custom_installer_urls,
        )
        gui_meta = installers.get(resolved_os) if resolved_os in GUI_INSTALLER_SPECS else None
        prefer_gui_installer = (
            install_kind == "gui_app"
            or gui_permission_fallback
            or bool(gui_meta and gui_meta.get("available"))
        )
        if prefer_gui_installer and resolved_os in GUI_INSTALLER_SPECS:
            if remote_upgrade_fallback_reason:
                gui_reason = remote_upgrade_fallback_reason
            elif install_kind == "gui_app" and agent_online:
                gui_reason = (
                    f"当前电脑运行的是旧版图形安装包（v{current_ver or '历史版本'}），尚未内置用户态热更新能力。"
                    f"请下载下方最新版安装包（v{CURRENT_AGENT_VERSION}）直接覆盖安装一次（保留原有配对凭据与令牌，无需重新配对）；"
                    "装完本次后，以后升级即可一键静默热更新。"
                )
            else:
                gui_reason = (
                    f"请下载最新版图形安装包（v{CURRENT_AGENT_VERSION}）在对应电脑覆盖安装以完成升级并拉起服务"
                    "（自动保留原有配对凭据与访问令牌，无需重新配对）。"
                )
            return {
                "ok": True,
                "mode": "gui_installer",
                "node_id": node_id,
                "node_name": node_name,
                "previous_version": current_ver,
                "target_version": CURRENT_AGENT_VERSION,
                "os_key": resolved_os,
                "os_label": SUPPORTED_AGENT_OS[resolved_os]["label"],
                "installer": gui_meta,
                "installers": installers,
                "message": gui_reason,
            }

        effective_urls = resolve_agent_download_urls(clean_server, custom_urls)
        resolved_download_url = effective_urls[resolved_os]
        script_filename, script_content, one_line = render_upgrade_script(
            os_key=resolved_os,
            download_url=resolved_download_url,
            server_url=clean_server,
        )
        reason = remote_upgrade_fallback_reason or (
            "该节点为历史旧版 Agent，尚未内置远程自升级接口，请在对应电脑执行一次原地升级命令（无需重新配对，保留原节点凭据与令牌，升级完成后即可支持后续远程一键升级）"
            if agent_online
            else "该节点当前离线，请在对应电脑执行一次原地升级命令以更新并拉起守护进程（无需重新配对，保留原节点凭据与令牌）"
        )
        return {
            "ok": True,
            "mode": "in_place_script",
            "node_id": node_id,
            "node_name": node_name,
            "previous_version": current_ver,
            "target_version": CURRENT_AGENT_VERSION,
            "os_key": resolved_os,
            "os_label": SUPPORTED_AGENT_OS[resolved_os]["label"],
            "package_url": f"{clean_server}/api/ops/agent/package?os={resolved_os}",
            "script_filename": script_filename,
            "script_content": script_content,
            "one_line_command": one_line,
            "message": reason,
        }

    def _can_manage_node(self, actor: User, node: ExecutorNode) -> bool:
        return actor.role == "admin" or node.owner_user_id == actor.id

    def revoke_node(self, actor: User, node_id: str) -> dict[str, Any]:
        relay_bus = getattr(self.app.state, "relay_bus", None)
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            node = db.get(ExecutorNode, node_id)
            if not node or node.transport_mode != "agent_relay":
                raise HTTPException(404, "执行节点不存在")
            if not self._can_manage_node(actor, node):
                raise HTTPException(403, "无权吊销该执行节点")
            node.secret_hash = None
            node.status = "revoked"
            was_default = bool(getattr(node, "is_default", False))
            node.is_default = False
            node.revoked_at = now()
            node.updated_at = now()
            if was_default:
                self._promote_default_node_if_needed(db, node.owner_user_id, exclude_node_id=node.id)
            for cmd in db.scalars(
                select(AgentCommand).where(AgentCommand.node_id == node.id, AgentCommand.status.in_(("queued", "leased")))
            ):
                cmd.status = "expired"
                cmd.finished_at = now()
                cmd.updated_at = now()
            for att in db.scalars(
                select(PublishAttempt).where(PublishAttempt.node_id == node.id, PublishAttempt.state == "QUEUED")
            ):
                if not getattr(att, "node_name_snapshot", None):
                    att.node_name_snapshot = node.name
                att.node_id = None
                att.state = "WAITING_CLIENT_ONLINE"
                att.error_class = "NODE_REVOKED"
                att.error_message = "原执行节点已解绑吊销，等待其他在线本机执行端接管或重新配对"
                att.updated_at = now()
                t = db.get(PublishTarget, att.target_id)
                if t:
                    t.status = "WAITING_CLIENT_ONLINE"
            self._log_action(
                db,
                actor_id=actor.id,
                node_id=node.id,
                account_id=None,
                action_type="revoke_node",
                tool_name="local_node_revoke",
                arguments={"node_id": node.id},
                res=VcatActionResult(action_id=uid(), ok=True, status="SUCCEEDED", payload={"revoked": True}),
                duration_ms=0,
            )
            db.commit()
            result = _node_dict(node)
        if relay_bus:
            relay_bus.notify_command(node_id)
        return result

    def delete_node(self, actor: User, node_id: str) -> dict[str, Any]:
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            node = db.get(ExecutorNode, node_id)
            if not node or node.transport_mode != "agent_relay":
                raise HTTPException(404, "执行节点不存在")
            if not self._can_manage_node(actor, node):
                raise HTTPException(403, "无权移除该执行节点")
            eff = _node_dict(node)["status"]
            if eff not in ("revoked", "offline"):
                raise HTTPException(409, "在线节点请先执行「解绑吊销」后再移除")

            ts = now()
            node_name = node.name
            node_owner_id = node.owner_user_id
            was_default = bool(getattr(node, "is_default", False))

            # Decouple business accounts from this node while preserving all accounts, IP bindings and history
            linked_accs = list(db.scalars(select(PlatformAccount).where(PlatformAccount.node_id == node.id)))
            detached_accounts = 0
            for acc in linked_accs:
                if not acc.owner_user_id:
                    acc.owner_user_id = node_owner_id or acc.bound_by or actor.id
                acc.node_id = None
                acc.updated_at = ts
                if acc.active:
                    detached_accounts += 1

            # Preserve node name snapshot on historical attempts and detach QUEUED attempts for failover
            for att in db.scalars(select(PublishAttempt).where(PublishAttempt.node_id == node.id)):
                if not getattr(att, "node_name_snapshot", None):
                    att.node_name_snapshot = node_name
                if att.state == "QUEUED":
                    att.node_id = None
                    att.state = "WAITING_CLIENT_ONLINE"
                    att.error_class = "NODE_REMOVED"
                    att.error_message = "原执行节点已移除，等待您的其他在线本机执行端自动接管"
                    att.updated_at = ts
                    t = db.get(PublishTarget, att.target_id)
                    if t:
                        t.status = "WAITING_CLIENT_ONLINE"

            for cmd in db.scalars(
                select(AgentCommand).where(AgentCommand.node_id == node.id, AgentCommand.status.in_(("queued", "leased")))
            ):
                cmd.status = "expired"
                cmd.finished_at = ts
                cmd.updated_at = ts

            if was_default:
                self._promote_default_node_if_needed(db, node_owner_id, exclude_node_id=node.id)

            self._log_action(
                db,
                actor_id=actor.id,
                node_id=node.id,
                account_id=None,
                action_type="delete_node",
                tool_name="local_node_delete",
                arguments={"node_id": node.id, "detached_accounts": detached_accounts},
                res=VcatActionResult(
                    action_id=uid(),
                    ok=True,
                    status="SUCCEEDED",
                    payload={"deleted": True, "detached_accounts": detached_accounts},
                ),
                duration_ms=0,
            )
            db.delete(node)
            db.commit()
            msg = (
                f"已移除节点「{node_name}」，保留 {detached_accounts} 个业务账号及全部历史数据；后续在任意已部署本机执行端的电脑上即可继续操作。"
                if detached_accounts > 0
                else f"已移除节点「{node_name}」。"
            )
            return {
                "ok": True,
                "deleted_node_id": node_id,
                "detached_accounts": detached_accounts,
                "message": msg,
            }

    # ---------- Accounts & Binding ----------

    def _can_access_account(
        self, db, actor: User, acc: PlatformAccount, node: ExecutorNode | None,
        *, write=False,
    ) -> bool:
        if acc.platform == "GongZhongHao" and acc.owner_user_id:
            if acc.source == "user_wechat_settings":
                return acc.owner_user_id == actor.id
            if actor.role != "admin":
                return acc.owner_user_id == actor.id
        if actor.role == "admin":
            return True
        if acc.ip_id and not active_ip(db.get(Record, acc.ip_id)):
            return False
        owner_id = acc.owner_user_id or (node.owner_user_id if node else None) or acc.bound_by
        return can_access_owner(db, actor, owner_id, write=write)

    def _can_access_target(self, db, actor: User, target: PublishTarget | None, *, write=False) -> bool:
        if not target:
            return actor.role == "admin"
        schedule = db.get(Record, target.schedule_id)
        owner_id = target.created_by or (schedule.owner_id if schedule else None)
        return (not target.ip_id or active_ip(db.get(Record, target.ip_id))) and can_access_owner(
            db, actor, owner_id, write=write,
        )

    def _can_access_post(self, db, actor: User, post: PublishedPost, account, node, *, write=False) -> bool:
        if actor.role == "admin":
            return True
        if post.ip_id and not active_ip(db.get(Record, post.ip_id)):
            return False
        if post.target_id:
            return self._can_access_target(db, actor, db.get(PublishTarget, post.target_id), write=write)
        return bool(account and self._can_access_account(db, actor, account, node, write=write))

    def _fetch_all_remote_accounts(
        self,
        actor: User,
        node_id: str | None = None,
        *,
        on_page: Callable[[int, int, int | None], None] | None = None,
    ) -> tuple[ExecutorNode, list[dict[str, Any]], bool]:
        items: list[dict[str, Any]] = []
        seen_uids: set[str] = set()
        resolved_node: ExecutorNode | None = None
        is_complete = True
        page = 1
        page_size = 100
        while page <= 50:
            node, res = self._execute_mcp(
                actor=actor,
                node_id=node_id,
                account_id=None,
                action_type="sync_accounts",
                tool_name="vcat_list_accounts",
                arguments={"page": page, "pageSize": page_size},
                requires_rate_limit=False,
            )
            resolved_node = node
            if not res.ok:
                raise HTTPException(502, res.error_message or "同步账号失败")
            payload = res.payload if isinstance(res.payload, dict) else {}
            batch = payload.get("list") or payload.get("accounts") or []
            if not isinstance(batch, list):
                batch = []
            for raw in batch:
                if not isinstance(raw, dict) or not raw.get("uid"):
                    continue
                v_uid = str(raw["uid"])
                if v_uid in seen_uids:
                    continue
                seen_uids.add(v_uid)
                items.append(raw)
            total_remote = payload.get("total")
            if on_page is not None:
                on_page(page, len(items), int(total_remote) if total_remote is not None else None)
            if len(batch) < page_size:
                is_complete = total_remote is None or len(items) >= int(total_remote)
                break
            if total_remote is not None and len(items) >= int(total_remote):
                is_complete = True
                break
            if page == 50:
                is_complete = False
                break
            page += 1
        assert resolved_node is not None
        return resolved_node, items, is_complete

    def _upsert_platform_accounts(
        self,
        db,
        *,
        node: ExecutorNode,
        actor: User,
        items: list[dict[str, Any]],
        default_source: str = "agent_sync",
        mark_missing: bool = True,
        allow_revive_deleted: bool = False,
        status_source: str = "manual_sync",
    ) -> tuple[int, int]:
        returned_uids: set[str] = set()
        seen_batch_keys: set[tuple[str, str]] = set()
        synced = 0
        owner_id = node.owner_user_id or actor.id
        for raw in items:
            if not isinstance(raw, dict) or not raw.get("uid"):
                continue
            v_uid = str(raw["uid"]).strip()
            if not v_uid:
                continue
            plat_code = str(raw.get("platform") or "").strip()
            plat_norm = self._normalize_platform_key(plat_code)
            batch_key = (plat_norm, v_uid)
            if batch_key in seen_batch_keys:
                continue
            seen_batch_keys.add(batch_key)
            returned_uids.add(v_uid)
            # Deduplicate by (owner_user_id, normalized_platform, vendor_uid) across all user devices,
            # falling back to legacy (node_id, vendor_uid) so existing accounts merge cleanly without duplicates.
            existing = None
            if owner_id:
                owner_candidates = db.scalars(
                    select(PlatformAccount).where(
                        PlatformAccount.owner_user_id == owner_id,
                        PlatformAccount.vendor_uid == v_uid,
                    )
                ).all()
                if owner_candidates:
                    existing = next(
                        (
                            c for c in owner_candidates
                            if not plat_norm or self._normalize_platform_key(c.platform) == plat_norm
                        ),
                        owner_candidates[0],
                    )
            if not existing:
                node_candidates = db.scalars(
                    select(PlatformAccount).where(
                        PlatformAccount.node_id == node.id,
                        PlatformAccount.vendor_uid == v_uid,
                    )
                ).all()
                if node_candidates:
                    existing = next(
                        (
                            c for c in node_candidates
                            if not plat_norm or self._normalize_platform_key(c.platform) == plat_norm
                        ),
                        node_candidates[0],
                    )
            if not existing:
                soft_deleted_stmt = select(PlatformAccount).where(
                    PlatformAccount.vendor_uid == v_uid,
                    PlatformAccount.active.is_(False),
                    PlatformAccount.account_status == "deleted",
                )
                if owner_id:
                    soft_deleted_stmt = soft_deleted_stmt.where(PlatformAccount.owner_user_id == owner_id)
                else:
                    soft_deleted_stmt = soft_deleted_stmt.where(PlatformAccount.node_id == node.id)
                if plat_code:
                    soft_deleted_stmt = soft_deleted_stmt.where(PlatformAccount.platform == plat_code)
                soft_deleted_row = db.scalar(soft_deleted_stmt)
                if soft_deleted_row:
                    if not allow_revive_deleted:
                        continue
                    existing = soft_deleted_row
            if (
                existing
                and not existing.active
                and ((existing.account_status or "") == "deleted" or existing.deleted_at)
                and not allow_revive_deleted
            ):
                continue
            plat_name = str(raw.get("platformName") or PLATFORM_CN_MAP.get(plat_code, plat_code))
            raw_nickname = str(raw.get("nickname") or "").strip()
            if (
                plat_code == "GongZhongHao"
                and owner_id
                and raw_nickname
                and (not existing or existing.source not in ("wechat_api", "user_wechat_settings"))
            ):
                dup_wx = db.scalars(
                    select(PlatformAccount).where(
                        PlatformAccount.owner_user_id == owner_id,
                        PlatformAccount.platform == "GongZhongHao",
                        PlatformAccount.active.is_(True),
                        PlatformAccount.source.in_(("wechat_api", "user_wechat_settings")),
                    )
                ).all()
                if any((row.nickname or "").strip().lower() == raw_nickname.lower() for row in dup_wx):
                    if existing and existing.active:
                        existing.active = False
                        existing.account_status = "removed"
                        existing.removed_at = now()
                        existing.updated_at = now()
                    continue
            raw_tags = raw.get("tags") if isinstance(raw.get("tags"), list) else []
            tags_clean = [str(t.get("name") if isinstance(t, dict) else t).strip() for t in raw_tags if str(t.get("name") if isinstance(t, dict) else t).strip()]
            group_name = str(raw.get("groupName") or "").strip() or None
            remark = str(raw.get("remark") or "").strip()
            fans_total = clean_metric_number(raw.get("fansTotal"))
            if existing:
                if not self._can_access_account(db, actor, existing, node, write=True):
                    continue
                if not existing.owner_user_id:
                    existing.owner_user_id = owner_id
                existing.node_id = node.id
                if not existing.source:
                    existing.source = default_source
                existing.platform = plat_code or existing.platform
                existing.platform_name = plat_name or existing.platform_name
                existing.nickname = str(raw.get("nickname") or existing.nickname)
                existing.avatar = raw.get("avatar") or existing.avatar
                if group_name is not None:
                    existing.group_name = group_name
                if tags_clean or raw.get("tags") is not None:
                    existing.tags_json = tags_clean
                if remark or raw.get("remark") is not None:
                    existing.remark = remark
                if fans_total is not None:
                    existing.fans_total = fans_total
                ts_sync = now()
                raw_login_status = str(raw.get("loginStatus") or existing.login_status or "").strip()
                if raw_login_status:
                    _apply_account_login_status(
                        existing, raw_login_status, source=status_source, checked_at=ts_sync
                    )
                    if status_source == "relogin_poll" and not _is_login_expired(raw_login_status):
                        existing.last_active_probe_at = ts_sync
                else:
                    existing.login_checked_at = ts_sync
                existing.active = True
                if (existing.account_status or "active") != "disabled":
                    existing.account_status = "active"
                if allow_revive_deleted:
                    existing.deleted_at = None
                existing.removed_at = None
                existing.updated_at = ts_sync
            else:
                ts_sync = now()
                init_login_status = str(raw.get("loginStatus") or "未知")
                db.add(
                    PlatformAccount(
                        id=uid(),
                        node_id=node.id,
                        promoter_account_id=None,
                        vendor_uid=v_uid,
                        owner_user_id=node.owner_user_id or actor.id,
                        platform=plat_code,
                        platform_name=plat_name,
                        nickname=str(raw.get("nickname") or v_uid),
                        avatar=raw.get("avatar"),
                        source=default_source,
                        group_name=group_name,
                        tags_json=tags_clean,
                        remark=remark,
                        fans_total=fans_total,
                        login_status=init_login_status,
                        login_checked_at=ts_sync,
                        last_active_probe_at=ts_sync if (status_source == "relogin_poll" and not _is_login_expired(init_login_status)) else None,
                        login_status_source=status_source,
                        login_expired_at=ts_sync if _is_login_expired(init_login_status) else None,
                        account_status="active",
                        bound_by=actor.id,
                    )
                )
                db.flush()
            synced += 1

        removed_count = 0
        if mark_missing:
            stale_stmt = select(PlatformAccount).where(
                PlatformAccount.active.is_(True),
                PlatformAccount.node_id == node.id,
            )
            for stale in db.scalars(stale_stmt):
                if stale.vendor_uid not in returned_uids and self._can_access_account(db, actor, stale, node, write=True):
                    stale.active = False
                    stale.account_status = "removed"
                    stale.removed_at = now()
                    stale.login_status = "已在发布端移除"
                    stale.ip_id = None
                    stale.team_id = None
                    stale.updated_at = now()
                    removed_count += 1
        return synced, removed_count

    def _upsert_post_snapshot(
        self,
        db,
        *,
        p: dict[str, Any],
        default_platform: str,
        account_id: str | None,
        ip_id: str | None,
        vendor_uid: str,
        today: str,
    ) -> PublishedPost | None:
        if not isinstance(p, dict) or not p.get("postId"):
            return None
        plat = str(p.get("platform") or default_platform or "")
        pid = str(p["postId"])
        row = db.scalar(
            select(PublishedPost).where(
                PublishedPost.platform == plat,
                PublishedPost.vendor_uid == vendor_uid,
                PublishedPost.vendor_post_id == pid,
            )
        )
        if not row:
            row = PublishedPost(
                id=uid(),
                platform=plat,
                account_id=account_id,
                ip_id=ip_id,
                vendor_uid=vendor_uid,
                vendor_post_id=pid,
            )
            db.add(row)
            db.flush()
        else:
            if account_id and not row.account_id:
                row.account_id = account_id
            if ip_id and not row.ip_id:
                row.ip_id = ip_id
        row.title = str(p.get("title") or "")
        row.desc = p.get("desc")
        row.cover_url = p.get("cover")
        row.url = p.get("url")
        row.publish_status = str(p.get("publishStatus") or "published")
        row.post_time_utc = str(p.get("postTime") or "")
        row.last_synced_at = now()

        snap = db.scalar(
            select(MetricSnapshot).where(
                MetricSnapshot.subject_type == "post",
                MetricSnapshot.subject_id == row.id,
                MetricSnapshot.observed_date == today,
                MetricSnapshot.metric_type == "cumulative",
            )
        )
        mvals = {
            "views": clean_metric_number(p.get("view")),
            "likes": clean_metric_number(p.get("like")),
            "comments": clean_metric_number(p.get("comment")),
            "forwards": clean_metric_number(p.get("forward")),
            "favorites": clean_metric_number(p.get("favorite") if p.get("favorite") is not None else p.get("love")),
            "fans_add": clean_metric_number(p.get("fansAdd")),
            "full_view_rate": clean_metric_number(p.get("fullView"), as_float=True),
            "avg_view_sec": clean_metric_number(p.get("viewTime"), as_float=True),
        }
        if snap:
            for k, v in mvals.items():
                setattr(snap, k, v)
            snap.updated_at = now()
        else:
            db.add(
                MetricSnapshot(
                    id=uid(),
                    subject_type="post",
                    subject_id=row.id,
                    ip_id=ip_id,
                    observed_date=today,
                    metric_type="cumulative",
                    **mvals,
                )
            )
        return row

    def _upsert_account_stats_snapshot(
        self,
        db,
        *,
        account_id: str,
        ip_id: str | None,
        today: str,
        total: dict[str, Any] | None = None,
        daily: list[dict[str, Any]] | None = None,
    ) -> None:
        if total:
            snap = db.scalar(
                select(MetricSnapshot).where(
                    MetricSnapshot.subject_type == "account",
                    MetricSnapshot.subject_id == account_id,
                    MetricSnapshot.observed_date == today,
                    MetricSnapshot.metric_type == "cumulative",
                )
            )
            vals = {
                "fans_total": clean_metric_number(total.get("fans")),
                "likes": clean_metric_number(total.get("like")),
                "favorites": clean_metric_number(total.get("favorite")),
            }
            if snap:
                for k, v in vals.items():
                    if v is not None:
                        setattr(snap, k, v)
                snap.updated_at = now()
            else:
                db.add(
                    MetricSnapshot(
                        id=uid(),
                        subject_type="account",
                        subject_id=account_id,
                        ip_id=ip_id,
                        observed_date=today,
                        metric_type="cumulative",
                        **vals,
                    )
                )
        for d in daily or []:
            if not isinstance(d, dict) or not d.get("date"):
                continue
            obs = str(d["date"])[:10]
            dsnap = db.scalar(
                select(MetricSnapshot).where(
                    MetricSnapshot.subject_type == "account",
                    MetricSnapshot.subject_id == account_id,
                    MetricSnapshot.observed_date == obs,
                    MetricSnapshot.metric_type == "daily_delta",
                )
            )
            dvals = {
                "views": clean_metric_number(d.get("view")),
                "likes": clean_metric_number(d.get("like")),
                "comments": clean_metric_number(d.get("comment")),
                "forwards": clean_metric_number(d.get("forward")),
                "favorites": clean_metric_number(d.get("favorite")),
                "fans_total": clean_metric_number(d.get("fansTotal")),
                "fans_add": clean_metric_number(d.get("fansAdd")),
            }
            if dsnap:
                for k, v in dvals.items():
                    setattr(dsnap, k, v)
                dsnap.updated_at = now()
            else:
                db.add(
                    MetricSnapshot(
                        id=uid(),
                        subject_type="account",
                        subject_id=account_id,
                        ip_id=ip_id,
                        observed_date=obs,
                        metric_type="daily_delta",
                        **dvals,
                    )
                )

    def _wechat_creds_for_account(
        self,
        db,
        acc: PlatformAccount | None,
        *,
        fallback_owner: User | None = None,
    ) -> dict[str, Any]:
        owner = db.get(User, acc.owner_user_id) if (acc and acc.owner_user_id) else None
        if owner is None and acc and acc.bound_by:
            owner = db.get(User, acc.bound_by)
        if owner is None and fallback_owner is not None:
            owner = fallback_owner
        is_non_admin_owner = bool(owner and owner.role != "admin")

        cred_row = db.get(Record, f"wechat-cred-{acc.id}") if acc else None
        cp = (cred_row.payload or {}) if (cred_row and isinstance(cred_row.payload, dict)) else {}
        acc_app_id = str(cp.get("app_id") or "").strip()
        acc_secret = self.app.state.secrets.decrypt(cp.get("app_secret_encrypted", ""))
        acc_author = str(cp.get("author") or "").strip()

        # Non-admin accounts strictly isolate credentials to that user's own personal config (never inherit admin system settings)
        if is_non_admin_owner and owner is not None:
            from ..personal_wechat import resolve_user_wechat_item_for_account
            pp = resolve_user_wechat_item_for_account(db, owner.id, acc.id if acc else None) or {}
            cp_enabled = cp.get("enabled", True) is not False
            p_enabled = bool(pp.get("enabled", True))
            p_app_id = str(pp.get("app_id") or "").strip() if p_enabled else ""
            p_secret = self.app.state.secrets.decrypt(pp.get("app_secret_encrypted", "")) if p_enabled else ""
            p_author = str(pp.get("author") or "").strip()
            p_certified = bool(pp.get("enable_freepublish"))
            p_comment = bool(pp.get("need_open_comment"))

            if acc_app_id and acc_secret and cp_enabled:
                return {
                    "app_id": acc_app_id,
                    "app_secret": acc_secret,
                    "app_id_masked": _mask_app_id(acc_app_id),
                    "author": acc_author or p_author,
                    "certified": bool(cp.get("certified")),
                    "need_open_comment": bool(cp.get("need_open_comment")) if "need_open_comment" in cp else p_comment,
                    "configured": True,
                    "source": "personal" if (acc and acc.source == "user_wechat_settings") else "account",
                }
            if acc and acc.source == "user_wechat_settings" and not cp_enabled:
                return {
                    "app_id": "",
                    "app_secret": "",
                    "app_id_masked": _mask_app_id(acc_app_id),
                    "author": acc_author,
                    "certified": bool(cp.get("certified")),
                    "need_open_comment": bool(cp.get("need_open_comment")),
                    "configured": False,
                    "source": "none",
                }
            if p_app_id and p_secret:
                return {
                    "app_id": p_app_id,
                    "app_secret": p_secret,
                    "app_id_masked": _mask_app_id(p_app_id),
                    "author": acc_author or p_author,
                    "certified": bool(cp.get("certified")) if "certified" in cp else p_certified,
                    "need_open_comment": bool(cp.get("need_open_comment")) if "need_open_comment" in cp else p_comment,
                    "configured": True,
                    "source": "personal",
                }
            return {
                "app_id": "",
                "app_secret": "",
                "app_id_masked": _mask_app_id(acc_app_id or p_app_id),
                "author": acc_author or p_author,
                "certified": bool(cp.get("certified")) if "certified" in cp else p_certified,
                "need_open_comment": bool(cp.get("need_open_comment")) if "need_open_comment" in cp else p_comment,
                "configured": False,
                "source": "none",
            }

        # Admin-owned or legacy unowned accounts may inherit system-level WeChat settings
        sys_cfg = self._settings(db).get("wechat") or {}
        sys_enabled = bool(sys_cfg.get("enabled", True))
        sys_app_id = str(sys_cfg.get("app_id") or "").strip() if sys_enabled else ""
        sys_secret = self.app.state.secrets.decrypt(sys_cfg.get("app_secret_encrypted", "")) if sys_enabled else ""
        sys_author = str(sys_cfg.get("author") or "").strip()
        sys_certified = bool(sys_cfg.get("enable_freepublish"))
        sys_comment = bool(sys_cfg.get("need_open_comment"))

        if acc_app_id and acc_secret:
            return {
                "app_id": acc_app_id,
                "app_secret": acc_secret,
                "app_id_masked": _mask_app_id(acc_app_id),
                "author": acc_author or sys_author,
                "certified": bool(cp.get("certified")),
                "need_open_comment": bool(cp.get("need_open_comment")) if "need_open_comment" in cp else sys_comment,
                "configured": True,
                "source": "account",
            }
        if sys_app_id and sys_secret:
            return {
                "app_id": sys_app_id,
                "app_secret": sys_secret,
                "app_id_masked": _mask_app_id(sys_app_id),
                "author": acc_author or sys_author,
                "certified": bool(cp.get("certified")) if "certified" in cp else sys_certified,
                "need_open_comment": bool(cp.get("need_open_comment")) if "need_open_comment" in cp else sys_comment,
                "configured": True,
                "source": "system",
            }
        return {
            "app_id": "",
            "app_secret": "",
            "app_id_masked": _mask_app_id(acc_app_id or sys_app_id),
            "author": acc_author or sys_author,
            "certified": bool(cp.get("certified")) if "certified" in cp else sys_certified,
            "need_open_comment": bool(cp.get("need_open_comment")) if "need_open_comment" in cp else sys_comment,
            "configured": False,
            "source": "none",
        }

    def upsert_wechat_account(
        self,
        actor: User,
        *,
        account_id: str | None,
        nickname: str,
        app_id: str = "",
        app_secret: str = "",
        author: str = "",
        certified: bool = False,
        need_open_comment: bool = False,
        remark: str = "",
        ip_id: str | None = None,
        verify: bool = True,
    ) -> dict[str, Any]:
        clean_name = (nickname or "").strip()
        if not clean_name:
            raise HTTPException(422, "请填写公众号名称")
        clean_app_id = (app_id or "").strip()
        clean_secret = (app_secret or "").strip()
        clean_author = (author or "").strip()[:8]
        clean_remark = (remark or "").strip()[:200]
        clean_ip_id = (ip_id or "").strip() or None

        with self.Session() as db:
            if not has_feature(db, actor, "ops-accounts"):
                raise HTTPException(403, "当前角色没有账号与授权管理权限")
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            if clean_ip_id:
                require_ip(db, actor, clean_ip_id)
            if account_id:
                acc = db.get(PlatformAccount, account_id)
                if not acc or not acc.active or acc.platform != "GongZhongHao":
                    raise HTTPException(404, "公众号账号不存在")
                if not self._can_manage_account(db, actor, acc, None):
                    raise HTTPException(403, "无权修改该公众号账号")
                cred_row = db.get(Record, f"wechat-cred-{acc.id}")
                prev_cp = dict(cred_row.payload or {}) if (cred_row and isinstance(cred_row.payload, dict)) else {}
            else:
                acc = None
                existing_wx = db.scalars(
                    select(PlatformAccount).where(
                        PlatformAccount.owner_user_id == actor.id,
                        PlatformAccount.platform == "GongZhongHao",
                        PlatformAccount.active.is_(True),
                    )
                ).all()
                if clean_app_id:
                    acc = next((row for row in existing_wx if (row.vendor_uid or "").strip() == clean_app_id), None)
                if acc is None:
                    acc = next(
                        (
                            row for row in existing_wx
                            if (row.nickname or "").strip().lower() == clean_name.lower()
                            and row.source == "user_wechat_settings"
                        ),
                        None,
                    )
                if acc is not None:
                    acc.node_id = None
                    if acc.source not in ("user_wechat_settings", "wechat_api"):
                        acc.source = "wechat_api"
                    cred_row = db.get(Record, f"wechat-cred-{acc.id}")
                    prev_cp = dict(cred_row.payload or {}) if (cred_row and isinstance(cred_row.payload, dict)) else {}
                else:
                    acc = PlatformAccount(
                        id=uid(),
                        node_id=None,
                        promoter_account_id=None,
                        owner_user_id=actor.id,
                        vendor_uid=f"wxmp_{clean_app_id or uid()[:10]}",
                        platform="GongZhongHao",
                        platform_name="公众号",
                        nickname=clean_name,
                        source="wechat_api",
                        remark=clean_remark,
                        team_id=actor.team_id,
                        ip_id=clean_ip_id,
                        bound_by=actor.id,
                        login_status="待测试",
                        account_status="active",
                        active=True,
                    )
                    db.add(acc)
                    db.flush()
                    cred_row = None
                    prev_cp = {}

            acc.nickname = clean_name
            acc.remark = clean_remark
            if clean_ip_id is not None:
                acc.ip_id = clean_ip_id
            if clean_app_id:
                acc.vendor_uid = clean_app_id

            next_cp = {
                **prev_cp,
                "account_id": acc.id,
                "author": clean_author,
                "certified": bool(certified),
                "need_open_comment": bool(need_open_comment),
            }
            if clean_app_id:
                next_cp["app_id"] = clean_app_id
            elif account_id and not clean_app_id and not clean_secret:
                # Allow switching back to system default credentials if user explicitly cleared app_id
                next_cp.pop("app_id", None)
                next_cp.pop("app_secret_encrypted", None)
            if clean_secret:
                next_cp["app_secret_encrypted"] = self.app.state.secrets.encrypt(clean_secret)

            if cred_row:
                cred_row.payload = next_cp
                cred_row.updated_at = now()
            else:
                db.add(Record(
                    id=f"wechat-cred-{acc.id}",
                    kind=WECHAT_CRED_KIND,
                    ip_id=acc.ip_id,
                    owner_id=acc.owner_user_id or actor.id,
                    payload=next_cp,
                ))
            db.flush()

            resolved = self._wechat_creds_for_account(db, acc)
            saved_account_id = acc.id
            if not resolved["configured"]:
                acc.login_status = "待配置密钥"
                acc.is_verified = False
            elif not verify:
                acc.login_status = acc.login_status if acc.login_status == "API已连通" else "已配置待测"

            acc.updated_at = now()
            db.add(Record(
                kind="audit",
                owner_id=actor.id,
                payload={"actor": actor.name or actor.username, "action": "配置微信公众号官方API账号", "object_id": acc.id},
            ))
            db.commit()
            base_item = _account_dict(acc, None)

        verify_note = None
        if verify and resolved["configured"]:
            # Run external WeChat API verification outside any SQLite session/transaction.
            vres = verify_official_account(app_id=resolved["app_id"], app_secret=resolved["app_secret"])
            with self.Session() as db2:
                db2.connection().exec_driver_sql("BEGIN IMMEDIATE")
                acc2 = db2.get(PlatformAccount, saved_account_id)
                if acc2:
                    acc2.last_verified_at = now()
                    if vres.ok:
                        acc2.login_status = "API已连通"
                        acc2.is_verified = True
                        acc2.verify_summary_json = {"ok": True, "draft_count": vres.draft_count, "source": resolved["source"]}
                    else:
                        acc2.login_status = "API异常"
                        acc2.is_verified = False
                        acc2.verify_summary_json = {"ok": False, "error": vres.error_message, "ip_hint": vres.ip_hint}
                        verify_note = vres.error_message
                    acc2.updated_at = now()
                    db2.commit()
                    base_item = _account_dict(acc2, None)

        base_item.update(
            node_name="服务端直连微信官方 API",
            node_status="online",
            wechat_configured=resolved["configured"],
            wechat_certified=resolved["certified"],
            wechat_author=resolved["author"],
            wechat_app_id_masked=resolved["app_id_masked"],
            wechat_cred_source=resolved["source"],
            wechat_need_open_comment=resolved["need_open_comment"],
            verify_warning=verify_note,
        )
        return base_item

    def verify_wechat_account(self, actor: User, account_id: str) -> dict[str, Any]:
        with self.Session() as db:
            acc = db.get(PlatformAccount, account_id)
            if not acc or not acc.active or acc.platform != "GongZhongHao":
                raise HTTPException(404, "公众号账号不存在")
            if not self._can_access_account(db, actor, acc, None, write=True):
                raise HTTPException(403, "没有此公众号账号的操作权限")
            creds = self._wechat_creds_for_account(db, acc)
        if not creds["configured"]:
            raise HTTPException(409, "尚未配置公众号 AppID/AppSecret，请先在账号配置或「系统设置 → 微信公众号」中填写")
        vres = verify_official_account(app_id=creds["app_id"], app_secret=creds["app_secret"])
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            acc = db.get(PlatformAccount, account_id)
            acc.last_verified_at = now()
            if vres.ok:
                acc.login_status = "API已连通"
                acc.is_verified = True
                acc.verify_summary_json = {"ok": True, "draft_count": vres.draft_count, "source": creds["source"]}
            else:
                acc.login_status = "API异常"
                acc.is_verified = False
                acc.verify_summary_json = {"ok": False, "error": vres.error_message, "ip_hint": vres.ip_hint}
            acc.updated_at = now()
            db.commit()
        if not vres.ok:
            raise HTTPException(502, vres.error_message or "公众号接口连通校验失败")
        return {"ok": True, "draft_count": vres.draft_count, "source": creds["source"], "certified": creds["certified"]}

    def list_accounts(
        self,
        actor: User,
        ip_id: str = "",
        include_removed: bool = False,
        availability_status: str = "",
        unbound_only: bool = False,
    ) -> list[dict[str, Any]]:
        relay_bus = getattr(self.app.state, "relay_bus", None)
        with self.Session() as db:
            if ip_id:
                require_ip(db, actor, ip_id)
            nodes = {n.id: n for n in db.scalars(select(ExecutorNode))}
            users = {u.id: u for u in db.scalars(select(User))}
            stmt = select(PlatformAccount)
            if not include_removed:
                stmt = stmt.where(PlatformAccount.active.is_(True))
            if unbound_only:
                stmt = stmt.where(PlatformAccount.ip_id.is_(None))
            rows = list(db.scalars(stmt.order_by(PlatformAccount.updated_at.desc())))
            result = []
            for a in rows:
                if ip_id and a.ip_id != ip_id:
                    continue
                is_wx = a.platform == "GongZhongHao"
                node = None if is_wx else self._resolve_display_node(a, nodes, actor=actor)
                access_node = (
                    self._resolve_display_node(a, nodes, actor=actor)
                    if (is_wx and not a.owner_user_id)
                    else node
                )
                if self._can_access_account(db, actor, a, access_node):
                    active_poll = bool(relay_bus and node and relay_bus.is_long_polling(node.id))
                    item = _account_dict(a, node, active_poll=active_poll)
                    owner_id = a.owner_user_id or (access_node.owner_user_id if access_node else None) or a.bound_by
                    owner = users.get(owner_id) if owner_id else None
                    can_operate_node = bool(
                        actor.role == "admin"
                        or owner_id == actor.id
                        or (access_node and access_node.owner_user_id == actor.id)
                    )
                    item["effective_node_id"] = None if is_wx else (node.id if node else None)
                    item["owner_user_id"] = owner_id
                    item["node_owner_user_id"] = None if is_wx else (node.owner_user_id if node else None)
                    item["owner_name"] = (owner.name or owner.username) if owner else None
                    item["can_manage"] = self._can_manage_account(db, actor, a, access_node)
                    item["can_operate_node"] = can_operate_node
                    item["can_remove"] = can_operate_node
                    if is_wx:
                        wx_creds = self._wechat_creds_for_account(db, a)
                        item["node_id"] = None
                        item["node_name"] = "服务端直连微信官方 API"
                        item["node_status"] = "online"
                        item["wechat_configured"] = wx_creds["configured"]
                        item["wechat_certified"] = wx_creds["certified"]
                        item["wechat_author"] = wx_creds["author"]
                        item["wechat_app_id_masked"] = wx_creds["app_id_masked"]
                        item["wechat_cred_source"] = wx_creds["source"]
                        item["wechat_need_open_comment"] = wx_creds["need_open_comment"]
                    if availability_status and item["availability_status"] != availability_status:
                        continue
                    result.append(item)
            if not include_removed:
                wx_indices = [idx for idx, it in enumerate(result) if it.get("platform") == "GongZhongHao"]
                if len(wx_indices) > 1:
                    wx_ranked = sorted(
                        wx_indices,
                        key=lambda idx: (
                            0 if result[idx].get("wechat_configured") else 1,
                            0 if result[idx].get("source") in ("user_wechat_settings", "wechat_api") else 1,
                            0 if result[idx].get("is_verified") else 1,
                            idx,
                        ),
                    )
                    seen_wx: dict[tuple[str, str], str] = {}
                    drop_indices: set[int] = set()
                    for idx in wx_ranked:
                        it = result[idx]
                        owner_key = str(it.get("owner_user_id") or "")
                        norm_name = str(it.get("nickname") or "").strip().lower()
                        app_id_val = str(it.get("wechat_app_id_masked") or "").strip()
                        dedup_key = (owner_key, norm_name)
                        if norm_name and dedup_key in seen_wx:
                            prev_app = seen_wx[dedup_key]
                            if (
                                (app_id_val and app_id_val == prev_app)
                                or not it.get("wechat_configured")
                                or it.get("source") not in ("user_wechat_settings", "wechat_api")
                            ):
                                drop_indices.add(idx)
                                continue
                        elif norm_name:
                            seen_wx[dedup_key] = app_id_val
                    if drop_indices:
                        result = [it for idx, it in enumerate(result) if idx not in drop_indices]
            return result

    def _schedule_account_error(self, db, actor, account, node, ip_id, platform_code):
        if not account or not account.active:
            return 404, "发布账号已移除或不存在"
        if not self._can_access_account(db, actor, account, node, write=True):
            return 403, "没有此平台账号的操作权限"
        if node and actor.role != "admin" and node.owner_user_id != actor.id and account.owner_user_id != actor.id:
            return 403, "只能使用本人绑定的本机执行端账号"
        if account.platform != platform_code:
            return 422, "所选账号与发布平台不一致"
        relay_bus = getattr(self.app.state, "relay_bus", None)
        active_poll = bool(relay_bus and node and relay_bus.is_long_polling(node.id))
        availability, reason = _account_availability(account, node, active_poll=active_poll)
        if availability != "ready":
            return 409, reason
        return None

    def list_schedule_accounts(
        self,
        actor: User,
        ip_id: str | None,
        platform: str,
        *,
        include_expired: bool = False,
    ) -> list[dict[str, Any]]:
        relay_bus = getattr(self.app.state, "relay_bus", None)
        with self.Session() as db:
            if ip_id:
                require_ip(db, actor, ip_id)
            platform_code = PLATFORM_CODE_MAP.get(platform)
            if not platform_code:
                raise HTTPException(422, "不支持的发布平台")
            nodes = {n.id: n for n in db.scalars(select(ExecutorNode))}
            accounts = list(
                db.scalars(
                    select(PlatformAccount)
                    .where(PlatformAccount.platform == platform_code, PlatformAccount.active.is_(True))
                    .order_by(PlatformAccount.nickname, PlatformAccount.vendor_uid, PlatformAccount.id)
                )
            )
            out = []
            expired_out = []
            wx_candidates: list[tuple[PlatformAccount, dict[str, Any]]] = []
            for account in accounts:
                is_wx = platform_code == "GongZhongHao"
                node = None if is_wx else self._resolve_display_node(account, nodes, actor=actor)
                access_node = (
                    self._resolve_display_node(account, nodes, actor=actor)
                    if (is_wx and not account.owner_user_id)
                    else node
                )
                err = self._schedule_account_error(db, actor, account, access_node, ip_id, platform_code)
                if not err:
                    if is_wx:
                        wx_candidates.append((account, self._wechat_creds_for_account(db, account)))
                    else:
                        out.append({
                            "id": account.id,
                            "nickname": account.nickname,
                            "vendor_uid": account.vendor_uid,
                            "platform": account.platform,
                            "platform_name": account.platform_name or PLATFORM_CN_MAP.get(account.platform, account.platform),
                            "node_id": node.id if node else account.node_id,
                            "node_name": node.name if node else None,
                            "login_status": _clean_legacy_login_status(account.login_status),
                            "availability_status": "ready",
                            "can_operate_node": True,
                        })
                elif include_expired and not is_wx and err[0] == 409:
                    active_poll = bool(relay_bus and access_node and relay_bus.is_long_polling(access_node.id))
                    avail, reason = _account_availability(account, access_node, active_poll=active_poll)
                    if avail == "platform_expired":
                        expired_out.append({
                            "id": account.id,
                            "nickname": account.nickname,
                            "vendor_uid": account.vendor_uid,
                            "platform": account.platform,
                            "platform_name": account.platform_name or PLATFORM_CN_MAP.get(account.platform, account.platform),
                            "node_id": node.id if node else account.node_id,
                            "node_name": node.name if node else None,
                            "login_status": _clean_legacy_login_status(account.login_status),
                            "availability_status": "platform_expired",
                            "availability_reason": reason,
                            "can_operate_node": True,
                        })
            out.extend(expired_out)
            if platform_code == "GongZhongHao":
                wx_candidates.sort(
                    key=lambda pair: (
                        0 if pair[1]["configured"] else 1,
                        0 if pair[0].source in ("user_wechat_settings", "wechat_api") else 1,
                        0 if pair[0].is_verified else 1,
                        (pair[0].nickname or "").strip().lower(),
                        pair[0].id,
                    )
                )
                seen_wx: dict[tuple[str, str], str] = {}
                for account, wx_creds in wx_candidates:
                    owner_key = account.owner_user_id or ""
                    norm_name = (account.nickname or "").strip().lower()
                    app_id_val = (wx_creds.get("app_id") or "").strip()
                    dedup_key = (owner_key, norm_name)
                    if norm_name and dedup_key in seen_wx:
                        prev_app_id = seen_wx[dedup_key]
                        if (
                            app_id_val == prev_app_id
                            or not wx_creds["configured"]
                            or account.source not in ("user_wechat_settings", "wechat_api")
                        ):
                            continue
                    elif norm_name:
                        seen_wx[dedup_key] = app_id_val
                    from ..personal_wechat import get_user_default_wechat_account_id
                    default_personal_wx_id = get_user_default_wechat_account_id(db, actor.id)
                    out.append({
                        "id": account.id,
                        "nickname": account.nickname,
                        "vendor_uid": account.vendor_uid,
                        "node_id": None,
                        "node_name": "服务端直连微信官方 API",
                        "source": account.source,
                        "is_default_personal": account.id == default_personal_wx_id,
                        "wechat_configured": wx_creds["configured"],
                        "wechat_certified": wx_creds["certified"],
                        "wechat_author": wx_creds["author"],
                        "wechat_need_open_comment": wx_creds["need_open_comment"],
                        "wechat_cred_source": wx_creds["source"],
                        "wechat_app_id_masked": wx_creds["app_id_masked"],
                    })
            if platform == "公众号":
                out.sort(key=lambda item: (not bool(item.get("is_default_personal")),))
            return out

    def require_schedule_account(self, db, actor: User, account_id: str, ip_id: str | None, platform: str) -> PlatformAccount:
        account = db.get(PlatformAccount, account_id)
        nodes = {n.id: n for n in db.scalars(select(ExecutorNode))}
        node = self._resolve_display_node(account, nodes, actor=actor) if account else None
        error = self._schedule_account_error(db, actor, account, node, ip_id, PLATFORM_CODE_MAP.get(platform))
        if error:
            raise HTTPException(*error)
        return account

    def sync_accounts(self, actor: User, node_id: str | None = None, *, default_source: str = "agent_sync") -> dict[str, Any]:
        node_id = self._owned_operation_node(actor, node_id)
        if not node_id:
            raise HTTPException(409, "请先配对并启动本机执行端（Agent）")
        node, items, is_complete = self._fetch_all_remote_accounts(actor, node_id=node_id)
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            node_row = db.get(ExecutorNode, node.id)
            synced, removed_count = self._upsert_platform_accounts(
                db,
                node=node_row,
                actor=actor,
                items=items,
                default_source=default_source,
                mark_missing=is_complete,
            )
            db.commit()
        return {"synced": synced, "removed_count": removed_count, "accounts": self.list_accounts(actor)}

    def bind_account(self, actor: User, account_id: str, ip_id: str) -> dict[str, Any]:
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            acc = db.get(PlatformAccount, account_id)
            if not acc or not acc.active:
                raise HTTPException(404, "平台账号不存在")
            nodes = {n.id: n for n in db.scalars(select(ExecutorNode))}
            node = self._resolve_display_node(acc, nodes, actor=actor)
            if actor.role not in ("admin", "leader") and not (
                acc.owner_user_id == actor.id or (node and node.owner_user_id == actor.id)
            ):
                raise HTTPException(403, "仅管理员、团队长或业务账号所有者可绑定账号归属")
            if not self._can_access_account(db, actor, acc, node, write=True):
                raise HTTPException(403, "没有此平台账号的操作权限")
            require_ip(db, actor, ip_id)
            ip = db.get(Record, ip_id)
            if not active_ip(ip):
                raise HTTPException(404, "IP不存在")
            acc.ip_id = ip_id
            acc.team_id = None
            acc.bound_by = actor.id
            acc.updated_at = now()
            db.commit()
            return _account_dict(acc, node)

    def unbind_account(self, actor: User, account_id: str) -> dict[str, Any]:
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            acc = db.get(PlatformAccount, account_id)
            if not acc or not acc.active:
                raise HTTPException(404, "平台账号不存在")
            nodes = {n.id: n for n in db.scalars(select(ExecutorNode))}
            node = self._resolve_display_node(acc, nodes, actor=actor)
            if actor.role not in ("admin", "leader") and not (
                acc.owner_user_id == actor.id or (node and node.owner_user_id == actor.id)
            ):
                raise HTTPException(403, "仅管理员、团队长或业务账号所有者可解绑账号归属")
            if not self._can_access_account(db, actor, acc, node, write=True):
                raise HTTPException(403, "没有此平台账号的操作权限")
            acc.ip_id = None
            acc.team_id = None
            acc.updated_at = now()
            self._log_action(
                db,
                actor_id=actor.id,
                node_id=node.id if node else acc.node_id,
                account_id=acc.id,
                action_type="unbind_account",
                tool_name="local_account_unbind",
                arguments={"account_id": acc.id},
                res=VcatActionResult(action_id=uid(), ok=True, status="SUCCEEDED", payload={"unbound": True}),
                duration_ms=0,
            )
            db.commit()
            return _account_dict(acc, node)

    def remove_account(
        self,
        actor: User,
        account_id: str,
        *,
        confirm: bool = False,
        confirm_nickname: str = "",
        cancel_pending: bool = False,
    ) -> dict[str, Any]:
        if not confirm:
            raise HTTPException(422, "从发布端移除账号必须显式确认 confirm=true")
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            acc = db.get(PlatformAccount, account_id)
            if not acc:
                raise HTTPException(404, "平台账号不存在")
            nodes = {n.id: n for n in db.scalars(select(ExecutorNode))}
            node = self._resolve_display_node(acc, nodes, actor=actor)
            if actor.role != "admin" and not (
                acc.owner_user_id == actor.id or (node and node.owner_user_id == actor.id)
            ):
                raise HTTPException(403, "仅管理员或业务账号所有者可从发布端移除账号")
            if not acc.active:
                raise HTTPException(409, "该账号已从发布端移除")
            if (confirm_nickname or "").strip() != acc.nickname.strip():
                raise HTTPException(422, "确认昵称与账号昵称不一致，已阻止移除")

            target_ids = [t.id for t in db.scalars(select(PublishTarget).where(PublishTarget.account_id == acc.id))]
            if target_ids:
                active_attempts = list(db.scalars(select(PublishAttempt).where(PublishAttempt.target_id.in_(target_ids))))
                in_flight = [a for a in active_attempts if a.state in ("SUBMITTING", "ACCEPTED", "PUBLISHING", "REVIEWING", "RECONCILING")]
                if in_flight:
                    raise HTTPException(409, f"账号仍有 {len(in_flight)} 条正在提交或已受理的发布任务，请先等待完成或取消")
                pending = [a for a in active_attempts if a.state in ("QUEUED", "WAITING_CLIENT_ONLINE")]
                if pending and not cancel_pending:
                    raise HTTPException(409, f"账号仍有 {len(pending)} 条待发任务，请先取消或勾选「同时取消待发任务」")
                for a in pending:
                    a.state = "CANCELLED"
                    a.error_class = "ACCOUNT_REMOVED"
                    a.error_message = "从发布端移除账号时联动取消待发任务"
                    a.updated_at = now()
                    t = db.get(PublishTarget, a.target_id)
                    if t:
                        t.status = "CANCELLED"
            vendor_uid = acc.vendor_uid
            db.commit()

        exec_node, res = self._execute_mcp(
            actor=actor,
            node_id=None,
            account_id=account_id,
            action_type="remove_account",
            tool_name="vcat_remove_account",
            arguments={"uid": vendor_uid, "onlyRemoveFromSubUser": False},
            requires_rate_limit=True,
        )
        already_missing = False
        if not res.ok:
            err_lower = str(res.error_message or "").strip().lower()
            if any(k in err_lower for k in ("未找到账号", "账号不存在", "找不到账号", "not found", "does not exist")):
                already_missing = True
            else:
                raise HTTPException(502, res.error_message or "从执行端移除账号失败")

        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            acc = db.get(PlatformAccount, account_id)
            acc.active = False
            acc.account_status = "removed"
            acc.removed_at = now()
            acc.login_status = "已在发布端移除"
            acc.ip_id = None
            acc.team_id = None
            acc.updated_at = now()
            db.commit()
            out = _account_dict(acc, exec_node)
            if already_missing:
                out["already_missing_on_client"] = True
            return out

    def _can_manage_account(
        self,
        db,
        actor: User,
        acc: PlatformAccount,
        node: ExecutorNode | None,
    ) -> bool:
        if not self._can_access_account(db, actor, acc, node, write=True):
            return False
        if actor.role in ("admin", "leader"):
            return True
        if node and node.owner_user_id == actor.id:
            return True
        if acc.owner_user_id == actor.id or acc.bound_by == actor.id:
            return True
        return False

    def set_account_offline(self, actor: User, account_id: str, *, offline: bool) -> dict[str, Any]:
        """Disable (offline) or re-enable (online) a business account locally in acquisition-space."""
        relay_bus = getattr(self.app.state, "relay_bus", None)
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            acc = db.get(PlatformAccount, account_id)
            if not acc or not acc.active:
                raise HTTPException(404, "平台账号不存在")
            nodes = {n.id: n for n in db.scalars(select(ExecutorNode))}
            node = self._resolve_display_node(acc, nodes, actor=actor)
            if not self._can_manage_account(db, actor, acc, node):
                raise HTTPException(403, "仅管理员、团队长或业务账号所有者可操作业务账号上下线")

            ts = now()
            paused_attempts = 0
            if offline:
                target_ids = [t.id for t in db.scalars(select(PublishTarget).where(PublishTarget.account_id == acc.id))]
                if target_ids:
                    active_attempts = list(db.scalars(select(PublishAttempt).where(PublishAttempt.target_id.in_(target_ids))))
                    in_flight = [a for a in active_attempts if a.state in ("SUBMITTING", "ACCEPTED", "PUBLISHING", "REVIEWING", "RECONCILING")]
                    if in_flight:
                        raise HTTPException(409, f"账号仍有 {len(in_flight)} 条正在执行的发布任务，请先等待完成或取消")
                    for a in active_attempts:
                        if a.state == "QUEUED":
                            a.state = "WAITING_CLIENT_ONLINE"
                            a.error_class = "ACCOUNT_DISABLED"
                            a.error_message = "业务账号已下线禁用，请先上线启用或改派账号"
                            a.updated_at = ts
                            t = db.get(PublishTarget, a.target_id)
                            if t:
                                t.status = "WAITING_CLIENT_ONLINE"
                            paused_attempts += 1
                acc.account_status = "disabled"
                acc.disabled_at = acc.disabled_at or ts
            else:
                acc.account_status = "active"
                acc.disabled_at = None
            acc.updated_at = ts
            self._log_action(
                db,
                actor_id=actor.id,
                node_id=acc.node_id,
                account_id=acc.id,
                action_type="offline_account" if offline else "online_account",
                tool_name="local_account_offline" if offline else "local_account_online",
                arguments={"account_id": acc.id, "paused_attempts": paused_attempts},
                res=VcatActionResult(action_id=uid(), ok=True, status="SUCCEEDED", payload={"account_status": acc.account_status}),
                duration_ms=0,
            )
            db.commit()
            active_poll = bool(relay_bus and node and relay_bus.is_long_polling(node.id))
            return _account_dict(acc, node, active_poll=active_poll)

    def soft_delete_account(
        self,
        actor: User,
        account_id: str,
        *,
        confirm: bool = False,
        cancel_pending: bool = False,
    ) -> dict[str, Any]:
        """Logical delete a business account locally while keeping publish history, posts, metrics & logs."""
        if not confirm:
            raise HTTPException(422, "逻辑删除业务账号必须显式确认 confirm=true")
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            acc = db.get(PlatformAccount, account_id)
            if not acc or not acc.active:
                raise HTTPException(404, "平台账号不存在或已删除")
            nodes = {n.id: n for n in db.scalars(select(ExecutorNode))}
            node = self._resolve_display_node(acc, nodes, actor=actor)
            if not self._can_manage_account(db, actor, acc, node):
                raise HTTPException(403, "仅管理员、团队长或业务账号所有者可逻辑删除业务账号")

            ts = now()
            target_ids = [t.id for t in db.scalars(select(PublishTarget).where(PublishTarget.account_id == acc.id))]
            if target_ids:
                active_attempts = list(db.scalars(select(PublishAttempt).where(PublishAttempt.target_id.in_(target_ids))))
                in_flight = [a for a in active_attempts if a.state in ("SUBMITTING", "ACCEPTED", "PUBLISHING", "REVIEWING", "RECONCILING")]
                if in_flight:
                    raise HTTPException(409, f"账号仍有 {len(in_flight)} 条正在执行的发布任务，请先等待完成或取消")
                pending = [a for a in active_attempts if a.state in ("QUEUED", "WAITING_CLIENT_ONLINE")]
                if pending and not cancel_pending:
                    raise HTTPException(409, f"账号仍有 {len(pending)} 条待发任务，请先取消或勾选「同时取消待发任务」")
                for a in pending:
                    a.state = "CANCELLED"
                    a.error_class = "ACCOUNT_DELETED"
                    a.error_message = "业务账号逻辑删除时联动取消待发任务"
                    a.updated_at = ts
                    t = db.get(PublishTarget, a.target_id)
                    if t:
                        t.status = "CANCELLED"

            for ch in db.scalars(
                select(AuthChallenge).where(
                    AuthChallenge.account_id == acc.id,
                    AuthChallenge.status.in_(("WAITING_SCAN", "WAITING_AUTH", "WAITING_CLIENT_ONLINE")),
                )
            ):
                ch.status = "EXPIRED"
                ch.updated_at = ts

            acc.active = False
            acc.account_status = "deleted"
            acc.deleted_at = ts
            acc.removed_at = acc.removed_at or ts
            acc.ip_id = None
            acc.team_id = None
            acc.promoter_account_id = None
            acc.updated_at = ts

            self._log_action(
                db,
                actor_id=actor.id,
                node_id=acc.node_id,
                account_id=acc.id,
                action_type="soft_delete_account",
                tool_name="local_account_soft_delete",
                arguments={"account_id": acc.id, "nickname": acc.nickname, "vendor_uid": acc.vendor_uid},
                res=VcatActionResult(action_id=uid(), ok=True, status="SUCCEEDED", payload={"account_status": "deleted"}),
                duration_ms=0,
            )
            db.commit()
            return _account_dict(acc, node)

    def hard_delete_account(
        self,
        actor: User,
        account_id: str,
        *,
        confirm: bool = False,
        confirm_nickname: str = "",
    ) -> dict[str, Any]:
        """Physical delete a business account and cascade test records (test-only gate, admin only)."""
        if actor.role != "admin":
            raise HTTPException(403, "仅管理员可执行物理删除")
        if not confirm:
            raise HTTPException(422, "物理删除业务账号必须显式确认 confirm=true")
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            if not self._hard_delete_enabled(db):
                raise HTTPException(403, "物理删除仅在测试期间可用，请先由管理员在「系统设置 → 发布执行器」开启测试期物理删除开关")
            acc = db.get(PlatformAccount, account_id)
            if not acc:
                raise HTTPException(404, "平台账号不存在")
            if (confirm_nickname or "").strip() != acc.nickname.strip():
                raise HTTPException(422, "确认昵称与账号昵称不一致，已阻止物理删除")

            target_ids = [t.id for t in db.scalars(select(PublishTarget).where(PublishTarget.account_id == acc.id))]
            attempts_deleted = 0
            targets_deleted = 0
            if target_ids:
                attempts = list(db.scalars(select(PublishAttempt).where(PublishAttempt.target_id.in_(target_ids))))
                in_flight = [a for a in attempts if a.state in ("SUBMITTING", "ACCEPTED", "PUBLISHING", "REVIEWING", "RECONCILING")]
                if in_flight:
                    raise HTTPException(409, f"账号仍有 {len(in_flight)} 条正在执行的发布任务，请先等待完成或取消")
                for a in attempts:
                    db.delete(a)
                    attempts_deleted += 1
                for t in db.scalars(select(PublishTarget).where(PublishTarget.account_id == acc.id)):
                    db.delete(t)
                    targets_deleted += 1

            posts = list(db.scalars(select(PublishedPost).where(PublishedPost.account_id == acc.id)))
            post_ids = [p.id for p in posts]
            metrics_deleted = 0
            for m in db.scalars(
                select(MetricSnapshot).where(
                    MetricSnapshot.subject_type == "account",
                    MetricSnapshot.subject_id == acc.id,
                )
            ):
                db.delete(m)
                metrics_deleted += 1
            if post_ids:
                for m in db.scalars(
                    select(MetricSnapshot).where(
                        MetricSnapshot.subject_type == "post",
                        MetricSnapshot.subject_id.in_(post_ids),
                    )
                ):
                    db.delete(m)
                    metrics_deleted += 1
            posts_deleted = 0
            for p in posts:
                db.delete(p)
                posts_deleted += 1

            challenges_deleted = 0
            for ch in db.scalars(select(AuthChallenge).where(AuthChallenge.account_id == acc.id)):
                db.delete(ch)
                challenges_deleted += 1

            for log_row in db.scalars(select(VcatActionLog).where(VcatActionLog.account_id == acc.id)):
                log_row.account_id = None

            self._log_action(
                db,
                actor_id=actor.id,
                node_id=acc.node_id,
                account_id=None,
                action_type="hard_delete_account",
                tool_name="local_account_hard_delete",
                arguments={
                    "deleted_account_id": acc.id,
                    "nickname": acc.nickname,
                    "vendor_uid": acc.vendor_uid,
                },
                res=VcatActionResult(action_id=uid(), ok=True, status="SUCCEEDED", payload={"hard_deleted": True}),
                duration_ms=0,
            )
            db.delete(acc)
            db.commit()
            return {
                "ok": True,
                "deleted_account_id": account_id,
                "cleaned": {
                    "targets": targets_deleted,
                    "attempts": attempts_deleted,
                    "posts": posts_deleted,
                    "metrics": metrics_deleted,
                    "challenges": challenges_deleted,
                },
            }

    # ---------- Auth Challenges & Verification ----------

    def _challenge_dict(
        self,
        c: AuthChallenge,
        *,
        include_url: bool = False,
        account: PlatformAccount | None = None,
    ) -> dict[str, Any]:
        d = {
            "id": c.id,
            "node_id": c.node_id,
            "account_id": c.account_id,
            "account_nickname": account.nickname if account else None,
            "target_id": c.target_id,
            "platform": c.platform,
            "platform_name": PLATFORM_CN_MAP.get(c.platform, c.platform),
            "challenge_type": c.challenge_type,
            "status": c.status,
            "vendor_link_id": c.vendor_link_id,
            "expires_at": c.expires_at,
            "created_by": c.created_by,
            "created_at": c.created_at,
            "qr_endpoint": f"/api/ops/auth-challenges/{c.id}/qr",
        }
        if include_url and c.encrypted_url and c.status not in ("EXPIRED", "CANCELLED"):
            d["iframe_url"] = self.app.state.secrets.decrypt(c.encrypted_url)
        return d

    def create_login_link_challenge(
        self,
        actor: User,
        platform: str,
        node_id: str | None = None,
        *,
        sub_type: int | None = None,
        account_id: str | None = None,
        challenge_type: str = "new_account_iframe",
    ) -> dict[str, Any]:
        plat_code = PLATFORM_CODE_MAP.get(platform, platform)
        plat_cn = PLATFORM_CN_MAP.get(plat_code, platform)
        if plat_code == "GongZhongHao":
            raise HTTPException(422, "公众号暂不支持渠道推广器上号链接，请使用公众号草稿流程")
        if actor.role != "admin":
            node_id = self._owned_operation_node(actor, node_id)
            if not node_id:
                raise HTTPException(403, "请先配对本人渠道推广器节点")
        if sub_type is not None and sub_type not in (1, 2):
            raise HTTPException(422, "视频号登录方式仅支持 1（视频号助手）或 2（带货助手）")
        args: dict[str, Any] = {"platform": plat_cn}
        resolved_sub_type = int(sub_type or 1) if plat_code == "Channels" else None
        if resolved_sub_type is not None:
            args["subType"] = resolved_sub_type
        node, create_res = self._execute_mcp(
            actor=actor,
            node_id=node_id,
            account_id=account_id,
            action_type="create_login_link",
            tool_name="vcat_create_login_link",
            arguments=args,
            requires_rate_limit=True,
        )
        if not create_res.ok:
            raise HTTPException(502, create_res.error_message or "生成上号链接失败")

        _, list_res = self._execute_mcp(
            actor=actor,
            node_id=node.id,
            account_id=account_id,
            action_type="list_login_links",
            tool_name="vcat_list_login_links",
            arguments={},
            requires_rate_limit=False,
        )
        if not list_res.ok or not isinstance(list_res.payload, dict):
            raise HTTPException(502, list_res.error_message or "读取上号链接列表失败")
        items = list_res.payload.get("list") or []
        matched = [
            x
            for x in items
            if isinstance(x, dict)
            and x.get("url")
            and (x.get("platform") == plat_code or x.get("platformName") in (platform, plat_cn))
        ]
        if resolved_sub_type is not None:
            expected_login_type = CHANNELS_SUBTYPE_LABEL_MAP.get(resolved_sub_type)
            typed_matched = [x for x in matched if x.get("loginType") == expected_login_type]
            if typed_matched:
                matched = typed_matched
        if not matched:
            raise HTTPException(502, "已创建上号链接但未能从列表回读链接地址")
        matched.sort(key=lambda x: (str(x.get("createTime") or ""), int(x.get("id") or 0)), reverse=True)
        chosen = matched[0]
        expires = (datetime.now(timezone.utc) + timedelta(hours=24)).isoformat()

        # Snapshot existing accounts on this node so subsequent poll imports ONLY the newly scanned account
        baseline_snapshot: dict[str, Any] = {"captured": False, "accounts": {}}
        try:
            _, baseline_items, _ = self._fetch_all_remote_accounts(actor, node_id=node.id)
            baseline_snapshot = {
                "captured": True,
                "accounts": {
                    str(it["uid"]): {
                        "platform": str(it.get("platform") or ""),
                        "login_status": str(it.get("loginStatus") or ""),
                    }
                    for it in baseline_items
                    if isinstance(it, dict) and it.get("uid")
                },
            }
        except Exception:
            baseline_snapshot = {"captured": False, "accounts": {}}

        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            acc = db.get(PlatformAccount, account_id) if account_id else None
            if acc and plat_code == "Channels" and resolved_sub_type in (1, 2):
                acc.last_login_sub_type = resolved_sub_type
            baseline_payload = dict(baseline_snapshot)
            if resolved_sub_type is not None:
                baseline_payload["sub_type"] = resolved_sub_type
            ch = AuthChallenge(
                id=uid(),
                node_id=node.id,
                account_id=account_id,
                platform=plat_code,
                challenge_type=challenge_type,
                status="WAITING_SCAN",
                vendor_link_id=str(chosen.get("id") or ""),
                encrypted_url=self.app.state.secrets.encrypt(str(chosen["url"])),
                baseline_accounts_json=baseline_payload,
                expires_at=expires,
                created_by=actor.id,
            )
            db.add(ch)
            db.commit()
            return self._challenge_dict(ch, include_url=True, account=acc)

    def create_account_login_link_challenge(
        self,
        actor: User,
        account_id: str,
        *,
        sub_type: int | None = None,
        force_new: bool = False,
    ) -> dict[str, Any]:
        with self.Session() as db:
            acc = db.get(PlatformAccount, account_id)
            if not acc or not acc.active:
                raise HTTPException(404, "平台账号不存在")
            nodes = {n.id: n for n in db.scalars(select(ExecutorNode))}
            node = self._resolve_display_node(acc, nodes, actor=actor)
            if not self._can_access_account(db, actor, acc, node, write=True):
                raise HTTPException(403, "没有此账号的访问权限")
            if acc.platform == "GongZhongHao":
                raise HTTPException(422, "公众号暂不支持渠道推广器上号链接，请使用公众号草稿流程")
            plat_cn = PLATFORM_CN_MAP.get(acc.platform, acc.platform_name or acc.platform)
            acc_id = acc.id
            effective_sub_type = sub_type
            if acc.platform == "Channels" and effective_sub_type is None:
                effective_sub_type = acc.last_login_sub_type if acc.last_login_sub_type in (1, 2) else 1

            # Reuse a recent active WAITING_SCAN challenge (<5 min) for the same account & sub_type
            if not force_new:
                reuse_cutoff = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
                now_iso = now()
                recent = db.scalar(
                    select(AuthChallenge)
                    .where(
                        AuthChallenge.account_id == acc_id,
                        AuthChallenge.created_by == actor.id,
                        AuthChallenge.challenge_type == "account_relogin",
                        AuthChallenge.status == "WAITING_SCAN",
                        AuthChallenge.created_at >= reuse_cutoff,
                        AuthChallenge.expires_at > now_iso,
                    )
                    .order_by(AuthChallenge.created_at.desc())
                )
                if recent and recent.encrypted_url:
                    base_json = recent.baseline_accounts_json if isinstance(recent.baseline_accounts_json, dict) else {}
                    recent_sub = base_json.get("sub_type")
                    same_sub = (acc.platform != "Channels") or (recent_sub in (None, effective_sub_type))
                    ref_node = nodes.get(recent.node_id) if recent.node_id else None
                    node_ok = bool(ref_node and ref_node.status != "revoked" and _effective_node_status(ref_node) == "online")
                    if same_sub and node_ok:
                        d = self._challenge_dict(recent, include_url=True, account=acc)
                        d["reused"] = True
                        return d

        return self.create_login_link_challenge(
            actor,
            plat_cn,
            node_id=None,
            sub_type=effective_sub_type,
            account_id=acc_id,
            challenge_type="account_relogin",
        )

    def create_verify_link_challenge(self, actor: User, account_id: str, target_id: str | None = None) -> dict[str, Any]:
        with self.Session() as db:
            acc = db.get(PlatformAccount, account_id)
            if not acc or not acc.active:
                raise HTTPException(404, "平台账号不存在")
            nodes = {n.id: n for n in db.scalars(select(ExecutorNode))}
            node = self._resolve_display_node(acc, nodes, actor=actor)
            if not self._can_access_account(db, actor, acc, node, write=True):
                raise HTTPException(403, "没有此账号的访问权限")
            if acc.platform != "Channels":
                raise HTTPException(422, f"{acc.platform_name} 不支持云端扫脸验证链接，当前仅视频号支持")
            if _is_login_expired(acc.login_status):
                raise HTTPException(
                    409,
                    "该视频号当前登录已失效，扫脸验证链接仅用于已登录账号的发布核验；请先点击「扫码重登 / 获取登录链接」生成登录二维码重新登录",
                )
            vendor_uid = acc.vendor_uid

        exec_node, res = self._execute_mcp(
            actor=actor,
            node_id=None,
            account_id=account_id,
            action_type="get_verify_links",
            tool_name="vcat_get_verify_links",
            arguments={"uids": [vendor_uid]},
            requires_rate_limit=False,
        )
        if not res.ok or not isinstance(res.payload, dict):
            raise HTTPException(502, res.error_message or "获取视频号验证链接失败")
        entries = res.payload.get("list") or []
        entry = entries[0] if entries else None
        if not entry or not entry.get("url"):
            raise HTTPException(502, "未返回有效的视频号验证链接")

        expires = (datetime.now(timezone.utc) + timedelta(minutes=15)).isoformat()
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            acc = db.get(PlatformAccount, account_id)
            ch = AuthChallenge(
                id=uid(),
                node_id=exec_node.id,
                account_id=account_id,
                target_id=target_id,
                platform="Channels",
                challenge_type="channels_face_verify",
                status="WAITING_SCAN",
                encrypted_url=self.app.state.secrets.encrypt(str(entry["url"])),
                expires_at=expires,
                created_by=actor.id,
            )
            db.add(ch)
            db.commit()
            return self._challenge_dict(ch, include_url=False, account=acc)

    def list_challenges(self, actor: User) -> list[dict[str, Any]]:
        with self.Session() as db:
            rows = db.scalars(select(AuthChallenge).order_by(AuthChallenge.created_at.desc()))
            result = []
            for challenge in rows:
                if not can_access_owner(db, actor, challenge.created_by):
                    continue
                account = db.get(PlatformAccount, challenge.account_id) if challenge.account_id else None
                include_url = challenge.challenge_type in LOGIN_LINK_CHALLENGE_TYPES and can_access_owner(
                    db, actor, challenge.created_by, write=True,
                )
                result.append(self._challenge_dict(challenge, include_url=include_url, account=account))
            return result

    def challenge_qr_png(self, actor: User, challenge_id: str) -> bytes:
        with self.Session() as db:
            c = db.get(AuthChallenge, challenge_id)
            if not c:
                raise HTTPException(404, "授权挑战不存在")
            allowed = can_access_owner(db, actor, c.created_by, write=True)
            if not allowed:
                raise HTTPException(403, "无权访问此授权二维码")
            if c.expires_at < now() or c.status in ("EXPIRED", "CANCELLED"):
                raise HTTPException(409, "授权链接已过期，请重新生成")
            url = self.app.state.secrets.decrypt(c.encrypted_url or "")
            if not url:
                raise HTTPException(404, "授权链接缺失")
        return render_qr_png(url, scale=8, border=4)

    def _cleanup_login_link(self, actor: User, c: AuthChallenge) -> bool:
        if c.challenge_type not in LOGIN_LINK_CHALLENGE_TYPES or not c.vendor_link_id:
            return False
        lid: Any = int(c.vendor_link_id) if str(c.vendor_link_id).isdigit() else str(c.vendor_link_id)
        try:
            target_nid = c.node_id
            with self.Session() as db:
                ref_node = db.get(ExecutorNode, target_nid) if target_nid else None
                if not ref_node or ref_node.status == "revoked":
                    target_nid = None
            _, res = self._execute_mcp(
                actor=actor,
                node_id=target_nid,
                account_id=c.account_id,
                action_type="delete_login_link",
                tool_name="vcat_delete_login_link",
                arguments={"id": lid},
                requires_rate_limit=False,
            )
            return res.ok
        except Exception:
            return False

    def complete_challenge(self, actor: User, challenge_id: str) -> dict[str, Any]:
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            c = db.get(AuthChallenge, challenge_id)
            if not c:
                raise HTTPException(404, "授权挑战不存在")
            if not can_access_owner(db, actor, c.created_by, write=True):
                raise HTTPException(403, "无权更新此挑战")
            c.status = "VERIFIED"
            c.completed_by = actor.id
            c.updated_at = now()
            db.commit()
        self._cleanup_login_link(actor, c)
        with self.Session() as db:
            ch = db.get(AuthChallenge, challenge_id)
            acc = db.get(PlatformAccount, ch.account_id) if ch and ch.account_id else None
            return self._challenge_dict(ch, include_url=False, account=acc)

    def poll_login_challenge(
        self,
        actor: User,
        challenge_id: str,
        *,
        confirm_relogin: bool = False,
    ) -> dict[str, Any]:
        """Poll local promoter client for newly authorized account(s) vs baseline and import ONLY the diff."""
        with self.Session() as db:
            c = db.get(AuthChallenge, challenge_id)
            if not c:
                raise HTTPException(404, "授权挑战不存在")
            if not can_access_owner(db, actor, c.created_by, write=True):
                raise HTTPException(403, "无权轮询此挑战")
            acc = db.get(PlatformAccount, c.account_id) if c.account_id else None
            if c.status == "VERIFIED":
                return {
                    "detected": True,
                    "status": "VERIFIED",
                    "imported_accounts": [],
                    "message": "已完成扫码授权",
                    "challenge": self._challenge_dict(c, include_url=False, account=acc),
                }
            if c.status in ("CANCELLED", "EXPIRED") or c.expires_at < now():
                if c.status not in ("CANCELLED", "EXPIRED"):
                    c.status = "EXPIRED"
                    c.updated_at = now()
                    db.commit()
                return {
                    "detected": False,
                    "status": c.status,
                    "imported_accounts": [],
                    "message": "本次登录链接已失效或已取消，请重新生成",
                    "challenge": self._challenge_dict(c, include_url=False, account=acc),
                }
            if c.challenge_type not in LOGIN_LINK_CHALLENGE_TYPES:
                return {
                    "detected": False,
                    "status": c.status,
                    "imported_accounts": [],
                    "message": "当前挑战类型不支持自动账号轮询",
                    "challenge": self._challenge_dict(c, include_url=False, account=acc),
                }
            target_nid = c.node_id
            ref_node = db.get(ExecutorNode, target_nid) if target_nid else None
            if not ref_node or ref_node.status == "revoked":
                target_nid = None
            challenge_type = c.challenge_type
            challenge_platform = c.platform
            target_account_id = c.account_id
            target_vendor_uid = acc.vendor_uid if acc else None
            target_prev_login_status = acc.login_status if acc else None
            baseline_raw = c.baseline_accounts_json if isinstance(c.baseline_accounts_json, dict) else {}

        resolved_node, remote_items, _ = self._fetch_all_remote_accounts(actor, node_id=target_nid)
        baseline_captured = bool(baseline_raw.get("captured"))
        baseline_map: dict[str, dict[str, Any]] = (
            baseline_raw.get("accounts") if isinstance(baseline_raw.get("accounts"), dict) else {}
        )

        matched_items: list[dict[str, Any]] = []
        if challenge_type == "account_relogin" and target_account_id and target_vendor_uid:
            target_raw = next(
                (it for it in remote_items if isinstance(it, dict) and str(it.get("uid") or "") == target_vendor_uid),
                None,
            )
            if target_raw is not None:
                base_entry = baseline_map.get(target_vendor_uid) or {}
                base_status = str(base_entry.get("login_status") or target_prev_login_status or "")
                new_status = str(target_raw.get("loginStatus") or "")
                was_expired = _is_login_expired(base_status)
                now_valid = bool(new_status.strip()) and not _is_login_expired(new_status)
                if (was_expired and now_valid) or confirm_relogin:
                    matched_items = [target_raw]
        else:
            # new_account_iframe: strictly import ONLY newly added / newly re-authorized account(s), never existing ones
            if not baseline_captured:
                with self.Session() as db:
                    owner_id = resolved_node.owner_user_id or actor.id
                    existing_uids = {
                        row.vendor_uid
                        for row in db.scalars(
                            select(PlatformAccount).where(PlatformAccount.owner_user_id == owner_id)
                        )
                    }
                    baseline_map = {uid_k: {"platform": "", "login_status": "登录有效"} for uid_k in existing_uids}

            brand_new = [
                it for it in remote_items
                if isinstance(it, dict) and it.get("uid") and str(it["uid"]) not in baseline_map
            ]
            plat_brand_new = [
                it for it in brand_new
                if str(it.get("platform") or "") == challenge_platform
            ]
            if plat_brand_new:
                matched_items = plat_brand_new
            elif brand_new:
                matched_items = brand_new
            else:
                # Fallback: same-platform account that was expired in baseline and just became valid
                reauthed = [
                    it
                    for it in remote_items
                    if isinstance(it, dict)
                    and it.get("uid")
                    and str(it["uid"]) in baseline_map
                    and str(it.get("platform") or "") == challenge_platform
                    and _is_login_expired(str((baseline_map.get(str(it["uid"])) or {}).get("login_status") or ""))
                    and bool(str(it.get("loginStatus") or "").strip())
                    and not _is_login_expired(str(it.get("loginStatus") or ""))
                ]
                if reauthed:
                    matched_items = reauthed

        if not matched_items:
            with self.Session() as db:
                ch = db.get(AuthChallenge, challenge_id)
                acc_row = db.get(PlatformAccount, ch.account_id) if ch and ch.account_id else None
                return {
                    "detected": False,
                    "status": ch.status if ch else "WAITING_SCAN",
                    "imported_accounts": [],
                    "message": "等待手机扫码授权中…",
                    "challenge": self._challenge_dict(ch, include_url=True, account=acc_row) if ch else None,
                }

        matched_uids = [str(it["uid"]) for it in matched_items if it.get("uid")]
        imported_dicts: list[dict[str, Any]] = []
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            node_row = db.get(ExecutorNode, resolved_node.id)
            self._upsert_platform_accounts(
                db,
                node=node_row,
                actor=actor,
                items=matched_items,
                default_source="web_iframe",
                mark_missing=False,
                allow_revive_deleted=True,
                status_source="relogin_poll",
            )
            ch = db.get(AuthChallenge, challenge_id)
            if ch:
                ch.status = "VERIFIED"
                ch.completed_by = actor.id
                ch.updated_at = now()
            owner_id = (node_row.owner_user_id if node_row else None) or actor.id
            imported_rows = list(
                db.scalars(
                    select(PlatformAccount).where(
                        PlatformAccount.owner_user_id == owner_id,
                        PlatformAccount.vendor_uid.in_(matched_uids),
                        PlatformAccount.active.is_(True),
                    )
                )
            )
            imported_dicts = [_account_dict(r, node_row) for r in imported_rows]
            db.commit()
            ch_for_cleanup = ch

        if ch_for_cleanup is not None:
            self._cleanup_login_link(actor, ch_for_cleanup)

        with self.Session() as db:
            ch_final = db.get(AuthChallenge, challenge_id)
            acc_final = db.get(PlatformAccount, ch_final.account_id) if ch_final and ch_final.account_id else None
            names = "、".join(a["nickname"] for a in imported_dicts if a.get("nickname"))
            msg = (
                f"已完成重登并刷新账号「{names}」"
                if challenge_type == "account_relogin" and names
                else (f"已成功加入新业务账号「{names}」" if names else "已完成扫码授权")
            )
            return {
                "detected": True,
                "status": "VERIFIED",
                "imported_accounts": imported_dicts,
                "message": msg,
                "challenge": self._challenge_dict(ch_final, include_url=False, account=acc_final) if ch_final else None,
            }

    def cancel_challenge(self, actor: User, challenge_id: str) -> dict[str, Any]:
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            c = db.get(AuthChallenge, challenge_id)
            if not c:
                raise HTTPException(404, "授权挑战不存在")
            if not can_access_owner(db, actor, c.created_by, write=True):
                raise HTTPException(403, "无权取消此挑战")
            if c.status == "VERIFIED":
                raise HTTPException(409, "已完成验证的待办不可取消")
            c.status = "CANCELLED"
            c.completed_by = actor.id
            c.updated_at = now()
            db.commit()
        link_deleted = self._cleanup_login_link(actor, c)
        with self.Session() as db:
            ch = db.get(AuthChallenge, challenge_id)
            acc = db.get(PlatformAccount, ch.account_id) if ch and ch.account_id else None
            d = self._challenge_dict(ch, include_url=False, account=acc)
            d["link_deleted"] = link_deleted
            return d

    def verify_account(self, actor: User, account_id: str) -> dict[str, Any]:
        with self.Session() as db:
            acc = db.get(PlatformAccount, account_id)
            if not acc:
                raise HTTPException(404, "平台账号不存在")
            nodes = {n.id: n for n in db.scalars(select(ExecutorNode))}
            node = self._resolve_display_node(acc, nodes, actor=actor)
            if not self._can_access_account(db, actor, acc, node, write=True):
                raise HTTPException(403, "没有此账号的访问权限")
            if acc.platform != "Channels":
                raise HTTPException(422, f"{acc.platform_name} 暂不支持账号诊断，当前仅视频号支持")
            vendor_uid = acc.vendor_uid

        exec_node, res = self._execute_mcp(
            actor=actor,
            node_id=None,
            account_id=account_id,
            action_type="verify_account",
            tool_name="vcat_verify_account",
            arguments={"uid": vendor_uid, "closeFace": False},
            requires_rate_limit=True,
        )
        if not res.ok or not isinstance(res.payload, dict):
            raise HTTPException(502, res.error_message or "账号诊断失败")
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            acc = db.get(PlatformAccount, account_id)
            acc.is_verified = bool(res.payload.get("verified", True))
            acc.last_verified_at = now()
            acc.verify_summary_json = res.payload
            acc.updated_at = now()
            db.commit()
            return _account_dict(acc, exec_node)

    # ---------- Publish Options, Dispatch & Attempts ----------

    _PLATFORM_PUBLISH_PROFILES: dict[str, dict[str, Any]] = {
        "Douyin": {
            "platform": "Douyin",
            "platformName": "抖音",
            "contentTypes": ["video", "pics"],
            "supports_cover2": True,
            "high_freq_fields": [
                {
                    "name": "visibility_type",
                    "label": "可见范围",
                    "type": "select",
                    "value_type": "int",
                    "default": 1,
                    "options": [
                        {"value": 1, "label": "仅自己可见（私密）"},
                        {"value": 0, "label": "公开可见"},
                        {"value": 2, "label": "互关朋友可见"},
                    ],
                },
            ],
            "notes": ["支持视频与图文/长图（1～35 张图片），支持第二封面 cover2。"],
        },
        "XiaoHongShu": {
            "platform": "XiaoHongShu",
            "platformName": "小红书",
            "contentTypes": ["video", "pics"],
            "supports_cover2": False,
            "high_freq_fields": [
                {
                    "name": "privacy_type",
                    "label": "公开 / 私密",
                    "type": "select",
                    "value_type": "int",
                    "default": 1,
                    "options": [
                        {"value": 1, "label": "仅自己可见（私密）"},
                        {"value": 0, "label": "公开可见"},
                    ],
                },
            ],
            "notes": ["支持视频与图文/长图（1～35 张图片），图文默认以第一张图为封面。"],
        },
        "Channels": {
            "platform": "Channels",
            "platformName": "视频号",
            "contentTypes": ["video"],
            "supports_cover2": True,
            "high_freq_fields": [
                {
                    "name": "CAT_shortTitle",
                    "label": "短标题（视频号专属）",
                    "type": "text",
                    "maxLength": 16,
                    "placeholder": "6–16字，仅支持中英文、数字、空格及《》“”:+- %（不支持逗号、问号）",
                },
                {
                    "name": "postFlag",
                    "label": "原创声明",
                    "type": "select",
                    "value_type": "int",
                    "options": [
                        {"value": 0, "label": "不声明原创"},
                        {"value": 1, "label": "声明原创"},
                    ],
                },
            ],
            "notes": ["视频号短标题需 6–16 字，仅支持中英文、数字、空格及《》“”:+- %；支持第二封面 cover2。"],
        },
        "Bili": {
            "platform": "Bili",
            "platformName": "哔哩哔哩",
            "contentTypes": ["video"],
            "supports_cover2": False,
            "high_freq_fields": [
                {
                    "name": "copyright",
                    "label": "投稿类型",
                    "type": "select",
                    "value_type": "int",
                    "options": [
                        {"value": 1, "label": "自制"},
                        {"value": 2, "label": "转载"},
                    ],
                },
                {
                    "name": "source",
                    "label": "转载来源（选择转载时填写）",
                    "type": "text",
                    "maxLength": 200,
                    "placeholder": "转载作品必填原出处链接或说明",
                },
                {
                    "name": "tid",
                    "label": "视频分区 ID",
                    "type": "number",
                    "placeholder": "如 201（科学科普）/ 124（社科）等",
                },
            ],
            "notes": ["B 站以视频发布为主，通常需要明确投稿类型与分区参数。"],
        },
    }

    @staticmethod
    def _normalize_content_types(raw_types: Any, fallback: list[str], *, platform_code: str = "") -> list[str]:
        if not isinstance(raw_types, list) or not raw_types:
            out = list(fallback)
        else:
            out = []
            for item in raw_types:
                s = str(item or "").strip().lower()
                if s in ("video", "视频"):
                    val = "video"
                elif s in (
                    "pics", "pic", "pic_text", "pics_text", "image", "images", "image_text",
                    "photo", "photos", "tuwen", "graphic", "图文", "图文贴", "图片", "长图", "图文/长图", "note",
                ):
                    val = "pics"
                else:
                    continue
                if val not in out:
                    out.append(val)
            if not out:
                out = list(fallback)
        if platform_code in ("Douyin", "XiaoHongShu") and "pics" not in out:
            out.append("pics")
        return out

    def get_publish_options(self, actor: User, platform: str, *, refresh: bool = False) -> dict[str, Any]:
        plat_code = PLATFORM_CODE_MAP.get(platform, platform)
        if plat_code == "GongZhongHao":
            return {
                "platform": "GongZhongHao",
                "platformName": "公众号",
                "mcp_supported": False,
                "wechat_api_supported": True,
                "contentTypes": ["wechat_draft"],
                "supports_cover2": False,
                "high_freq_fields": [],
                "first_phase_mode": "official_api",
                "fields": [
                    {"name": "title", "description": "文章标题（最多 64 字）"},
                    {"name": "author", "description": "文章作者（最多 8 字，可选）"},
                    {"name": "digest", "description": "文章摘要（最多 120 字，留空自动提取）"},
                    {"name": "content", "description": "正文内容（自动转换为微信移动端富文本并转存正文插图）"},
                    {"name": "need_open_comment", "description": "是否开启留言功能"},
                ],
                "notes": [
                    "公众号走服务端直连微信官方 REST API，无需本机桌面执行端在线。",
                    "支持立即/定时推送至公众号草稿箱，已认证公众号支持定时自动正式发表（freepublish）与状态自动核对。",
                ],
                "source": "builtin",
            }

        profile = copy.deepcopy(self._PLATFORM_PUBLISH_PROFILES.get(plat_code) or {
            "platform": plat_code,
            "platformName": PLATFORM_CN_MAP.get(plat_code, platform),
            "contentTypes": ["video", "pics"],
            "supports_cover2": False,
            "high_freq_fields": [],
            "notes": [],
        })
        cache_key = f"publish-options-cache:{plat_code}"
        node_version = ""
        cached_payload: dict[str, Any] | None = None
        with self.Session() as db:
            try:
                node = self.router.resolve_node(db, node_id=None, actor=actor)
                node_version = str(node.vcat_version or "")
            except Exception:
                node = None
            cache_row = db.get(Record, cache_key)
            if cache_row and cache_row.kind == "publish_options_cache" and isinstance(cache_row.payload, dict):
                cp = cache_row.payload
                cached_at = _parse_iso(cp.get("cached_at"))
                fresh = (
                    not refresh
                    and cached_at is not None
                    and (datetime.now(timezone.utc) - cached_at).total_seconds() < 86400
                    and (not node_version or cp.get("vcat_version") == node_version)
                )
                if fresh and isinstance(cp.get("data"), dict):
                    cached_payload = cp["data"]
                elif not refresh and isinstance(cp.get("data"), dict):
                    cached_payload = cp["data"] if node is None else None

        if cached_payload is not None:
            merged = {**profile, **cached_payload}
            merged["contentTypes"] = self._normalize_content_types(
                merged.get("contentTypes"), profile["contentTypes"], platform_code=plat_code,
            )
            merged["high_freq_fields"] = profile.get("high_freq_fields") or []
            merged["supports_cover2"] = bool(profile.get("supports_cover2"))
            merged["mcp_supported"] = True
            merged["source"] = "cache"
            return merged

        try:
            node, res = self._execute_mcp(
                actor=actor,
                node_id=None,
                account_id=None,
                action_type="get_publish_options",
                tool_name="vcat_get_publish_options",
                arguments={"platform": PLATFORM_CN_MAP.get(plat_code, platform)},
                requires_rate_limit=False,
            )
            if res.ok and isinstance(res.payload, dict):
                upstream = dict(res.payload)
                if actor.role == "admin" or (node is not None and node.owner_user_id is None):
                    with self.Session() as db:
                        db.connection().exec_driver_sql("BEGIN IMMEDIATE")
                        row = db.get(Record, cache_key)
                        val = {"vcat_version": str(node.vcat_version or ""), "cached_at": now(), "data": upstream}
                        if row:
                            row.payload = val
                            row.updated_at = now()
                        else:
                            db.add(Record(id=cache_key, kind="publish_options_cache", payload=val))
                        db.commit()
                merged = {**profile, **upstream}
                merged["contentTypes"] = self._normalize_content_types(
                    merged.get("contentTypes"), profile["contentTypes"], platform_code=plat_code,
                )
                merged["high_freq_fields"] = profile.get("high_freq_fields") or []
                merged["supports_cover2"] = bool(profile.get("supports_cover2"))
                merged["mcp_supported"] = True
                merged["source"] = "live"
                return merged
        except HTTPException:
            pass

        return {**profile, "mcp_supported": True, "source": "fallback"}

    def ensure_publish_removable(self, db, *criteria):
        settled = ("PUBLISHED", "CANCELLED", "REJECTED", "MISSED", "RETRYABLE_FAILED", "DRAFT_PUSHED")
        blocking = (
            select(PublishAttempt.id)
            .join(PublishTarget, PublishAttempt.target_id == PublishTarget.id)
            .where(*criteria, PublishAttempt.state.not_in(settled))
        )
        if db.scalar(blocking.limit(1)):
            raise HTTPException(409, "请先在发布任务中取消未执行的任务，或核对平台发布结果")

    @staticmethod
    def _validate_clean_url(url: str) -> bool:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc or parsed.username or parsed.password:
            return False
        if any(ch in url for ch in ("\r", "\n", "\x00", " ", "\t", "\"", "'", "`", "$", ";", "|", "&")):
            return False
        return True

    @staticmethod
    def _enforce_local_node_owner(actor: User, acc: PlatformAccount, node: ExecutorNode | None) -> None:
        if actor.role == "admin":
            return
        if (
            node is not None
            and node.node_scope == "client_local"
            and node.owner_user_id
            and node.owner_user_id != actor.id
            and acc.owner_user_id != actor.id
        ):
            raise HTTPException(403, "1:1 本机执行端仅允许节点或账号所属本人派发发布任务")

    def _assert_publish_schedule_active(
        self,
        db,
        target: PublishTarget,
        owner: User | None,
        acc: PlatformAccount | None,
        node: ExecutorNode | None,
        *,
        check_draft: bool = True,
    ) -> tuple[Record, Record]:
        self._require_live_publish_schedule(db, target)
        if (
            not owner
            or not owner.active
            or not (has_feature(db, owner, "ops-tasks") or has_feature(db, owner, "ops-calendar"))
            or not acc
            or not self._can_access_account(db, owner, acc, node, write=True)
        ):
            raise HTTPException(403, "提交者的发布账号权限已变更")
        self._enforce_local_node_owner(owner, acc, node)
        self._ensure_account_usable_for_publish(db, acc)
        schedule = db.get(Record, target.schedule_id)
        if not live_record(schedule, "schedules"):
            raise HTTPException(409, "发布排期不存在")
        require_record(db, owner, schedule, write=True)
        if schedule.payload.get("status") in ("cancelled", "needs_review", "unknown", "published"):
            raise HTTPException(409, "当前排期状态不允许执行")
        draft = db.get(Record, target.draft_id)
        if live_record(draft, "drafts"):
            require_record(db, owner, draft)
        if check_draft:
            err = self._validate_draft_ready(db, draft, target.draft_version)
            if err:
                raise HTTPException(409, err)
        return schedule, draft

    def _publish_removal_reason(self, db, target):
        schedule = db.get(Record, target.schedule_id)
        if schedule and not live_record(schedule, "schedules"):
            return "发布排期已删除"
        if target.ip_id and not active_ip(db.get(Record, target.ip_id)):
            return "发布任务所属IP已删除"
        return None

    def _require_live_publish_schedule(self, db, target):
        reason = self._publish_removal_reason(db, target)
        if reason:
            raise HTTPException(409, reason)

    def _validate_draft_ready(self, db, draft: Record, expected_version: int) -> str | None:
        if not live_record(draft, "drafts"):
            return "稿件不存在"
        p = draft.payload
        if p.get("approved_version") != expected_version or p.get("version") != expected_version:
            return "稿件批准版本已变更或失效，请重新审核"
        rules = self._settings(db).get("rules", {})
        if any(not c["passed"] and c["blocking"] for c in draft_checks(db, p, rules)):
            return "稿件不再满足审稿阻塞规则"
        acked_ids = {
            str(item.get("id") or "")
            for item in (p.get("approved_with_warnings") or [])
            if isinstance(item, dict)
        }
        for src_id in set(p.get("source_ids", [])) | {x["id"] for x in p.get("sources", [])}:
            src = db.get(Record, src_id)
            if not verified_document(src) and f"source:{src_id}" not in acked_ids:
                return "引用知识已失效或过期"
        return None

    def _check_daily_limit(self, db, account_id: str, planned_at_utc: str, *, exclude_attempt_id: str | None = None) -> None:
        target_day = _shanghai_day_of(planned_at_utc)
        targets = {t.id: t for t in db.scalars(select(PublishTarget).where(PublishTarget.account_id == account_id))}
        if not targets:
            return
        used = 0
        for att in db.scalars(select(PublishAttempt).where(PublishAttempt.target_id.in_(list(targets.keys())))):
            if exclude_attempt_id and att.id == exclude_attempt_id:
                continue
            t = targets[att.target_id]
            if _shanghai_day_of(t.planned_at_utc) == target_day and att.state in ACTIVE_DAILY_ATTEMPT_STATES:
                used += 1
        if used >= DAILY_LIMIT_PER_ACCOUNT:
            raise HTTPException(409, f"该账号在 {target_day}（北京时间）已达每日 {DAILY_LIMIT_PER_ACCOUNT} 条发布上限")

    def _asset_record_available(self, asset: Record | None) -> bool:
        if not live_record(asset, "assets"):
            return False
        p = asset.payload or {}
        if (p.get("storage_mode") or "server") == "local_path":
            return bool(str(p.get("local_path") or "").strip())
        local_p = self.app.state.data_dir / "assets" / asset.id
        storage = getattr(self.app.state, "storage", None)
        if storage is not None:
            return storage.record_file_exists(p, local_p)
        return local_p.is_file()

    def _asset_snapshot_meta(self, asset: Record | None) -> dict[str, Any] | None:
        if not asset:
            return None
        p = asset.payload or {}
        return {
            "asset_id": asset.id,
            "storage_mode": p.get("storage_mode") or "server",
            "local_path": p.get("local_path"),
            "owner_node_id": p.get("owner_node_id"),
            "hash": p.get("hash") or "",
            "filename": p.get("filename") or "",
            "bytes": int(p.get("bytes") or 0),
            "sort_order": int(p.get("sort_order") or 0),
        }

    def schedule_media(self, db, actor: User, draft: Record) -> dict[str, Any]:
        if package := package_for(db, draft):
            pkg = package_assets(db, self.app, actor, draft, package)
            return {**pkg, "images": list(pkg.get("images") or [])}
        assets: dict[str, Any] = {"images": []}
        stmt = select(Record).where(Record.kind == "assets")
        if draft.ip_id is not None:
            stmt = stmt.where(Record.ip_id == draft.ip_id)
        candidates = list(db.scalars(stmt.order_by(Record.created_at.desc(), Record.id.desc())))
        image_rows: list[Record] = []
        for row in candidates:
            p = row.payload or {}
            if (
                live_record(row, "assets")
                and p.get("source_type") != "ai_generated"
                and p.get("draft_id") == draft.id
                and p.get("draft_version") == draft.payload["version"]
                and can_record(db, actor, row)
                and self._asset_record_available(row)
            ):
                atype = p.get("type")
                if atype == "image":
                    image_rows.append(row)
                elif atype in ("video", "cover", "cover2"):
                    assets.setdefault(atype, row)
        image_rows.sort(
            key=lambda r: (
                int((r.payload or {}).get("sort_order") or 0),
                r.created_at or "",
                r.id,
            )
        )
        assets["images"] = image_rows[:35]
        if (
            not assets["images"]
            and assets.get("cover") is not None
            and (draft.payload or {}).get("skill") in ("tietu-writer", "moments-writer")
        ):
            assets["images"] = [assets["cover"]]
        return assets

    def _ensure_account_usable_for_publish(self, db, acc: PlatformAccount) -> None:
        if not acc.active:
            if (acc.account_status or "") == "deleted" or acc.deleted_at:
                raise HTTPException(409, "目标业务账号已逻辑删除，不可执行发布")
            raise HTTPException(409, "目标平台账号已从发布端移除")
        if (acc.account_status or "active") == "disabled":
            raise HTTPException(409, "目标业务账号已下线禁用，请先上线启用或改派账号")

    def _validate_local_media_node(self, db, actor: User | None, acc: PlatformAccount, media_rows: list[Record]) -> str | None:
        local_owner_nodes: dict[str, str] = {}
        for row in media_rows:
            p = row.payload or {}
            if (p.get("storage_mode") or "server") == "local_path":
                owner_node_id = str(p.get("owner_node_id") or "").strip()
                if owner_node_id:
                    local_owner_nodes[owner_node_id] = str(p.get("filename") or row.id)
        if not local_owner_nodes:
            return None
        if len(local_owner_nodes) > 1:
            raise HTTPException(
                409,
                "同一发布任务包含来自不同电脑的本机路径素材，请在同一台电脑上传或改用服务端托管素材",
            )
        owner_node_id, fname = next(iter(local_owner_nodes.items()))
        owner_node = db.get(ExecutorNode, owner_node_id)
        if not owner_node or owner_node.status == "revoked":
            raise HTTPException(
                409,
                f"素材「{fname}」所属的本机执行端已移除或解绑，请在当前电脑重新选择素材后再发布",
            )
        acc_owner_id = acc.owner_user_id or acc.bound_by
        if actor is not None and actor.role != "admin":
            if owner_node.owner_user_id and owner_node.owner_user_id not in (actor.id, acc_owner_id):
                raise HTTPException(
                    409,
                    f"素材「{fname}」为其他账号的本机自主上传路径资产，仅支持在原电脑发布",
                )
        elif acc_owner_id and owner_node.owner_user_id and owner_node.owner_user_id != acc_owner_id:
            raise HTTPException(
                409,
                f"素材「{fname}」为本机自主上传路径资产，仅支持在原电脑绑定的业务账号发布",
            )
        local_nid = get_current_local_node_id()
        if local_nid and local_nid != owner_node_id:
            raise HTTPException(
                409,
                f"素材「{fname}」为另一台电脑（{owner_node.name}）的本机路径资产，请在原电脑上发布或改用服务端上传素材",
            )
        return owner_node_id

    @staticmethod
    def _extract_local_media_owner_node(snap: dict[str, Any] | None) -> str | None:
        if not isinstance(snap, dict):
            return None
        for prefix in ("video", "cover", "cover2"):
            if (snap.get(f"{prefix}_storage_mode") or "server") == "local_path":
                oid = str(snap.get(f"{prefix}_owner_node_id") or "").strip()
                if oid:
                    return oid
        for img in snap.get("images") or []:
            if isinstance(img, dict) and (img.get("storage_mode") or "server") == "local_path":
                oid = str(img.get("owner_node_id") or "").strip()
                if oid:
                    return oid
        return None

    def _resolve_execution_node_for_target(
        self,
        db,
        acc: PlatformAccount,
        target: PublishTarget,
        *,
        actor: User | None = None,
    ) -> ExecutorNode | None:
        """Resolve which ExecutorNode should execute a publish/draft target."""
        snap = target.approved_snapshot_json if isinstance(target.approved_snapshot_json, dict) else {}
        local_media_node_id = self._extract_local_media_owner_node(snap)
        if local_media_node_id:
            node = db.get(ExecutorNode, local_media_node_id)
            if not node or node.status == "revoked":
                return None
            return node
        owner_id = acc.owner_user_id or target.created_by or acc.bound_by
        try:
            return self.router.resolve_node(
                db,
                node_id=None,
                actor=actor,
                owner_user_id=owner_id,
                preferred_node_id=acc.node_id,
            )
        except (ValueError, PermissionError):
            return None

    def resolve_background_node_for_target(
        self,
        db,
        acc: PlatformAccount,
        target: PublishTarget,
    ) -> ExecutorNode | None:
        """Resolve the ready node for background scheduler wakeup / execution."""
        snap = target.approved_snapshot_json if isinstance(target.approved_snapshot_json, dict) else {}
        local_media_node_id = self._extract_local_media_owner_node(snap)
        if local_media_node_id:
            node = db.get(ExecutorNode, local_media_node_id)
            if node and node.status != "revoked" and self.router.is_node_ready(node):
                return node
            return None
        owner_id = acc.owner_user_id or target.created_by or acc.bound_by
        picked = self.router.pick_best_owner_node(
            db,
            owner_id,
            preferred_node_id=acc.node_id,
            require_ready=True,
        )
        if picked:
            return picked
        if acc.node_id:
            ref = db.get(ExecutorNode, acc.node_id)
            if ref and ref.transport_mode == "agent_relay" and ref.status != "revoked" and self.router.is_node_ready(ref):
                return ref
        return None

    _CHANNELS_SHORT_TITLE_ALLOWED = re.compile(r"^[A-Za-z0-9\u4e00-\u9fff《》“”:+\-% ]+$")
    _CHANNELS_SHORT_TITLE_DISALLOWED = re.compile(r"[^A-Za-z0-9\u4e00-\u9fff《》“”:+\-% ]+")

    @classmethod
    def sanitize_channels_short_title(cls, raw: str) -> str:
        s = str(raw or "").strip()
        if not s:
            return ""
        s = s.replace("：", ":").replace("—", "-").replace("–", "-")
        s = cls._CHANNELS_SHORT_TITLE_DISALLOWED.sub(" ", s)
        s = re.sub(r"\s+", " ", s).strip()
        if len(s) > 16:
            s = s[:16].rstrip()
        return s

    @classmethod
    def validate_channels_short_title(cls, raw: Any) -> str | None:
        s = str(raw or "").strip()
        if not s:
            return "视频号短标题需 6–16 字，请填写合规短标题"
        if len(s) < 6 or len(s) > 16:
            return f"视频号短标题需 6–16 字（当前 {len(s)} 字）"
        if not cls._CHANNELS_SHORT_TITLE_ALLOWED.match(s):
            bad_chars: list[str] = []
            for ch in s:
                if not cls._CHANNELS_SHORT_TITLE_ALLOWED.match(ch) and ch not in bad_chars:
                    bad_chars.append(ch)
            shown = "".join(f"「{c}」" for c in bad_chars[:6])
            return f"视频号短标题包含不支持的字符：{shown}；仅支持中英文、数字、空格及《》“”:+- %"
        return None

    @classmethod
    def normalize_channels_platform_options(
        cls,
        platform_code: str,
        options: dict[str, Any] | None,
        *,
        fallback_title: str = "",
        strict: bool = True,
    ) -> dict[str, Any]:
        opts = dict(options or {}) if isinstance(options, dict) else {}
        if platform_code != "Channels":
            return opts
        raw_st = opts.get("CAT_shortTitle")
        if raw_st is not None and str(raw_st).strip():
            cleaned_in = str(raw_st).strip()
            err = cls.validate_channels_short_title(cleaned_in)
            if err and strict:
                raise HTTPException(422, err)
            opts["CAT_shortTitle"] = cleaned_in
            return opts
        auto_st = cls.sanitize_channels_short_title(fallback_title)
        if auto_st and cls.validate_channels_short_title(auto_st) is None:
            opts["CAT_shortTitle"] = auto_st
        return opts

    @staticmethod
    def _clean_tags(tags: Any) -> list[str]:
        if not tags:
            return []
        if isinstance(tags, str):
            raw = [t.strip() for t in re.split(r"[,，\s]+", tags) if t.strip()]
        elif isinstance(tags, list):
            raw = [str(t or "").strip() for t in tags if str(t or "").strip()]
        else:
            raise HTTPException(422, "话题标签须为字符串数组")
        cleaned: list[str] = []
        for t in raw:
            val = t.lstrip("#").strip()[:50]
            if val and val not in cleaned:
                cleaned.append(val)
        return cleaned[:10]

    @staticmethod
    def _clean_comment(comment: Any) -> str | dict[str, Any] | None:
        if comment is None or comment == "":
            return None
        if isinstance(comment, str):
            val = comment.strip()
            return val[:1000] if val else None
        if isinstance(comment, dict):
            content = str(comment.get("content") or "").strip()
            if not content and not comment.get("contentList"):
                return None
            out: dict[str, Any] = {}
            if content:
                out["content"] = content[:1000]
            if isinstance(comment.get("contentList"), list):
                out["contentList"] = [str(x).strip()[:1000] for x in comment["contentList"] if str(x).strip()]
            if comment.get("isTop") is not None:
                out["isTop"] = bool(comment["isTop"])
            if comment.get("img"):
                img_val = str(comment["img"]).strip()
                if not re.fullmatch(r"\$ASSET:[A-Za-z0-9_-]{4,128}", img_val):
                    raise HTTPException(422, "追评图片仅支持已登记的素材资产引用")
                out["img"] = img_val
            return out or None
        raise HTTPException(422, "追评参数格式无效")

    def dispatch_schedule(
        self,
        actor: User,
        schedule_id: str,
        *,
        account_id: str,
        mode: str = "publish",
        content_type: str | None = None,
        schedule_owner: str = "server",
        platform_options: dict[str, Any] | None = None,
        tags: list[str] | None = None,
        comment: str | dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            result, created = self.queue_schedule(
                db, actor, db.get(Record, schedule_id), account_id=account_id, mode=mode,
                content_type=content_type, schedule_owner=schedule_owner, platform_options=platform_options,
                tags=tags, comment=comment,
            )
            db.commit()
        if created and (
            result.get("schedule_mode") == "immediate_draft"
            or (result["platform"] != "GongZhongHao" and (mode == "draft" or schedule_owner == "platform"))
            or result["planned_at_utc"] <= now()
        ):
            return self.execute_attempt(result["id"], actor=actor)
        return result

    def queue_schedule(
        self,
        db,
        actor: User,
        sched: Record | None,
        *,
        account_id: str,
        mode: str = "publish",
        content_type: str | None = None,
        schedule_owner: str = "server",
        platform_options: dict[str, Any] | None = None,
        schedule_mode: str | None = None,
        prepublish_lead_minutes: int | None = None,
        tags: list[str] | None = None,
        comment: str | dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any], bool]:
        if not (has_feature(db, actor, "ops-tasks") or has_feature(db, actor, "ops-calendar")):
            raise HTTPException(403, "当前角色没有发布任务权限")
        if mode not in ("draft", "publish"):
            raise HTTPException(422, "执行模式仅支持 draft 或 publish")
        if schedule_owner not in ("server", "platform"):
            raise HTTPException(422, "定时归属仅支持 server 或 platform")
        if schedule_mode is not None and schedule_mode not in ("auto_publish", "scheduled_draft", "immediate_draft"):
            raise HTTPException(422, "调度策略仅支持 auto_publish、scheduled_draft 或 immediate_draft")

        if not live_record(sched, "schedules"):
            raise HTTPException(404, "发布排期不存在")
        require_record(db, actor, sched, write=True)
        sp = sched.payload
        schedule_id = sched.id
        if sp.get("status") in ("cancelled", "needs_review", "unknown", "published"):
            raise HTTPException(409, "当前排期状态不允许派发")
        if sp.get("execution_mode") == "manual":
            raise HTTPException(409, "人工发布任务请在平台发表后登记凭证")
        if sp.get("account_id") and sp["account_id"] != account_id:
            raise HTTPException(409, "请使用排期指定的发布账号")
        if sp.get("publish_task_id"):
            raise HTTPException(409, "此排期已自动入队，请在发布任务中管理")

        if platform_options is not None and len(json.dumps(platform_options, ensure_ascii=False)) > 8000:
            raise HTTPException(422, "平台高级发布参数不能超过 8000 字符")
        acc = db.get(PlatformAccount, account_id)
        if not acc or not acc.active:
            raise HTTPException(404, "目标平台账号不存在")
        nodes = {n.id: n for n in db.scalars(select(ExecutorNode))}
        node = self._resolve_display_node(acc, nodes, actor=actor)
        if not self._can_access_account(db, actor, acc, node, write=True):
            raise HTTPException(403, "没有此平台账号的操作权限")
        self._enforce_local_node_owner(actor, acc, node)
        self._ensure_account_usable_for_publish(db, acc)
        if PLATFORM_CODE_MAP.get(sp.get("platform")) != acc.platform:
            raise HTTPException(422, "平台账号与排期的发布平台不一致")

        draft = db.get(Record, sp["draft_id"])
        if live_record(draft, "drafts"):
            require_record(db, actor, draft)
        err = self._validate_draft_ready(db, draft, int(sp["version"]))
        if err:
            raise HTTPException(409, err)

        is_wechat = acc.platform == "GongZhongHao"
        draft_media = self.schedule_media(db, actor, draft)

        asset = db.get(Record, sp.get("asset_id") or "")
        if not live_record(asset, "assets"):
            asset = draft_media.get("video")
        if asset:
            require_record(db, actor, asset)

        if "cover_asset_id" in sp:
            cover_asset = db.get(Record, sp["cover_asset_id"]) if sp["cover_asset_id"] else None
            if cover_asset:
                require_record(db, actor, cover_asset)
        else:
            cover_asset = draft_media.get("cover")

        if "cover2_asset_id" in sp:
            cover2_asset = db.get(Record, sp["cover2_asset_id"]) if sp["cover2_asset_id"] else None
            if cover2_asset:
                require_record(db, actor, cover2_asset)
        else:
            cover2_asset = draft_media.get("cover2")

        if "image_asset_ids" in sp and isinstance(sp.get("image_asset_ids"), list):
            image_assets: list[Record] = []
            for iid in sp["image_asset_ids"]:
                img = db.get(Record, iid)
                if live_record(img, "assets") and img.payload.get("type") == "image":
                    require_record(db, actor, img)
                    image_assets.append(img)
        else:
            image_assets = list(draft_media.get("images") or [])

        raw_ct = content_type or sp.get("content_type")
        if is_wechat:
            resolved_content_type = "wechat_draft"
        elif raw_ct in ("video", "pics"):
            resolved_content_type = raw_ct
        elif asset and asset.payload.get("draft_version") == draft.payload["version"]:
            resolved_content_type = "video"
        elif image_assets:
            resolved_content_type = "pics"
        else:
            resolved_content_type = "video"

        if resolved_content_type == "video":
            if not asset or asset.payload.get("draft_version") != draft.payload["version"]:
                raise HTTPException(409, "当前已批准稿件缺少视频资产或版本不匹配，请先在「拍摄上传」关联视频")
            media_to_check = [m for m in (asset, cover_asset, cover2_asset) if m is not None]
            self._validate_local_media_node(db, actor, acc, media_to_check)
        elif resolved_content_type == "pics":
            valid_images = [img for img in image_assets if img.payload.get("draft_version") == draft.payload["version"]]
            if not valid_images:
                raise HTTPException(409, "当前已批准稿件缺少图文/长图图片资产，请先在「拍摄上传」关联图片")
            if len(valid_images) > 35:
                raise HTTPException(422, "单条图文作品最多支持 35 张图片")
            image_assets = valid_images
            # Validate platform supports pics (check cached publish-options first, fallback to built-in profile)
            cache_row = db.get(Record, f"publish-options-cache:{acc.platform}")
            cached_ct = (cache_row.payload or {}).get("data", {}).get("contentTypes") if (cache_row and isinstance(cache_row.payload, dict)) else None
            profile_ct = (self._PLATFORM_PUBLISH_PROFILES.get(acc.platform) or {}).get("contentTypes") or ["video", "pics"]
            allowed_ct = self._normalize_content_types(cached_ct, profile_ct, platform_code=acc.platform)
            if "pics" not in allowed_ct:
                raise HTTPException(422, f"平台「{PLATFORM_CN_MAP.get(acc.platform, acc.platform)}」当前仅支持视频发布，不支持图文/长图")
            media_to_check = list(image_assets) + ([cover_asset] if cover_asset else [])
            self._validate_local_media_node(db, actor, acc, media_to_check)
        elif is_wechat:
            if cover_asset and (cover_asset.payload or {}).get("storage_mode") == "local_path":
                raise HTTPException(422, "公众号封面由服务端直传微信草稿箱，请改用服务端上传封面图")
            valid_wx_images = [img for img in image_assets if img.payload.get("draft_version") == draft.payload["version"]]
            if any((img.payload or {}).get("storage_mode") == "local_path" for img in valid_wx_images):
                raise HTTPException(422, "公众号正文配图需上传至服务端托管，不支持本机路径模式")
            image_assets = valid_wx_images

        planned_utc = datetime.fromisoformat(sp["planned_at"]).astimezone(timezone.utc).isoformat()
        if is_wechat:
            wx_creds = self._wechat_creds_for_account(db, acc)
            if schedule_mode == "scheduled_draft":
                resolved_schedule_mode = "scheduled_draft"
                effective_mode = "draft"
            elif schedule_mode == "auto_publish" or (schedule_mode is None and mode == "publish" and wx_creds["configured"] and wx_creds["certified"]):
                if not wx_creds["configured"]:
                    raise HTTPException(422, "自动正式发表需要先配置公众号 AppID/AppSecret，请先在「账号与授权」或「系统设置」配置")
                if not wx_creds["certified"]:
                    raise HTTPException(422, "仅已认证公众号支持自动正式发表（freepublish），未认证号请选择「推草稿箱」模式")
                resolved_schedule_mode = "auto_publish"
                effective_mode = "publish"
            else:
                resolved_schedule_mode = "immediate_draft"
                effective_mode = "draft"
            effective_owner = "server"
        elif schedule_mode == "scheduled_draft":
            resolved_schedule_mode = "scheduled_draft"
            effective_mode = "draft"
            effective_owner = "server"
        elif schedule_mode == "immediate_draft" or (schedule_mode is None and mode == "draft"):
            resolved_schedule_mode = "immediate_draft"
            effective_mode = "draft"
            effective_owner = "server"
        else:
            resolved_schedule_mode = "auto_publish"
            effective_mode = "publish"
            effective_owner = schedule_owner

        ex_settings = self._settings(db).get("executor", {})
        default_lead = int(ex_settings.get("prepublish_lead_minutes", 120))
        lead_minutes = int(prepublish_lead_minutes) if prepublish_lead_minutes is not None else default_lead
        lead_minutes = max(0, min(lead_minutes, 1440))
        planned_dt = _parse_iso(planned_utc)
        prepublish_at_utc: str | None = None
        if not is_wechat and resolved_schedule_mode == "auto_publish" and effective_owner == "server" and planned_dt is not None:
            prepublish_at_utc = (planned_dt - timedelta(minutes=lead_minutes)).isoformat()
        elif resolved_schedule_mode == "scheduled_draft":
            prepublish_at_utc = planned_utc

        desc_text = (
            draft.payload.get("body", "")
            if is_wechat
            else (
                video_publish_copy(draft.payload)
                or (str(draft.payload.get("body") or "").strip()[:1000] if resolved_content_type == "pics" else "")
            )
        )
        raw_tags_input = tags if tags is not None else sp.get("tags")
        clean_tags = self._clean_tags(raw_tags_input)
        if not clean_tags and not is_wechat and raw_tags_input is None:
            from ..writing import extract_draft_hashtags
            clean_tags = self._clean_tags(extract_draft_hashtags(draft.payload, fallback_text=desc_text))
        clean_comment = self._clean_comment(comment if comment is not None else sp.get("comment"))
        use_video = asset if resolved_content_type == "video" else None
        use_cover2 = cover2_asset if (resolved_content_type == "video" and acc.platform in ("Douyin", "Channels")) else None
        use_images = image_assets if resolved_content_type in ("pics", "wechat_draft") else []

        merged_opts = dict(platform_options) if isinstance(platform_options, dict) else {}
        if acc.platform == "Channels":
            merged_opts = self.normalize_channels_platform_options(
                acc.platform,
                merged_opts,
                fallback_title=str(draft.payload.get("title") or ""),
                strict=True,
            )

        snapshot: dict[str, Any] = {
            "content_type": resolved_content_type,
            "title": draft.payload.get("title", ""),
            "desc": desc_text,
            "video_asset_id": use_video.id if use_video else None,
            "video_storage_mode": (use_video.payload.get("storage_mode") or "server") if use_video else None,
            "video_local_path": use_video.payload.get("local_path") if use_video else None,
            "video_owner_node_id": use_video.payload.get("owner_node_id") if use_video else None,
            "video_bytes": int(use_video.payload.get("bytes") or 0) if use_video else None,
            "video_hash": use_video.payload.get("hash") if use_video else None,
            "video_filename": use_video.payload.get("filename") if use_video else None,
            "cover_asset_id": cover_asset.id if cover_asset else None,
            "cover_storage_mode": (cover_asset.payload.get("storage_mode") or "server") if cover_asset else None,
            "cover_local_path": cover_asset.payload.get("local_path") if cover_asset else None,
            "cover_owner_node_id": cover_asset.payload.get("owner_node_id") if cover_asset else None,
            "cover_bytes": int(cover_asset.payload.get("bytes") or 0) if cover_asset else None,
            "cover_hash": cover_asset.payload.get("hash") if cover_asset else None,
            "cover_filename": cover_asset.payload.get("filename") if cover_asset else None,
            "cover2_asset_id": use_cover2.id if use_cover2 else None,
            "cover2_storage_mode": (use_cover2.payload.get("storage_mode") or "server") if use_cover2 else None,
            "cover2_local_path": use_cover2.payload.get("local_path") if use_cover2 else None,
            "cover2_owner_node_id": use_cover2.payload.get("owner_node_id") if use_cover2 else None,
            "cover2_bytes": int(use_cover2.payload.get("bytes") or 0) if use_cover2 else None,
            "cover2_hash": use_cover2.payload.get("hash") if use_cover2 else None,
            "cover2_filename": use_cover2.payload.get("filename") if use_cover2 else None,
            "images": [self._asset_snapshot_meta(img) for img in use_images],
            "tags": clean_tags,
            "comment": clean_comment,
            "platform_options": merged_opts,
            **(
                {
                    "wechat_layout": (
                        (platform_options or {}).get("wechat_layout")
                        or (draft.payload.get("wechat_layout") if isinstance(draft.payload.get("wechat_layout"), dict) else None)
                    )
                }
                if is_wechat
                else {}
            ),
        }
        snap_hash = _publish_snapshot_hash(snapshot)
        idem_mode = effective_mode if schedule_mode is None else f"{effective_mode}:{resolved_schedule_mode}"
        idem_key = hashlib.sha256(f"{schedule_id}|{acc.id}|{snap_hash}|{idem_mode}".encode()).hexdigest()

        idempotency_keys = [idem_key]
        if not is_wechat and snapshot["desc"] != draft.payload.get("body", ""):
            legacy_hash = _publish_snapshot_hash({**snapshot, "desc": draft.payload.get("body", "")})
            idempotency_keys.append(hashlib.sha256(f"{schedule_id}|{acc.id}|{legacy_hash}|{idem_mode}".encode()).hexdigest())
        existing_attempt = db.scalar(select(PublishAttempt).where(PublishAttempt.idempotency_key.in_(idempotency_keys)))
        if existing_attempt:
            t = db.get(PublishTarget, existing_attempt.target_id)
            if not self._can_access_target(db, actor, t, write=True):
                raise HTTPException(409, "此排期已存在其他账号提交的执行记录")
            return _attempt_dict(existing_attempt, t, acc), False

        self._check_daily_limit(db, acc.id, planned_utc)
        target = PublishTarget(
            id=uid(),
            schedule_id=schedule_id,
            ip_id=sched.ip_id,
            draft_id=draft.id,
            draft_version=int(sp["version"]),
            account_id=acc.id,
            platform=acc.platform,
            content_type=resolved_content_type,
            schedule_owner=effective_owner,
            approved_snapshot_json=snapshot,
            snapshot_hash=snap_hash,
            planned_at_utc=planned_utc,
            execution_mode=effective_mode,
            schedule_mode=resolved_schedule_mode,
            prepublish_lead_minutes=lead_minutes,
            prepublish_at_utc=prepublish_at_utc,
            status="QUEUED",
            created_by=actor.id,
        )
        attempt = PublishAttempt(
            id=uid(),
            target_id=target.id,
            attempt_no=1,
            idempotency_key=idem_key,
            state="QUEUED",
            node_id=node.id if node else acc.node_id,
            node_name_snapshot=node.name if node else None,
        )
        db.add(target)
        db.add(attempt)
        db.flush()
        _record_publish_event(
            db,
            target=target,
            attempt_id=attempt.id,
            event_type="CREATED",
            status_after="pending",
            actor=actor.username or actor.id,
            to_planned_at_utc=planned_utc,
            detail={
                "content_type": resolved_content_type,
                "schedule_mode": resolved_schedule_mode,
                "schedule_owner": effective_owner,
                "prepublish_lead_minutes": lead_minutes,
                "prepublish_at_utc": prepublish_at_utc,
            },
        )
        return _attempt_dict(attempt, target, acc), True

    def _apply_draft_retry_or_fail(
        self,
        db,
        att: PublishAttempt,
        target: PublishTarget,
        *,
        error_class: str,
        error_message: str,
        actor_label: str,
        now_dt: datetime | None = None,
    ) -> None:
        current_dt = now_dt or datetime.now(timezone.utc)
        planned_dt = _parse_iso(target.planned_at_utc)
        ex = self._settings(db).get("executor", {})
        max_retries = int(ex.get("draft_retry_max", 2))
        interval_min = int(ex.get("draft_retry_interval_minutes", 15))
        retries = int(target.draft_retry_count or 0)
        next_retry_dt = current_dt + timedelta(minutes=interval_min)
        target.last_error_stage = "draft"

        if (
            target.schedule_mode == "auto_publish"
            and retries < max_retries
            and planned_dt is not None
            and next_retry_dt < planned_dt
        ):
            target.draft_retry_count = retries + 1
            target.next_draft_retry_at_utc = next_retry_dt.isoformat()
            att.state = "RETRYABLE_FAILED"
            target.status = "RETRYABLE_FAILED"
            att.error_class = error_class
            att.error_message = error_message
            att.verification_status = "confirmed_failed"
            att.last_verified_at = current_dt.isoformat()
            att.verification_detail = (
                f"草稿推送失败（{error_message}），将在 {_to_shanghai_schedule(target.next_draft_retry_at_utc)} "
                f"自动第 {target.draft_retry_count}/{max_retries} 次重试"
            )
            _record_publish_event(
                db,
                target=target,
                attempt_id=att.id,
                event_type="DRAFT_RETRY_SCHEDULED",
                status_after="failed",
                actor=actor_label,
                created_at=current_dt.isoformat(),
                detail={
                    "retry_count": target.draft_retry_count,
                    "max_retries": max_retries,
                    "next_retry_at_utc": target.next_draft_retry_at_utc,
                    "error_class": error_class,
                    "error_message": error_message,
                },
            )
        else:
            target.next_draft_retry_at_utc = None
            att.state = "REJECTED"
            target.status = "REJECTED"
            att.error_class = error_class
            att.error_message = error_message
            att.verification_status = "confirmed_failed"
            att.last_verified_at = current_dt.isoformat()
            att.verification_detail = f"草稿阶段失败：{error_message}"
            _record_publish_event(
                db,
                target=target,
                attempt_id=att.id,
                event_type="DRAFT_FAILED",
                status_after="failed",
                actor=actor_label,
                created_at=current_dt.isoformat(),
                detail={
                    "retry_count": retries,
                    "error_class": error_class,
                    "error_message": error_message,
                },
            )

    def execute_prepublish_draft(
        self,
        attempt_id: str,
        *,
        actor: User | None = None,
        now_dt: datetime | None = None,
    ) -> dict[str, Any]:
        return self._execute_draft_or_publish_attempt(
            attempt_id,
            actor=actor,
            force_prepublish_draft=True,
            now_dt=now_dt,
        )

    def execute_attempt(self, attempt_id: str, *, actor: User | None = None) -> dict[str, Any]:
        return self._execute_draft_or_publish_attempt(
            attempt_id,
            actor=actor,
            force_prepublish_draft=False,
        )

    @staticmethod
    def _build_media_arg_and_ref(
        *,
        asset_id: str | None,
        storage_mode: str | None,
        local_path: str | None,
        sha256: str | None,
        filename: str | None,
        file_bytes: int | None,
        media_refs: list[MediaRef],
    ) -> str | None:
        if not asset_id:
            return None
        if (storage_mode or "server") == "local_path" and local_path:
            return str(local_path)
        media_refs.append(
            MediaRef(
                asset_id=asset_id,
                sha256=str(sha256 or ""),
                filename=str(filename or "media.bin"),
                bytes=int(file_bytes or 0),
            )
        )
        return f"$ASSET:{asset_id}"

    def _finalize_attempt_from_result(
        self,
        attempt_id: str,
        *,
        tool_name: str,
        res: VcatActionResult,
        actor: User | None,
        force_prepublish_draft: bool = False,
        now_dt: datetime | None = None,
    ) -> dict[str, Any]:
        actor_label = (actor.username or actor.id) if actor else "system:publish-service"
        current_dt = now_dt or datetime.now(timezone.utc)
        current_utc = current_dt.isoformat()
        verify_kind: str | None = None

        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            att = db.get(PublishAttempt, attempt_id)
            if not att:
                raise HTTPException(404, "执行记录不存在")
            target = db.get(PublishTarget, att.target_id)
            acc = db.get(PlatformAccount, target.account_id)
            if att.state != "SUBMITTING":
                if res.ok and res.status != "IN_PROGRESS" and att.verification_status == "verifying":
                    pending_verify = (
                        "draft"
                        if att.state == "DRAFT_PUSHED"
                        else ("publish" if att.state in ("PUBLISHING", "PLATFORM_SCHEDULED") else None)
                    )
                    if pending_verify == "draft":
                        db.rollback()
                        return self._verify_draft_attempt(attempt_id, actor=actor, raise_on_error=False, now_dt=current_dt)
                    if pending_verify == "publish":
                        db.rollback()
                        return self._reconcile_publish_attempt_internal(attempt_id, actor=actor, raise_on_error=False)
                return _attempt_dict(att, target, acc)

            if res.status == "IN_PROGRESS":
                att.verification_status = "verifying"
                att.last_progress_at = att.last_progress_at or current_utc
                if res.error_message and not att.verification_detail:
                    att.verification_detail = res.error_message
                att.updated_at = current_utc
                db.commit()
                return _attempt_dict(att, target, acc)

            att.lease_until = None
            att.updated_at = current_utc
            att.last_progress_at = current_utc
            if res.ok:
                payload = res.payload if isinstance(res.payload, dict) else {}
                if tool_name == "vcat_create_draft":
                    draft_id_val = str(payload.get("draftId") or payload.get("id") or "")
                    att.state = "DRAFT_PUSHED"
                    att.vendor_draft_id = draft_id_val
                    att.verification_status = "verifying"
                    att.verification_detail = "草稿已提交本机发布端，正在回读草稿箱确认..."
                    target.status = "DRAFT_PUSHED"
                    target.vcat_draft_id = draft_id_val
                    target.draft_pushed_at_utc = current_utc
                    target.draft_retry_count = 0
                    target.next_draft_retry_at_utc = None
                    target.last_error_stage = None
                    verify_kind = "draft"
                else:
                    att.vendor_local_id = _extract_remote_local_id(res.payload)
                    remote_batch = payload.get("batchSource") or payload.get("batchName")
                    if isinstance(remote_batch, str) and remote_batch.strip():
                        att.vendor_batch_name = remote_batch.strip()
                    att.state = "PLATFORM_SCHEDULED" if target.schedule_owner == "platform" else "PUBLISHING"
                    att.verification_status = "verifying"
                    att.verification_detail = (
                        "草稿已转为发布任务，正在查询确认平台结果..."
                        if tool_name == "vcat_publish_draft"
                        else "已提交本机发布端，正在上传并查询确认平台发布结果..."
                    )
                    target.status = att.state
                    verify_kind = "publish"
            elif res.status == "NODE_OFFLINE":
                att.state = "WAITING_CLIENT_ONLINE"
                att.error_class = "NODE_OFFLINE"
                att.error_message = res.error_message or "本机执行端离线，已挂起等待重连上线后自动续发"
                att.verification_status = "confirmed_failed"
                att.verification_detail = att.error_message
                target.status = att.state
                target.last_error_stage = "draft" if tool_name == "vcat_create_draft" else "publish"
                _record_publish_event(
                    db,
                    target=target,
                    attempt_id=att.id,
                    event_type="DRAFT_FAILED" if tool_name == "vcat_create_draft" else "PUBLISH_FAILED",
                    status_after="failed",
                    actor=actor_label,
                    created_at=current_utc,
                    detail={"error_class": "NODE_OFFLINE", "error_message": att.error_message},
                )
            elif res.status in ("TIMEOUT", "UNKNOWN"):
                att.state = "UNKNOWN"
                att.error_class = res.status
                att.error_message = res.error_message or "提交响应超时，结果未知，系统将自动反查发布任务列表"
                att.verification_status = "verifying"
                att.verification_detail = "提交超时，系统将自动按批次核对本机发布端任务列表确认结果"
                target.status = "UNKNOWN"
                target.last_error_stage = "draft" if tool_name == "vcat_create_draft" else "publish"
            elif res.error_class == "ACCOUNT_LOGIN_EXPIRED" or _is_login_expired_error(
                res.error_message, res.payload, status=res.status
            ):
                if acc and acc.active and acc.platform != "GongZhongHao":
                    _apply_account_login_status(acc, "登录失效", source="action_error", checked_at=current_utc)
                att.state = "REJECTED"
                target.status = "REJECTED"
                target.next_draft_retry_at_utc = None
                target.last_error_stage = "draft" if tool_name == "vcat_create_draft" else "publish"
                att.error_class = "ACCOUNT_LOGIN_EXPIRED"
                att.error_message = res.error_message or "业务账号登录已失效，请点击账号旁「登录」角标扫码重登录后重试"
                att.verification_status = "confirmed_failed"
                att.last_verified_at = current_utc
                att.verification_detail = att.error_message
                _record_publish_event(
                    db,
                    target=target,
                    attempt_id=att.id,
                    event_type="DRAFT_FAILED" if tool_name == "vcat_create_draft" else "PUBLISH_FAILED",
                    status_after="failed",
                    actor=actor_label,
                    created_at=current_utc,
                    detail={"error_class": "ACCOUNT_LOGIN_EXPIRED", "error_message": att.error_message},
                )
            elif res.error_class == "LOCAL_FILE_MISSING":
                # Local file was moved/deleted — fail fast without futile auto-retries
                att.state = "REJECTED"
                target.status = "REJECTED"
                target.next_draft_retry_at_utc = None
                target.last_error_stage = "draft" if tool_name == "vcat_create_draft" else "publish"
                att.error_class = "LOCAL_FILE_MISSING"
                att.error_message = res.error_message or "本机媒体文件不存在或已被移动，请重新关联本地路径后再发布"
                att.verification_status = "confirmed_failed"
                att.last_verified_at = current_utc
                att.verification_detail = att.error_message
                _record_publish_event(
                    db,
                    target=target,
                    attempt_id=att.id,
                    event_type="DRAFT_FAILED" if tool_name == "vcat_create_draft" else "PUBLISH_FAILED",
                    status_after="failed",
                    actor=actor_label,
                    created_at=current_utc,
                    detail={"error_class": "LOCAL_FILE_MISSING", "error_message": att.error_message},
                )
            elif force_prepublish_draft:
                self._apply_draft_retry_or_fail(
                    db,
                    att,
                    target,
                    error_class="DRAFT_REJECTED",
                    error_message=res.error_message or "草稿提交失败",
                    actor_label=actor_label,
                    now_dt=current_dt,
                )
            else:
                att.state = "REJECTED"
                target.status = "REJECTED"
                target.last_error_stage = "draft" if tool_name == "vcat_create_draft" else "publish"
                att.error_class = "DRAFT_REJECTED" if tool_name == "vcat_create_draft" else "PLATFORM_REJECTED"
                att.error_message = res.error_message or "提交被平台或发布端拒绝"
                att.verification_status = "confirmed_failed"
                att.last_verified_at = current_utc
                att.verification_detail = f"提交失败：{att.error_message}"
                _record_publish_event(
                    db,
                    target=target,
                    attempt_id=att.id,
                    event_type="DRAFT_FAILED" if tool_name == "vcat_create_draft" else "PUBLISH_FAILED",
                    status_after="failed",
                    actor=actor_label,
                    created_at=current_utc,
                    detail={"error_class": att.error_class, "error_message": att.error_message},
                )
            db.commit()
            result_dict = _attempt_dict(att, target, acc)

        if verify_kind == "draft":
            return self._verify_draft_attempt(attempt_id, actor=actor, raise_on_error=False, now_dt=current_dt)
        if verify_kind == "publish":
            return self._reconcile_publish_attempt_internal(attempt_id, actor=actor, raise_on_error=False)
        return result_dict

    def handle_async_command_result(self, action_id: str, *, now_dt: datetime | None = None) -> bool:
        """Finalize a SUBMITTING PublishAttempt whose AgentCommand completed asynchronously."""
        from .agent_routes import _parse_attempt_id_from_action

        attempt_id = _parse_attempt_id_from_action(action_id)
        if not attempt_id:
            return False
        with self.Session() as db:
            cmd = db.scalar(select(AgentCommand).where(AgentCommand.action_id == action_id))
            if not cmd or cmd.status not in ("succeeded", "failed", "unknown"):
                return False
            att = db.get(PublishAttempt, attempt_id)
            if not att or att.state != "SUBMITTING":
                return False
            target = db.get(PublishTarget, att.target_id)
            if not target:
                return False
            raw_res = cmd.result_json or {}
            status_map = {"succeeded": "SUCCEEDED", "failed": "FAILED", "unknown": "UNKNOWN"}
            res = VcatActionResult(
                action_id=action_id,
                ok=bool(raw_res.get("ok", cmd.status == "succeeded")),
                status=status_map.get(cmd.status, "UNKNOWN"),
                payload=raw_res.get("payload"),
                error_message=raw_res.get("error_message"),
                error_class=raw_res.get("error_class"),
                executed_at=cmd.finished_at or now(),
            )
            tool_name = cmd.tool_name
            force_prepublish = (
                tool_name == "vcat_create_draft"
                and (target.schedule_mode or "auto_publish") == "auto_publish"
                and target.execution_mode == "publish"
            )
        self._finalize_attempt_from_result(
            attempt_id,
            tool_name=tool_name,
            res=res,
            actor=None,
            force_prepublish_draft=force_prepublish,
            now_dt=now_dt,
        )
        return True

    def reconcile_finished_submitting_commands(self, *, now_dt: datetime | None = None) -> int:
        """Catch any SUBMITTING attempts whose AgentCommand already finished (crash-safe fallback)."""
        action_ids: list[str] = []
        with self.Session() as db:
            submitting = list(db.scalars(select(PublishAttempt).where(PublishAttempt.state == "SUBMITTING")))
            for att in submitting:
                cand_keys = [f"attempt-{att.id}-{att.attempt_no}", f"attempt-{att.id}"]
                cmd = db.scalar(
                    select(AgentCommand).where(
                        AgentCommand.action_id.in_(cand_keys),
                        AgentCommand.status.in_(("succeeded", "failed", "unknown")),
                    )
                )
                if cmd:
                    action_ids.append(cmd.action_id)
        count = 0
        for aid in action_ids:
            if self.handle_async_command_result(aid, now_dt=now_dt):
                count += 1
        return count

    def _dispatch_wechat_attempt(
        self,
        attempt_id: str,
        *,
        actor_label: str,
        wx_call: dict[str, Any],
    ) -> dict[str, Any]:
        from contextlib import ExitStack

        call_args = dict(wx_call)
        oss_assets: dict[str, dict[str, Any]] = call_args.pop("_oss_assets", None) or {}
        storage = getattr(self.app.state, "storage", None)

        def _mat(stack: ExitStack, p: Path | None) -> Path | None:
            if p is None or p.is_file():
                return p
            meta = oss_assets.get(p.name)
            if meta and storage is not None:
                try:
                    return stack.enter_context(storage.materialize_record_path(meta, p))
                except FileNotFoundError:
                    return None
            return p

        # Run WeChat cover/image upload & draft push completely outside any DB session.
        with ExitStack() as stack:
            if oss_assets and storage is not None:
                call_args["cover_path"] = _mat(stack, call_args.get("cover_path"))
                call_args["body_image_paths"] = [
                    mp for mp in (_mat(stack, bp) for bp in (call_args.get("body_image_paths") or [])) if mp is not None
                ]
                if isinstance(call_args.get("blocks_assets"), dict):
                    call_args["blocks_assets"] = {
                        aid: mp
                        for aid, bp in call_args["blocks_assets"].items()
                        if (mp := _mat(stack, bp)) is not None
                    }
                if isinstance(call_args.get("extra_articles"), list):
                    mat_extras = []
                    for art in call_args["extra_articles"]:
                        art_copy = dict(art)
                        art_copy["cover_path"] = _mat(stack, art_copy.get("cover_path"))
                        art_copy["body_image_paths"] = [
                            mp for mp in (_mat(stack, bp) for bp in (art_copy.get("body_image_paths") or [])) if mp is not None
                        ]
                        if isinstance(art_copy.get("blocks_assets"), dict):
                            art_copy["blocks_assets"] = {
                                aid: mp
                                for aid, bp in art_copy["blocks_assets"].items()
                                if (mp := _mat(stack, bp)) is not None
                            }
                        mat_extras.append(art_copy)
                    call_args["extra_articles"] = mat_extras
            wres = push_official_account_draft(**call_args)
        with self.Session() as db2:
            db2.connection().exec_driver_sql("BEGIN IMMEDIATE")
            a2 = db2.get(PublishAttempt, attempt_id)
            t2 = db2.get(PublishTarget, a2.target_id)
            if wres.ok and wres.published_state == "submitted" and wres.publish_id:
                a2.state = "PUBLISHING"
                a2.vendor_draft_id = wres.media_id
                a2.platform_post_id = wres.publish_id
                a2.remote_status = "freepublish_submitted"
                a2.error_message = None
                a2.verification_status = "verifying"
                img_note = f"（含 {wres.uploaded_body_images} 张正文插图）" if wres.uploaded_body_images else ""
                auto_cov_note = "（未设封面，已按当前排版主题自动生成默认封面）" if getattr(wres, "auto_cover_count", 0) else ""
                a2.verification_detail = f"已推送草稿并提交微信正式发表{img_note}{auto_cov_note}，系统将自动核对发表状态并回填文章链接"
                a2.last_verified_at = now()
                t2.status = "PUBLISHING"
                t2.vcat_draft_id = wres.media_id
                t2.draft_pushed_at_utc = now()
                t2.last_error_stage = None
                _record_publish_event(
                    db2,
                    target=t2,
                    attempt_id=a2.id,
                    event_type="PUBLISH_SUBMITTED",
                    status_after="publishing",
                    actor=actor_label,
                    detail={
                        "vcat_draft_id": wres.media_id,
                        "publish_id": wres.publish_id,
                        "uploaded_body_images": wres.uploaded_body_images,
                        "mode": wres.mode,
                    },
                )
            elif wres.ok:
                a2.state = "DRAFT_PUSHED"
                a2.vendor_draft_id = wres.media_id or f"manual-{a2.id[:8]}"
                img_note = f"（含 {wres.uploaded_body_images} 张正文插图）" if wres.uploaded_body_images else ""
                auto_cov_note = "（未设封面，已按当前排版主题自动生成默认封面，可在微信草稿箱更换）" if getattr(wres, "auto_cover_count", 0) else ""
                if wres.warning_message:
                    a2.error_message = wres.warning_message
                    a2.verification_detail = wres.warning_message
                elif wres.mode == "official_api":
                    a2.error_message = None
                    a2.verification_detail = f"已推送至微信公众号草稿箱{img_note}{auto_cov_note}，可一键转正式发表或前往公众平台后台群发"
                else:
                    a2.error_message = "已登记为公众号草稿待人工后台群发（未配置公众号API密钥）"
                    a2.verification_detail = a2.error_message
                a2.verification_status = "confirmed_success"
                a2.last_verified_at = now()
                t2.status = "DRAFT_PUSHED"
                t2.vcat_draft_id = a2.vendor_draft_id
                t2.draft_pushed_at_utc = now()
                t2.last_error_stage = None
                _record_publish_event(
                    db2,
                    target=t2,
                    attempt_id=a2.id,
                    event_type="DRAFT_SUCCEEDED",
                    status_after="draft_ready",
                    actor=actor_label,
                    detail={
                        "vcat_draft_id": a2.vendor_draft_id,
                        "uploaded_body_images": wres.uploaded_body_images,
                        "mode": wres.mode,
                    },
                )
            else:
                a2.state = "RETRYABLE_FAILED"
                a2.error_class = "WECHAT_DRAFT_ERROR"
                a2.error_message = wres.error_message
                a2.verification_status = "confirmed_failed"
                a2.verification_detail = f"公众号推送失败：{wres.error_message}"
                a2.last_verified_at = now()
                t2.status = "RETRYABLE_FAILED"
                t2.last_error_stage = "draft"
                _record_publish_event(
                    db2,
                    target=t2,
                    attempt_id=a2.id,
                    event_type="DRAFT_FAILED",
                    status_after="failed",
                    actor=actor_label,
                    detail={"error_message": wres.error_message},
                )
            a2.updated_at = now()
            db2.commit()
            return _attempt_dict(a2, t2, db2.get(PlatformAccount, t2.account_id))

    def _prepare_publish_attempt(
        self,
        attempt_id: str,
        *,
        actor: User | None,
        actor_label: str,
        force_prepublish_draft: bool,
        current_dt: datetime,
        current_utc: str,
    ) -> dict[str, Any]:
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            att = db.get(PublishAttempt, attempt_id)
            if not att:
                raise HTTPException(404, "执行记录不存在")
            target = db.get(PublishTarget, att.target_id)
            acc = db.get(PlatformAccount, target.account_id)
            node = self._resolve_execution_node_for_target(db, acc, target, actor=actor)
            if actor and not self._can_access_target(db, actor, target, write=True):
                raise HTTPException(403, "无权执行该发布任务")
            if att.state != "QUEUED":
                return {"kind": "done", "attempt": _attempt_dict(att, target, acc)}

            schedule = db.get(Record, target.schedule_id)
            owner_id = target.created_by or (schedule.owner_id if schedule else None)
            owner = db.get(User, owner_id) if owner_id else None
            draft = db.get(Record, target.draft_id)
            snap = dict(target.approved_snapshot_json or {})
            try:
                self._require_live_publish_schedule(db, target)
                if (
                    not owner
                    or not owner.active
                    or not (has_feature(db, owner, 'ops-tasks') or has_feature(db, owner, 'ops-calendar'))
                    or not self._can_access_account(db, owner, acc, node, write=True)
                ):
                    raise HTTPException(403, "提交者的发布账号权限已变更")
                self._enforce_local_node_owner(owner, acc, node)
                self._ensure_account_usable_for_publish(db, acc)
                if not live_record(schedule, "schedules"):
                    raise HTTPException(409, "发布排期不存在")
                require_record(db, owner, schedule, write=True)
                if schedule.payload.get("status") in ("cancelled", "needs_review", "unknown", "published"):
                    raise HTTPException(409, "当前排期状态不允许执行")
                if live_record(draft, "drafts"):
                    require_record(db, owner, draft)
                asset_ids_to_check: list[str] = []
                for field in ("video_asset_id", "cover_asset_id", "cover2_asset_id"):
                    key = snap.get(field)
                    if key:
                        asset_ids_to_check.append(str(key))
                for img in (snap.get("images") or []):
                    if isinstance(img, dict) and img.get("asset_id"):
                        asset_ids_to_check.append(str(img["asset_id"]))
                for key in asset_ids_to_check:
                    asset = db.get(Record, key)
                    if not live_record(asset, "assets"):
                        raise HTTPException(409, "发布素材已删除")
                    require_record(db, owner, asset)
                err = self._validate_draft_ready(db, draft, target.draft_version)
            except HTTPException as exc:
                err = exc.detail
            if err:
                att.state = "CANCELLED"
                att.error_class = "DRAFT_INVALID"
                att.error_message = err
                target.status = "NEEDS_REVIEW"
                target.last_error_stage = "draft" if (force_prepublish_draft or target.execution_mode == "draft") else "publish"
                _record_publish_event(
                    db,
                    target=target,
                    attempt_id=att.id,
                    event_type="DRAFT_FAILED" if target.last_error_stage == "draft" else "PUBLISH_FAILED",
                    status_after="failed",
                    actor=actor_label,
                    created_at=current_utc,
                    detail={"error_class": "DRAFT_INVALID", "error_message": err},
                )
                db.commit()
                return {"kind": "done", "attempt": _attempt_dict(att, target, acc)}

            if target.platform == "GongZhongHao":
                wx_creds = self._wechat_creds_for_account(db, acc, fallback_owner=owner)
                app_id = wx_creds["app_id"]
                app_secret = wx_creds["app_secret"]
                wx_opts = snap.get("platform_options") or {}
                oss_assets: dict[str, dict[str, Any]] = {}

                def _server_asset_path(aid: str | None) -> Path | None:
                    if not aid:
                        return None
                    p_local = self.app.state.data_dir / "assets" / aid
                    if p_local.is_file():
                        return p_local
                    arow = db.get(Record, aid)
                    if self._asset_record_available(arow) and (arow.payload or {}).get("storage_mode") != "local_path":
                        oss_assets[aid] = dict(arow.payload or {})
                        return p_local
                    return None

                cover_path = (
                    _server_asset_path(snap["cover_asset_id"])
                    if snap.get("cover_asset_id") and (snap.get("cover_storage_mode") or "server") != "local_path"
                    else None
                )
                body_image_paths: list[Path] = []
                for img_meta in (snap.get("images") or []):
                    if not isinstance(img_meta, dict):
                        continue
                    aid = img_meta.get("asset_id")
                    if aid and (img_meta.get("storage_mode") or "server") != "local_path":
                        p_img = _server_asset_path(aid)
                        if p_img is not None:
                            body_image_paths.append(p_img)
                # If cover/images were not captured in the initial snapshot (e.g. user uploaded cover before clicking retry),
                # dynamically inspect the live draft's attached server media so retry immediately picks it up.
                if cover_path is None and draft is not None:
                    live_media = self.schedule_media(db, owner, draft)
                    live_cov = live_media.get("cover")
                    if live_cov and (live_cov.payload or {}).get("storage_mode", "server") != "local_path":
                        p_cov = _server_asset_path(live_cov.id)
                        if p_cov is not None:
                            cover_path = p_cov
                    if not body_image_paths:
                        for live_img in (live_media.get("images") or []):
                            if (live_img.payload or {}).get("storage_mode", "server") != "local_path":
                                p_img = _server_asset_path(live_img.id)
                                if p_img is not None:
                                    body_image_paths.append(p_img)
                # WeChat draft/add requires a cover thumb_media_id; fallback to first body image if cover wasn't set
                if cover_path is None and body_image_paths:
                    cover_path = body_image_paths[0]
                    body_image_paths = body_image_paths[1:]

                want_auto_publish = bool(
                    target.execution_mode == "publish"
                    and not force_prepublish_draft
                    and wx_creds["configured"]
                    and wx_creds["certified"]
                )
                author = str(wx_opts.get("author") or wx_creds["author"] or "").strip()[:8]
                digest = str(wx_opts.get("digest") or "").strip()[:120]
                source_url = str(wx_opts.get("content_source_url") or "").strip()
                need_open_comment = 1 if (
                    wx_opts.get("need_open_comment")
                    if "need_open_comment" in wx_opts
                    else wx_creds["need_open_comment"]
                ) else 0
                only_fans = 1 if wx_opts.get("only_fans_can_comment") else 0

                wx_layout = wx_opts.get("wechat_layout") or snap.get("wechat_layout")
                if not wx_layout and wx_opts.get("theme_id"):
                    wx_layout = {"theme_id": str(wx_opts["theme_id"])}
                article_type = str(
                    wx_opts.get("article_type")
                    or (wx_layout.get("article_type") if isinstance(wx_layout, dict) else None)
                    or ("newspic" if (draft and (draft.payload or {}).get("skill") == "tietu-writer") else "news")
                ).strip().lower()
                if article_type not in ("news", "newspic"):
                    article_type = "news"

                def _resolve_block_asset_paths(layout_obj: dict | None) -> dict[str, Path]:
                    resolved_map: dict[str, Path] = {}
                    if not isinstance(layout_obj, dict) or not isinstance(layout_obj.get("blocks"), list):
                        return resolved_map
                    for blk in layout_obj["blocks"]:
                        if not isinstance(blk, dict):
                            continue
                        aids: list[str] = []
                        single_aid = str(blk.get("asset_id") or "").strip()
                        if single_aid:
                            aids.append(single_aid)
                        if isinstance(blk.get("asset_ids"), list):
                            for raw_id in blk["asset_ids"]:
                                s_id = str(raw_id or "").strip()
                                if s_id:
                                    aids.append(s_id)
                        for aid in aids:
                            if not aid or aid in resolved_map:
                                continue
                            arow = db.get(Record, aid)
                            if not live_record(arow, "assets"):
                                continue
                            if (arow.payload or {}).get("storage_mode") == "local_path":
                                continue
                            try:
                                require_record(db, owner, arow)
                            except HTTPException:
                                continue
                            fp = _server_asset_path(aid)
                            if fp is not None:
                                resolved_map[aid] = fp
                    return resolved_map

                blocks_assets = _resolve_block_asset_paths(wx_layout if isinstance(wx_layout, dict) else None)

                # Resolve optional secondary articles for multi-article draft bundle (`extra_draft_ids`)
                extra_articles: list[dict[str, Any]] = []
                raw_extra_ids = wx_opts.get("extra_draft_ids")
                if article_type != "newspic" and isinstance(raw_extra_ids, list):
                    for ex_id in raw_extra_ids[:7]:
                        ex_key = str(ex_id or "").strip()
                        if not ex_key or ex_key == draft.id:
                            continue
                        ex_draft = db.get(Record, ex_key)
                        if not live_record(ex_draft, "drafts"):
                            continue
                        try:
                            require_record(db, owner, ex_draft)
                        except HTTPException:
                            continue
                        ex_media = self.schedule_media(db, owner, ex_draft)
                        ex_cov = ex_media.get("cover")
                        ex_cov_path = (
                            _server_asset_path(ex_cov.id)
                            if ex_cov and (ex_cov.payload or {}).get("storage_mode", "server") != "local_path"
                            else None
                        )
                        ex_img_paths: list[Path] = []
                        for ex_img in (ex_media.get("images") or []):
                            if (ex_img.payload or {}).get("storage_mode", "server") != "local_path":
                                ep = _server_asset_path(ex_img.id)
                                if ep is not None:
                                    ex_img_paths.append(ep)
                        if ex_cov_path is None and ex_img_paths:
                            ex_cov_path = ex_img_paths[0]
                            ex_img_paths = ex_img_paths[1:]
                        ex_layout = (ex_draft.payload or {}).get("wechat_layout")
                        ex_layout_dict = ex_layout if isinstance(ex_layout, dict) else None
                        extra_articles.append({
                            "title": str((ex_draft.payload or {}).get("title") or ""),
                            "body": str((ex_draft.payload or {}).get("body") or ""),
                            "cover_path": ex_cov_path,
                            "body_image_paths": ex_img_paths,
                            "layout_config": ex_layout_dict,
                            "blocks_assets": _resolve_block_asset_paths(ex_layout_dict),
                        })

                att.state = "SUBMITTING"
                att.submit_started_at = current_utc
                db.commit()
                return {
                    "kind": "wechat",
                    "wx_call": {
                        "app_id": app_id,
                        "app_secret": app_secret,
                        "title": snap.get("title", ""),
                        "body": snap.get("desc", ""),
                        "cover_path": cover_path,
                        "author": author,
                        "body_image_paths": body_image_paths,
                        "digest": digest,
                        "content_source_url": source_url,
                        "need_open_comment": need_open_comment,
                        "only_fans_can_comment": only_fans,
                        "auto_publish": want_auto_publish,
                        "layout_config": wx_layout if isinstance(wx_layout, dict) else None,
                        "article_type": article_type,
                        "blocks_assets": blocks_assets,
                        "extra_articles": extra_articles or None,
                        "auto_default_cover": True,
                        "_oss_assets": oss_assets,
                    },
                }

            # Unified user multi-node / local-machine availability check before SUBMITTING
            is_draft_call = force_prepublish_draft or target.execution_mode == "draft"
            if not self.router.is_node_ready(node):
                att.state = "WAITING_CLIENT_ONLINE"
                att.error_class = "CLIENT_OFFLINE"
                att.error_message = "当前账号暂无在线本机执行端，已挂起等待上线后自动续发"
                att.verification_status = "confirmed_failed"
                att.verification_detail = att.error_message
                target.status = "WAITING_CLIENT_ONLINE"
                target.last_error_stage = "draft" if is_draft_call else "publish"
                _record_publish_event(
                    db,
                    target=target,
                    attempt_id=att.id,
                    event_type="DRAFT_FAILED" if is_draft_call else "PUBLISH_FAILED",
                    status_after="failed",
                    actor=actor_label,
                    created_at=current_utc,
                    detail={"error_class": "CLIENT_OFFLINE", "error_message": att.error_message},
                )
                db.commit()
                return {"kind": "done", "attempt": _attempt_dict(att, target, acc)}
            att.node_id = node.id
            att.node_name_snapshot = node.name
            exec_node_id = node.id
            account_id = acc.id

            description = video_publish_copy(draft.payload)
            if snap.get("desc") != description:
                snap = {**snap, "desc": description}
                target.approved_snapshot_json = snap
                target.snapshot_hash = _publish_snapshot_hash(snap)

            media_refs: list[MediaRef] = []
            content_type = target.content_type or snap.get("content_type") or "video"
            args: dict[str, Any] = {
                "uid": acc.vendor_uid,
                "title": snap.get("title", ""),
                "desc": description,
            }

            if content_type == "pics":
                image_args: list[str] = []
                for img in (snap.get("images") or []):
                    if not isinstance(img, dict):
                        continue
                    val = self._build_media_arg_and_ref(
                        asset_id=img.get("asset_id"),
                        storage_mode=img.get("storage_mode"),
                        local_path=img.get("local_path"),
                        sha256=img.get("hash"),
                        filename=img.get("filename") or "image.jpg",
                        file_bytes=img.get("bytes"),
                        media_refs=media_refs,
                    )
                    if val:
                        image_args.append(val)
                if image_args:
                    args["images"] = image_args
            else:
                vid_val = self._build_media_arg_and_ref(
                    asset_id=snap.get("video_asset_id"),
                    storage_mode=snap.get("video_storage_mode"),
                    local_path=snap.get("video_local_path"),
                    sha256=snap.get("video_hash"),
                    filename=snap.get("video_filename") or "video.mp4",
                    file_bytes=snap.get("video_bytes"),
                    media_refs=media_refs,
                )
                if vid_val:
                    args["videoPath"] = vid_val
                if acc.platform in ("Douyin", "Channels") and snap.get("cover2_asset_id"):
                    c2_val = self._build_media_arg_and_ref(
                        asset_id=snap.get("cover2_asset_id"),
                        storage_mode=snap.get("cover2_storage_mode"),
                        local_path=snap.get("cover2_local_path"),
                        sha256=snap.get("cover2_hash"),
                        filename=snap.get("cover2_filename") or "cover2.png",
                        file_bytes=snap.get("cover2_bytes"),
                        media_refs=media_refs,
                    )
                    if c2_val:
                        args["cover2"] = c2_val

            if snap.get("cover_asset_id"):
                cov_val = self._build_media_arg_and_ref(
                    asset_id=snap.get("cover_asset_id"),
                    storage_mode=snap.get("cover_storage_mode"),
                    local_path=snap.get("cover_local_path"),
                    sha256=snap.get("cover_hash"),
                    filename=snap.get("cover_filename") or "cover.png",
                    file_bytes=snap.get("cover_bytes"),
                    media_refs=media_refs,
                )
                if cov_val:
                    args["cover"] = cov_val

            if snap.get("tags"):
                args["tags"] = list(snap["tags"])[:10]
            if snap.get("comment"):
                args["comment"] = snap["comment"]
            if snap.get("platform_options"):
                args["platformOptions"] = snap["platform_options"]
            if not is_draft_call and target.schedule_owner == "platform":
                args["scheduleType"] = "timing"
                args["scheduleTime"] = _to_shanghai_schedule(target.planned_at_utc)
            else:
                args["scheduleType"] = "now"

            lease_sec = compute_media_lease_seconds(media_refs)
            att.state = "SUBMITTING"
            att.submit_started_at = current_utc
            att.last_progress_at = current_utc
            att.lease_until = (current_dt + timedelta(seconds=lease_sec)).isoformat()
            att.updated_at = current_utc

            tool_name = "vcat_create_draft" if is_draft_call else "vcat_create_publish_task"
            if tool_name == "vcat_create_draft":
                args["draftTitle"] = f"{snap.get('title', '草稿')[:30]}-{target.id[:6]}"
                _record_publish_event(
                    db,
                    target=target,
                    attempt_id=att.id,
                    event_type="DRAFT_STARTED",
                    status_after="pending",
                    actor=actor_label,
                    created_at=current_utc,
                    detail={"schedule_mode": target.schedule_mode or "auto_publish", "content_type": content_type},
                )
            else:
                batch_name = f"acq-{att.id[:8]}-{att.attempt_no}"
                att.vendor_batch_name = batch_name
                args["batchName"] = batch_name
                args["start"] = True
                _record_publish_event(
                    db,
                    target=target,
                    attempt_id=att.id,
                    event_type="PUBLISH_STARTED",
                    status_after="pending",
                    actor=actor_label,
                    created_at=current_utc,
                    detail={"mode": target.execution_mode, "content_type": content_type},
                )
            attempt_no = att.attempt_no
            db.commit()
            return {
                "kind": "mcp",
                "exec_node_id": exec_node_id,
                "account_id": account_id,
                "tool_name": tool_name,
                "args": args,
                "media_refs": media_refs,
                "attempt_no": attempt_no,
            }

    def _execute_draft_or_publish_attempt(
        self,
        attempt_id: str,
        *,
        actor: User | None = None,
        force_prepublish_draft: bool = False,
        now_dt: datetime | None = None,
    ) -> dict[str, Any]:
        actor_label = (actor.username or actor.id) if actor else "system:publish-service"
        current_dt = now_dt or datetime.now(timezone.utc)
        current_utc = current_dt.isoformat()
        plan = self._prepare_publish_attempt(
            attempt_id,
            actor=actor,
            actor_label=actor_label,
            force_prepublish_draft=force_prepublish_draft,
            current_dt=current_dt,
            current_utc=current_utc,
        )
        if plan["kind"] == "done":
            return plan["attempt"]
        if plan["kind"] == "wechat":
            return self._dispatch_wechat_attempt(
                attempt_id,
                actor_label=actor_label,
                wx_call=plan["wx_call"],
            )

        _, res = self._execute_mcp(
            actor=actor,
            node_id=plan["exec_node_id"],
            account_id=plan["account_id"],
            action_type="execute_publish",
            tool_name=plan["tool_name"],
            arguments=plan["args"],
            media_refs=plan["media_refs"],
            requires_rate_limit=True,
            sync_wait_sec=45.0,
            timeout_sec=300,
            action_id=f"attempt-{attempt_id}-{plan['attempt_no']}",
        )

        return self._finalize_attempt_from_result(
            attempt_id,
            tool_name=plan["tool_name"],
            res=res,
            actor=actor,
            force_prepublish_draft=force_prepublish_draft,
            now_dt=current_dt,
        )

    def list_attempts(self, actor: User, ip_id: str = "") -> list[dict[str, Any]]:
        with self.Session() as db:
            if ip_id:
                require_ip(db, actor, ip_id)
            targets = {t.id: t for t in db.scalars(select(PublishTarget))}
            accounts = {a.id: a for a in db.scalars(select(PlatformAccount))}
            nodes = {n.id: n for n in db.scalars(select(ExecutorNode))}
            attempts = list(db.scalars(select(PublishAttempt).order_by(PublishAttempt.updated_at.desc())))
            out = []
            for att in attempts:
                t = targets.get(att.target_id)
                acc = accounts.get(t.account_id) if t else None
                node = self._resolve_display_node(acc, nodes, actor=actor) if acc else None
                if ip_id and (not t or t.ip_id != ip_id):
                    continue
                if self._can_access_target(db, actor, t):
                    reason = self._publish_removal_reason(db, t) if t else None
                    acc_owner = (acc.owner_user_id or acc.bound_by) if acc else None
                    wx_extra: dict[str, Any] = {}
                    if t and t.platform == "GongZhongHao" and acc:
                        wx_creds = self._wechat_creds_for_account(db, acc)
                        wx_extra = {
                            "wechat_configured": wx_creds["configured"],
                            "wechat_certified": wx_creds["certified"],
                        }
                    out.append({
                        **_attempt_dict(att, t, acc),
                        **wx_extra,
                        "removal_reason": reason,
                        "read_only": not self._can_access_target(db, actor, t, write=True),
                        "can_operate_node": bool(
                            actor.role == "admin"
                            or (acc_owner and acc_owner == actor.id)
                            or (node and node.owner_user_id == actor.id)
                        ),
                    })
            return out

    def get_attempt(self, actor: User, attempt_id: str) -> dict[str, Any]:
        with self.Session() as db:
            att = db.get(PublishAttempt, attempt_id)
            if not att:
                raise HTTPException(404, "任务不存在")
            t = db.get(PublishTarget, att.target_id)
            acc = db.get(PlatformAccount, t.account_id) if t else None
            if not self._can_access_target(db, actor, t):
                raise HTTPException(403, "无权查看该发布任务")
            return _attempt_dict(att, t, acc)

    def _verify_draft_attempt(
        self,
        attempt_id: str,
        *,
        actor: User | None = None,
        raise_on_error: bool = False,
        now_dt: datetime | None = None,
    ) -> dict[str, Any]:
        with self.Session() as db:
            att = db.get(PublishAttempt, attempt_id)
            if not att:
                raise HTTPException(404, "草稿任务不存在")
            target = db.get(PublishTarget, att.target_id)
            if actor is not None and not self._can_access_target(db, actor, target, write=True):
                raise HTTPException(403, "没有此发布任务的操作权限")
            acc = db.get(PlatformAccount, target.account_id)
            nodes = {n.id: n for n in db.scalars(select(ExecutorNode))}
            node = self._resolve_display_node(acc, nodes, actor=actor)
            if actor is not None and not self._can_access_account(db, actor, acc, node):
                raise HTTPException(403, "没有此账号的操作权限")
            if target.platform == "GongZhongHao":
                return _attempt_dict(att, target, acc)
            draft_id_str = str(att.vendor_draft_id or "").strip()
            account_id = acc.id

        args: dict[str, Any] = {"draftId": int(draft_id_str)} if draft_id_str.isdigit() else {"page": 1, "pageSize": 50}
        _, res = self._execute_mcp(
            actor=actor,
            node_id=None,
            account_id=account_id,
            action_type="verify_draft",
            tool_name="vcat_list_drafts",
            arguments=args,
            requires_rate_limit=False,
        )
        if not res.ok:
            if raise_on_error:
                raise HTTPException(502, res.error_message or "回读渠道推广器草稿箱失败")
            with self.Session() as db:
                db.connection().exec_driver_sql("BEGIN IMMEDIATE")
                att = db.get(PublishAttempt, attempt_id)
                target = db.get(PublishTarget, att.target_id)
                acc = db.get(PlatformAccount, target.account_id)
                att.verification_status = "unverified"
                att.last_verified_at = now()
                att.verify_attempts = (att.verify_attempts or 0) + 1
                att.verification_detail = f"草稿 #{draft_id_str or '-'} 已提交，但回读确认暂不可用（可点击核对状态重试）"
                att.updated_at = now()
                db.commit()
                return _attempt_dict(att, target, acc)

        matched: dict[str, Any] | None = None
        payload = res.payload
        if isinstance(payload, dict):
            direct_id = payload.get("draftId") or payload.get("id")
            if direct_id is not None and str(direct_id) == draft_id_str:
                matched = payload
            elif isinstance(payload.get("draft"), dict):
                cand = payload["draft"]
                cid = cand.get("draftId") or cand.get("id")
                if cid is not None and str(cid) == draft_id_str:
                    matched = cand
            if matched is None:
                items = payload.get("list") or payload.get("drafts") or []
                if isinstance(items, list):
                    for item in items:
                        if not isinstance(item, dict):
                            continue
                        cid = item.get("draftId") or item.get("id")
                        if draft_id_str and cid is not None and str(cid) == draft_id_str:
                            matched = item
                            break
        elif isinstance(payload, list):
            for item in payload:
                if not isinstance(item, dict):
                    continue
                cid = item.get("draftId") or item.get("id")
                if draft_id_str and cid is not None and str(cid) == draft_id_str:
                    matched = item
                    break

        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            att = db.get(PublishAttempt, attempt_id)
            target = db.get(PublishTarget, att.target_id)
            acc = db.get(PlatformAccount, target.account_id)
            actor_label = (actor.username or actor.id) if actor else "system:publish-service"
            verify_now = (now_dt or datetime.now(timezone.utc)).isoformat()
            att.last_verified_at = verify_now
            att.verify_attempts = (att.verify_attempts or 0) + 1
            if matched:
                err_text = _extract_remote_error(matched)
                if err_text:
                    if (target.schedule_mode or "auto_publish") == "auto_publish" and target.execution_mode == "publish":
                        self._apply_draft_retry_or_fail(
                            db,
                            att,
                            target,
                            error_class="DRAFT_REJECTED",
                            error_message=err_text,
                            actor_label=actor_label,
                            now_dt=now_dt,
                        )
                    else:
                        att.state = "REJECTED"
                        target.status = "REJECTED"
                        target.last_error_stage = "draft"
                        att.error_class = "DRAFT_REJECTED"
                        att.error_message = err_text
                        att.verification_status = "confirmed_failed"
                        att.verification_detail = f"草稿校验失败：{err_text}"
                        _record_publish_event(
                            db,
                            target=target,
                            attempt_id=att.id,
                            event_type="DRAFT_FAILED",
                            status_after="failed",
                            actor=actor_label,
                            created_at=verify_now,
                            detail={"error_class": "DRAFT_REJECTED", "error_message": err_text},
                        )
                    att.remote_status = "draft_rejected"
                else:
                    att.state = "DRAFT_PUSHED"
                    target.status = "DRAFT_PUSHED"
                    target.vcat_draft_id = draft_id_str or target.vcat_draft_id or att.vendor_draft_id
                    target.draft_pushed_at_utc = target.draft_pushed_at_utc or verify_now
                    target.draft_retry_count = 0
                    target.next_draft_retry_at_utc = None
                    target.last_error_stage = None
                    att.remote_status = "draft_verified"
                    att.verification_status = "confirmed_success"
                    att.error_class = None
                    att.error_message = None
                    att.verification_detail = f"已回读确认草稿 #{draft_id_str} 已保存在渠道推广器草稿箱"
                    already_logged = db.scalar(
                        select(PublishEvent).where(
                            PublishEvent.target_id == target.id,
                            PublishEvent.attempt_id == att.id,
                            PublishEvent.event_type == "DRAFT_SUCCEEDED",
                        )
                    )
                    if not already_logged:
                        _record_publish_event(
                            db,
                            target=target,
                            attempt_id=att.id,
                            event_type="DRAFT_SUCCEEDED",
                            status_after="draft_ready",
                            actor=actor_label,
                            created_at=verify_now,
                            detail={"vcat_draft_id": target.vcat_draft_id, "schedule_mode": target.schedule_mode},
                        )
            else:
                missing_msg = f"草稿 #{draft_id_str or '-'} 未在渠道推广器草稿箱中查到，可能推送失败，请检查内容或重试"
                if (target.schedule_mode or "auto_publish") == "auto_publish" and target.execution_mode == "publish":
                    self._apply_draft_retry_or_fail(
                        db,
                        att,
                        target,
                        error_class="DRAFT_VERIFY_FAILED",
                        error_message=missing_msg,
                        actor_label=actor_label,
                        now_dt=now_dt,
                    )
                else:
                    att.state = "REJECTED"
                    target.status = "REJECTED"
                    target.last_error_stage = "draft"
                    att.error_class = "DRAFT_VERIFY_FAILED"
                    att.error_message = missing_msg
                    att.verification_status = "confirmed_failed"
                    att.verification_detail = missing_msg
                    _record_publish_event(
                        db,
                        target=target,
                        attempt_id=att.id,
                        event_type="DRAFT_FAILED",
                        status_after="failed",
                        actor=actor_label,
                        created_at=verify_now,
                        detail={"error_class": "DRAFT_VERIFY_FAILED", "error_message": missing_msg},
                    )
                att.remote_status = "draft_missing"
            att.updated_at = verify_now
            db.commit()
            return _attempt_dict(att, target, acc)

    @staticmethod
    def _is_remote_task_not_found_error(error_message: str | None) -> bool:
        msg = (error_message or "").strip().lower()
        if not msg:
            return False
        return any(
            token in msg
            for token in (
                "发布任务不存在",
                "任务不存在",
                "not found",
                "does not exist",
                "no such task",
            )
        )

    @staticmethod
    def _timeout_anchor_dt(att: PublishAttempt, target: PublishTarget | None) -> datetime | None:
        anchor_dt = _parse_iso(att.submit_started_at) or _parse_iso(att.created_at)
        if att.state == "PLATFORM_SCHEDULED" and target is not None:
            planned_dt = _parse_iso(target.planned_at_utc)
            if planned_dt is not None and (anchor_dt is None or planned_dt > anchor_dt):
                return planned_dt
        return anchor_dt

    @staticmethod
    def _find_published_sibling(db, target_id: str, exclude_attempt_id: str) -> PublishAttempt | None:
        return db.scalar(
            select(PublishAttempt)
            .where(
                PublishAttempt.target_id == target_id,
                PublishAttempt.id != exclude_attempt_id,
                PublishAttempt.state == "PUBLISHED",
            )
            .order_by(PublishAttempt.attempt_no.desc())
        )

    @staticmethod
    def _has_newer_live_attempt(db, target_id: str, att: PublishAttempt) -> bool:
        siblings = list(
            db.scalars(
                select(PublishAttempt).where(
                    PublishAttempt.target_id == target_id,
                    PublishAttempt.id != att.id,
                )
            )
        )
        for sib in siblings:
            if sib.state == "PUBLISHED":
                return True
            if sib.attempt_no > att.attempt_no and sib.state in IN_FLIGHT_PUBLISH_STATES:
                return True
        return False

    @staticmethod
    def _settle_superseded_attempts(
        db,
        target: PublishTarget,
        winning_attempt: PublishAttempt,
        *,
        now_iso: str,
    ) -> int:
        siblings = list(
            db.scalars(
                select(PublishAttempt).where(
                    PublishAttempt.target_id == target.id,
                    PublishAttempt.id != winning_attempt.id,
                    PublishAttempt.state.in_(IN_FLIGHT_PUBLISH_STATES),
                )
            )
        )
        settled = 0
        for other in siblings:
            other.state = "CANCELLED"
            other.remote_status = other.remote_status or "superseded"
            other.verification_status = "cancelled"
            other.verification_detail = (
                f"同排期第 {winning_attempt.attempt_no} 次执行已确认发布成功，本次记录已自动收口"
            )
            other.last_verified_at = now_iso
            other.updated_at = now_iso
            settled += 1
        return settled

    def _reconcile_publish_attempt_internal(
        self,
        attempt_id: str,
        *,
        actor: User | None = None,
        raise_on_error: bool = True,
        deep: bool = False,
    ) -> dict[str, Any]:
        superseded_by_no: int | None = None
        with self.Session() as db:
            att = db.get(PublishAttempt, attempt_id)
            if not att:
                raise HTTPException(404, "发布任务不存在")
            target = db.get(PublishTarget, att.target_id)
            if actor is not None and not self._can_access_target(db, actor, target, write=True):
                raise HTTPException(403, "没有此发布任务的操作权限")
            acc = db.get(PlatformAccount, target.account_id)
            nodes = {n.id: n for n in db.scalars(select(ExecutorNode))}
            node = self._resolve_display_node(acc, nodes, actor=actor)
            if actor is not None and not self._can_access_account(db, actor, acc, node):
                raise HTTPException(403, "没有此账号的操作权限")
            if att.state in IN_FLIGHT_PUBLISH_STATES:
                pub_sib = self._find_published_sibling(db, target.id, att.id)
                if pub_sib is not None:
                    superseded_by_no = pub_sib.attempt_no
            if (att.state == "DRAFT_PUSHED" or target.execution_mode == "draft") and att.vendor_draft_id and not att.vendor_local_id:
                is_draft_only = True
            else:
                is_draft_only = False
            vendor_uid = acc.vendor_uid
            node_id = None
            account_id = acc.id
            batch_name = (att.vendor_batch_name or "").strip()
            snap = target.approved_snapshot_json or {}
            snap_title = str(snap.get("title") or "").strip()
            snap_desc = str(snap.get("desc") or "").strip()
            anchor_iso = att.submit_started_at or att.created_at
            timeout_anchor_dt = self._timeout_anchor_dt(att, target)

            if target.platform == "GongZhongHao":
                wx_creds = self._wechat_creds_for_account(db, acc)
                wx_publish_id = (att.platform_post_id or "").strip()
                wx_state = att.state
            else:
                wx_creds = None
                wx_publish_id = ""
                wx_state = ""

        if superseded_by_no is not None:
            with self.Session() as db:
                db.connection().exec_driver_sql("BEGIN IMMEDIATE")
                att = db.get(PublishAttempt, attempt_id)
                target = db.get(PublishTarget, att.target_id)
                acc = db.get(PlatformAccount, target.account_id)
                if att.state in IN_FLIGHT_PUBLISH_STATES:
                    now_iso = now()
                    att.state = "CANCELLED"
                    att.remote_status = att.remote_status or "superseded"
                    att.verification_status = "cancelled"
                    att.verification_detail = (
                        f"同排期第 {superseded_by_no} 次执行已确认发布成功，本次记录已自动收口"
                    )
                    att.last_verified_at = now_iso
                    att.updated_at = now_iso
                db.commit()
                return _attempt_dict(att, target, acc)

        if wx_creds is not None:
            return self._reconcile_wechat_publish_attempt(
                attempt_id,
                creds=wx_creds,
                publish_id=wx_publish_id,
                current_state=wx_state,
                actor=actor,
                raise_on_error=raise_on_error,
            )

        if is_draft_only:
            return self._verify_draft_attempt(attempt_id, actor=actor, raise_on_error=raise_on_error)

        # Primary lookup: narrow by batchSource when available so large queues never push our task off page 1
        tasks: list[dict[str, Any]] = []
        last_res: VcatActionResult | None = None
        queried_ok = False
        remote_list_complete = False
        if batch_name:
            _, res_batch = self._execute_mcp(
                actor=actor,
                node_id=node_id,
                account_id=account_id,
                action_type="reconcile_publish",
                tool_name="vcat_list_publish_tasks",
                arguments={"uid": vendor_uid, "batchSource": batch_name, "page": 1, "pageSize": 20},
                requires_rate_limit=False,
            )
            last_res = res_batch
            if res_batch.ok and isinstance(res_batch.payload, dict):
                queried_ok = True
                raw = res_batch.payload.get("list") or res_batch.payload.get("tasks") or res_batch.payload.get("items") or []
                if isinstance(raw, list):
                    tasks = raw
                    if tasks:
                        remote_total = int(res_batch.payload.get("total") or len(tasks))
                        remote_list_complete = len(tasks) >= remote_total

        # Fallback: full uid task list if batchSource returned empty (some vcat versions filter differently)
        if not tasks:
            _, res = self._execute_mcp(
                actor=actor,
                node_id=node_id,
                account_id=account_id,
                action_type="reconcile_publish",
                tool_name="vcat_list_publish_tasks",
                arguments={"uid": vendor_uid, "page": 1, "pageSize": 50},
                requires_rate_limit=False,
            )
            last_res = res
            if res.ok and isinstance(res.payload, dict):
                queried_ok = True
                raw = res.payload.get("list") or res.payload.get("tasks") or res.payload.get("items") or []
                if isinstance(raw, list):
                    tasks = raw
                    remote_total = int(res.payload.get("total") or len(tasks))
                    remote_list_complete = len(tasks) >= remote_total

        if not queried_ok:
            err_msg = (last_res.error_message if last_res else None) or "查询本机发布端发布任务列表失败"
            if raise_on_error:
                raise HTTPException(502, err_msg)
            with self.Session() as db:
                db.connection().exec_driver_sql("BEGIN IMMEDIATE")
                att = db.get(PublishAttempt, attempt_id)
                target = db.get(PublishTarget, att.target_id)
                acc = db.get(PlatformAccount, target.account_id)
                att.verification_status = "unverified"
                att.last_verified_at = now()
                att.verify_attempts = (att.verify_attempts or 0) + 1
                att.verification_detail = f"暂无法连接本机执行端核对状态：{err_msg}"
                att.updated_at = now()
                db.commit()
                return _attempt_dict(att, target, acc)

        matched_post_fallback: dict[str, Any] | None = None
        posts_checked_ok = False
        with self.Session() as db:
            att_ro = db.get(PublishAttempt, attempt_id)
            target_ro = db.get(PublishTarget, att_ro.target_id) if att_ro else None
            pre_matched = _match_remote_publish_task(tasks, att_ro, target_ro) if (att_ro and target_ro) else None

        now_probe_dt = datetime.now(timezone.utc)
        pre_timeout_elapsed = (
            max(0.0, (now_probe_dt - timeout_anchor_dt).total_seconds())
            if timeout_anchor_dt
            else 0.0
        )
        should_deep_check = bool(
            not pre_matched
            and (deep or pre_timeout_elapsed > MISSING_REMOTE_TASK_TIMEOUT_SEC)
        )

        # Deep reconciliation: cross-check vcat_list_posts when task fell out of active task queue
        if should_deep_check and (snap_title or snap_desc):
            _, posts_res = self._execute_mcp(
                actor=actor,
                node_id=node_id,
                account_id=account_id,
                action_type="reconcile_publish_deep",
                tool_name="vcat_list_posts",
                arguments={"uids": [vendor_uid], "page": 1, "pageSize": 20},
                requires_rate_limit=False,
            )
            if posts_res.ok and isinstance(posts_res.payload, dict):
                posts_checked_ok = True
                posts_list = posts_res.payload.get("list") or []
                anchor_dt = _parse_iso(anchor_iso)
                now_utc_dt = datetime.now(timezone.utc)
                match_needle = snap_title or snap_desc
                needle_prefix = match_needle[:16]
                for p in posts_list:
                    if not isinstance(p, dict):
                        continue
                    ptitle = str(p.get("title") or p.get("desc") or "").strip()
                    if not ptitle:
                        continue
                    if not (
                        ptitle == match_needle
                        or (needle_prefix and needle_prefix in ptitle)
                        or (len(ptitle) >= 8 and ptitle[:16] in match_needle)
                    ):
                        continue
                    pdt = _parse_post_time_utc(p.get("postTime"), None)
                    if anchor_dt and pdt:
                        if pdt < anchor_dt - timedelta(minutes=5) or pdt > now_utc_dt + timedelta(minutes=15):
                            continue
                    matched_post_fallback = p
                    break

        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            att = db.get(PublishAttempt, attempt_id)
            target = db.get(PublishTarget, att.target_id)
            acc = db.get(PlatformAccount, target.account_id)
            prev_state = att.state
            prev_target_status = target.status
            now_dt = datetime.now(timezone.utc)
            now_iso = now_dt.isoformat()
            anchor_dt = _parse_iso(att.submit_started_at) or _parse_iso(att.created_at)
            elapsed_sec = max(0.0, (now_dt - anchor_dt).total_seconds()) if anchor_dt else 0.0
            eff_anchor_dt = self._timeout_anchor_dt(att, target)
            timeout_elapsed_sec = max(0.0, (now_dt - eff_anchor_dt).total_seconds()) if eff_anchor_dt else 0.0
            actor_label = (actor.username or actor.id) if actor else "system:publish-service"

            if att.state in IN_FLIGHT_PUBLISH_STATES:
                pub_sib = self._find_published_sibling(db, target.id, att.id)
                if pub_sib is not None:
                    att.state = "CANCELLED"
                    att.remote_status = att.remote_status or "superseded"
                    att.verification_status = "cancelled"
                    att.verification_detail = (
                        f"同排期第 {pub_sib.attempt_no} 次执行已确认发布成功，本次记录已自动收口"
                    )
                    att.last_verified_at = now_iso
                    att.updated_at = now_iso
                    db.commit()
                    return _attempt_dict(att, target, acc)

            matched = _match_remote_publish_task(tasks, att, target)
            if matched:
                _apply_remote_publish_task(att, target, matched)
                att.last_progress_at = now_iso
                if att.state != "PUBLISHED" and self._has_newer_live_attempt(db, target.id, att):
                    target.status = prev_target_status
                if att.state in ("ACCEPTED", "PUBLISHING", "REVIEWING") and elapsed_sec >= 10:
                    elapsed_hint = f"（已持续 {_format_elapsed(elapsed_sec)}）"
                    if elapsed_hint not in (att.verification_detail or ""):
                        att.verification_detail = f"{att.verification_detail or '发布端处理中'}{elapsed_hint}"
                if prev_state != "PUBLISHED" and att.state == "PUBLISHED":
                    target.published_at_utc = target.published_at_utc or now_iso
                    target.last_error_stage = None
                    self._settle_superseded_attempts(db, target, att, now_iso=now_iso)
                    _record_publish_event(
                        db,
                        target=target,
                        attempt_id=att.id,
                        event_type="PUBLISH_SUCCEEDED",
                        status_after="published",
                        actor=actor_label,
                        detail={
                            "platform_post_id": att.platform_post_id,
                            "evidence_url": att.evidence_url,
                            "remote_status": att.remote_status,
                        },
                    )
                elif prev_state != "REJECTED" and att.state == "REJECTED":
                    if not self._has_newer_live_attempt(db, target.id, att):
                        target.last_error_stage = "publish"
                    _record_publish_event(
                        db,
                        target=target,
                        attempt_id=att.id,
                        event_type="PUBLISH_FAILED",
                        status_after="failed",
                        actor=actor_label,
                        detail={
                            "error_class": att.error_class,
                            "error_message": att.error_message,
                            "remote_status": att.remote_status,
                        },
                    )
            elif matched_post_fallback:
                att.state = "PUBLISHED"
                target.status = "PUBLISHED"
                target.published_at_utc = target.published_at_utc or now_iso
                target.last_error_stage = None
                if matched_post_fallback.get("postId"):
                    att.platform_post_id = str(matched_post_fallback["postId"])
                if matched_post_fallback.get("url"):
                    att.evidence_url = str(matched_post_fallback["url"])
                att.remote_status = str(matched_post_fallback.get("publishStatus") or "published")
                att.verification_status = "confirmed_success"
                att.verification_detail = "已通过已发布作品列表深度核对确认发表成功"
                att.last_verified_at = now_iso
                att.last_progress_at = now_iso
                att.verify_attempts = (att.verify_attempts or 0) + 1
                att.error_class = None
                att.error_message = None
                if prev_state != "PUBLISHED":
                    self._settle_superseded_attempts(db, target, att, now_iso=now_iso)
                    _record_publish_event(
                        db,
                        target=target,
                        attempt_id=att.id,
                        event_type="PUBLISH_SUCCEEDED",
                        status_after="published",
                        actor=actor_label,
                        detail={
                            "platform_post_id": att.platform_post_id,
                            "evidence_url": att.evidence_url,
                            "deep_reconcile": True,
                        },
                    )
            else:
                att.last_verified_at = now_iso
                att.verify_attempts = (att.verify_attempts or 0) + 1
                if timeout_elapsed_sec <= 600:
                    att.verification_status = "verifying"
                    att.verification_detail = f"发布端正在处理或排队中（已持续 {_format_elapsed(elapsed_sec)}），系统将持续自动核对"
                elif timeout_elapsed_sec <= MISSING_REMOTE_TASK_TIMEOUT_SEC:
                    att.verification_status = "verifying"
                    att.verification_detail = f"大视频上传或平台转码耗时较长（已持续 {_format_elapsed(elapsed_sec)}），系统继续自动核对中"
                elif remote_list_complete and (
                    posts_checked_ok
                    or not (snap_title or snap_desc)
                    or timeout_elapsed_sec > 3600
                ):
                    reason = (
                        f"超过 30 分钟仍未在本机发布端队列和已发布作品列表中查到该任务"
                        f"（已持续 {_format_elapsed(elapsed_sec)}），已自动判定发布失败，请核对平台后台后按需重新发布"
                    )
                    att.state = "REJECTED"
                    att.remote_status = "task_missing"
                    att.error_class = "REMOTE_TASK_MISSING"
                    att.error_message = reason
                    att.verification_status = "confirmed_failed"
                    att.verification_detail = reason
                    if not self._has_newer_live_attempt(db, target.id, att):
                        target.status = "REJECTED"
                        target.last_error_stage = "publish"
                    if prev_state != "REJECTED":
                        _record_publish_event(
                            db,
                            target=target,
                            attempt_id=att.id,
                            event_type="PUBLISH_FAILED",
                            status_after="failed",
                            actor=actor_label,
                            detail={
                                "error_class": att.error_class,
                                "error_message": att.error_message,
                                "remote_status": att.remote_status,
                                "auto_settled": True,
                            },
                        )
                else:
                    att.verification_status = "unverified"
                    att.verification_detail = f"超过 30 分钟仍未在发布任务列表中查到该任务（已持续 {_format_elapsed(elapsed_sec)}），可点击「深度核对」检查已发布作品列表"
            att.updated_at = now_iso
            db.commit()
            return _attempt_dict(att, target, acc)

    def _reconcile_wechat_publish_attempt(
        self,
        attempt_id: str,
        *,
        creds: dict[str, Any],
        publish_id: str,
        current_state: str,
        actor: User | None = None,
        raise_on_error: bool = True,
    ) -> dict[str, Any]:
        if current_state == "DRAFT_PUSHED" or not publish_id or not creds.get("configured"):
            with self.Session() as db:
                att = db.get(PublishAttempt, attempt_id)
                t = db.get(PublishTarget, att.target_id)
                acc = db.get(PlatformAccount, t.account_id)
                return _attempt_dict(att, t, acc)

        res = get_official_account_publish_status(
            app_id=creds["app_id"],
            app_secret=creds["app_secret"],
            publish_id=publish_id,
        )
        actor_label = (actor.username or actor.id) if actor else "scheduler"
        now_iso = now()
        if not res.ok:
            if raise_on_error:
                raise HTTPException(502, res.error_message or "查询公众号发表状态失败")
            with self.Session() as db:
                att = db.get(PublishAttempt, attempt_id)
                t = db.get(PublishTarget, att.target_id)
                acc = db.get(PlatformAccount, t.account_id)
                att.last_verified_at = now_iso
                att.verify_attempts = (att.verify_attempts or 0) + 1
                att.verification_detail = res.error_message or "暂无法查询公众号发表状态，稍后自动重试"
                att.updated_at = now_iso
                db.commit()
                return _attempt_dict(att, t, acc)

        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            att = db.get(PublishAttempt, attempt_id)
            target = db.get(PublishTarget, att.target_id)
            acc = db.get(PlatformAccount, target.account_id)
            prev_state = att.state
            att.last_verified_at = now_iso
            att.verify_attempts = (att.verify_attempts or 0) + 1
            if res.status == "published":
                att.state = "PUBLISHED"
                target.status = "PUBLISHED"
                target.published_at_utc = target.published_at_utc or now_iso
                target.last_error_stage = None
                if res.article_id:
                    att.platform_post_id = res.article_id
                if res.article_url:
                    att.evidence_url = res.article_url
                att.remote_status = "published"
                att.verification_status = "confirmed_success"
                att.verification_detail = "微信公众号已正式发表并回填公开文章链接" if res.article_url else "微信公众号已正式发表"
                att.error_class = None
                att.error_message = None
                if prev_state != "PUBLISHED":
                    self._settle_superseded_attempts(db, target, att, now_iso=now_iso)
                    _record_publish_event(
                        db,
                        target=target,
                        attempt_id=att.id,
                        event_type="PUBLISH_SUCCEEDED",
                        status_after="published",
                        actor=actor_label,
                        detail={"article_id": res.article_id, "evidence_url": res.article_url, "publish_id": publish_id},
                    )
                # Persist PublishedPost & mark linked schedule published
                vpid = res.article_id or publish_id
                existing_post = db.scalar(
                    select(PublishedPost).where(
                        PublishedPost.platform == "GongZhongHao",
                        PublishedPost.vendor_uid == acc.vendor_uid,
                        PublishedPost.vendor_post_id == vpid,
                    )
                )
                snap = target.approved_snapshot_json or {}
                if not existing_post:
                    db.add(PublishedPost(
                        id=uid(),
                        platform="GongZhongHao",
                        account_id=acc.id,
                        ip_id=target.ip_id,
                        draft_id=target.draft_id,
                        target_id=target.id,
                        vendor_uid=acc.vendor_uid,
                        vendor_post_id=vpid,
                        title=str(snap.get("title") or ""),
                        desc=str(snap.get("desc") or "")[:300],
                        url=res.article_url,
                        publish_status="published",
                        post_time_utc=now_iso,
                        last_synced_at=now_iso,
                    ))
                sched = db.get(Record, target.schedule_id)
                if live_record(sched, "schedules"):
                    sched.payload = {**sched.payload, "status": "published"}
                    sched.updated_at = now_iso
            elif res.status == "publishing":
                att.state = "PUBLISHING"
                target.status = "PUBLISHING"
                att.remote_status = "publishing"
                att.verification_status = "verifying"
                att.verification_detail = "微信公众号正在审核发表中，系统将继续自动核对"
            else:
                att.state = "REJECTED"
                target.status = "REJECTED"
                target.last_error_stage = "publish"
                att.remote_status = "failed"
                att.error_class = "WECHAT_PUBLISH_REJECTED"
                att.error_message = res.error_message or "微信公众号发表未通过"
                att.verification_status = "confirmed_failed"
                att.verification_detail = att.error_message
                _record_publish_event(
                    db,
                    target=target,
                    attempt_id=att.id,
                    event_type="PUBLISH_FAILED",
                    status_after="failed",
                    actor=actor_label,
                    detail={"error_message": att.error_message, "publish_id": publish_id},
                )
            att.updated_at = now_iso
            db.commit()
            return _attempt_dict(att, target, acc)

    def reconcile_attempt(self, actor: User, attempt_id: str, *, deep: bool = False) -> dict[str, Any]:
        return self._reconcile_publish_attempt_internal(attempt_id, actor=actor, raise_on_error=True, deep=deep)

    def reconcile_active_attempts(
        self,
        actor: User | None = None,
        *,
        ip_id: str = "",
        min_interval_sec: float = 2.0,
        limit: int = 15,
    ) -> dict[str, Any]:
        picked_ids: list[str] = []
        now_dt = datetime.now(timezone.utc)
        now_iso = now_dt.isoformat()
        with self.Session() as db:
            if actor is not None and ip_id:
                require_ip(db, actor, ip_id)
            targets = {t.id: t for t in db.scalars(select(PublishTarget))}
            candidates = list(
                db.scalars(
                    select(PublishAttempt).where(
                        PublishAttempt.state.in_(
                            ("ACCEPTED", "PUBLISHING", "REVIEWING", "UNKNOWN", "PLATFORM_SCHEDULED", "DRAFT_PUSHED")
                        )
                    )
                )
            )
            # Prioritize never-verified and oldest-verified tasks so every active task gets fair turns
            candidates.sort(key=lambda a: (a.last_verified_at is not None, a.last_verified_at or "", a.updated_at or ""))
            expired_dirty = False
            settled_inline = 0
            for att in candidates:
                t = targets.get(att.target_id)
                if not t:
                    continue
                if t.platform == "GongZhongHao":
                    if att.state not in ("PUBLISHING", "ACCEPTED", "REVIEWING", "UNKNOWN") or not att.platform_post_id:
                        continue
                if actor is not None and ip_id and t.ip_id != ip_id:
                    continue
                if actor is not None and not self._can_access_target(db, actor, t, write=True):
                    continue

                anchor_dt = _parse_iso(att.submit_started_at) or _parse_iso(att.created_at)
                age_sec = max(0.0, (now_dt - anchor_dt).total_seconds()) if anchor_dt else 0.0
                timeout_anchor_dt = self._timeout_anchor_dt(att, t)
                timeout_age_sec = max(0.0, (now_dt - timeout_anchor_dt).total_seconds()) if timeout_anchor_dt else 0.0
                last_dt = _parse_iso(att.last_verified_at)

                if att.state in IN_FLIGHT_PUBLISH_STATES:
                    pub_sib = self._find_published_sibling(db, t.id, att.id)
                    if pub_sib is not None:
                        att.state = "CANCELLED"
                        att.remote_status = att.remote_status or "superseded"
                        att.verification_status = "cancelled"
                        att.verification_detail = (
                            f"同排期第 {pub_sib.attempt_no} 次执行已确认发布成功，本次记录已自动收口"
                        )
                        att.last_verified_at = now_iso
                        att.updated_at = now_iso
                        expired_dirty = True
                        settled_inline += 1
                        continue

                if att.state == "DRAFT_PUSHED":
                    # Only re-verify unconfirmed draft pushes within 2 hours
                    if (att.verification_status or "pending") not in ("pending", "verifying", "unverified"):
                        continue
                    if not att.vendor_draft_id or age_sec > 7200:
                        continue
                    if last_dt is not None:
                        wait_sec = max(min_interval_sec, 15.0) if actor is None else min_interval_sec
                        if (now_dt - last_dt).total_seconds() < wait_sec:
                            continue
                    picked_ids.append(att.id)
                    if len(picked_ids) >= limit:
                        break
                    continue

                if att.state == "PLATFORM_SCHEDULED":
                    planned_dt = _parse_iso(t.planned_at_utc)
                    # Once confirmed scheduled, pause polling until planned time arrives
                    if (att.verification_status or "pending") not in ("pending", "verifying") and planned_dt and planned_dt > now_dt:
                        continue

                # Settle into terminal failure after 24h window so no publish task stays stuck forever
                if timeout_age_sec > MAX_RECONCILE_WINDOW_SEC:
                    reason = "超过 24 小时仍未收到平台最终确认结果，已自动超时收口，请核对平台后台后按需重新发布"
                    att.state = "REJECTED"
                    att.remote_status = "timeout"
                    att.error_class = "PUBLISH_TIMEOUT"
                    att.error_message = reason
                    att.verification_status = "confirmed_failed"
                    att.verification_detail = reason
                    att.last_verified_at = now_iso
                    att.updated_at = now_iso
                    if not self._has_newer_live_attempt(db, t.id, att):
                        t.status = "REJECTED"
                        t.last_error_stage = "publish"
                    _record_publish_event(
                        db,
                        target=t,
                        attempt_id=att.id,
                        event_type="PUBLISH_FAILED",
                        status_after="failed",
                        actor=(actor.username or actor.id) if actor else "system:publish-service",
                        detail={
                            "error_class": "PUBLISH_TIMEOUT",
                            "error_message": reason,
                            "auto_settled": True,
                        },
                    )
                    expired_dirty = True
                    settled_inline += 1
                    continue

                if last_dt is not None:
                    if actor is None:
                        snap = t.approved_snapshot_json or {}
                        video_bytes = int(snap.get("video_bytes") or 0)
                        if age_sec <= 300:
                            tier_wait = 10.0
                        elif age_sec <= 1800:
                            tier_wait = 20.0 if video_bytes >= 100 * 1024 * 1024 else 30.0
                        elif age_sec <= 7200:
                            tier_wait = 60.0
                        else:
                            tier_wait = 300.0
                        wait_sec = max(min_interval_sec, tier_wait)
                    else:
                        wait_sec = min_interval_sec
                    if (now_dt - last_dt).total_seconds() < wait_sec:
                        continue

                picked_ids.append(att.id)
                if len(picked_ids) >= limit:
                    break
            if expired_dirty:
                db.commit()

        reconciled = 0
        for att_id in picked_ids:
            try:
                self._reconcile_publish_attempt_internal(att_id, actor=actor, raise_on_error=False)
                reconciled += 1
            except Exception:
                pass
        return {
            "reconciled": reconciled + settled_inline,
            "items": self.list_attempts(actor, ip_id=ip_id) if actor is not None else [],
        }

    def republish_attempt(
        self,
        actor: User,
        attempt_id: str,
        *,
        mode: str | None = None,
        schedule_owner: str | None = None,
        title: str | None = None,
        publish_copy: str | None = None,
        tags: list[str] | None = None,
        comment: str | None = None,
        platform_options: dict[str, Any] | None = None,
        planned_at: str | None = None,
    ) -> dict[str, Any]:
        if mode is not None and mode not in ("draft", "publish"):
            raise HTTPException(422, "执行模式仅支持 draft 或 publish")
        if schedule_owner is not None and schedule_owner not in ("server", "platform"):
            raise HTTPException(422, "定时归属仅支持 server 或 platform")

        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            src = db.get(PublishAttempt, attempt_id)
            if not src:
                raise HTTPException(404, "发布任务不存在")
            target = db.get(PublishTarget, src.target_id)
            if actor is not None and not self._can_access_target(db, actor, target, write=True):
                raise HTTPException(403, "没有此发布任务的操作权限")
            acc = db.get(PlatformAccount, target.account_id)
            nodes = {n.id: n for n in db.scalars(select(ExecutorNode))}
            node = self._resolve_display_node(acc, nodes, actor=actor)
            if not self._can_access_account(db, actor, acc, node, write=True):
                raise HTTPException(403, "没有此账号的操作权限")
            self._enforce_local_node_owner(actor, acc, node)
            self._require_live_publish_schedule(db, target)
            self._ensure_account_usable_for_publish(db, acc)
            allow_manual_wx_retry = bool(
                target.platform == "GongZhongHao"
                and src.state == "DRAFT_PUSHED"
                and (not src.vendor_draft_id or str(src.vendor_draft_id).startswith("manual-"))
            )
            if not allow_manual_wx_retry and src.state not in ("REJECTED", "RETRYABLE_FAILED", "WAITING_CLIENT_ONLINE", "MISSED", "CANCELLED"):
                raise HTTPException(409, f"当前状态 {src.state} 不允许再次发布（结果未知请先核对状态）")
            siblings = list(
                db.scalars(
                    select(PublishAttempt).where(
                        PublishAttempt.target_id == target.id,
                        PublishAttempt.id != src.id,
                    )
                )
            )
            published_sib = next((s for s in siblings if s.state == "PUBLISHED"), None)
            if published_sib is not None:
                raise HTTPException(
                    409,
                    f"该排期目标已在第 {published_sib.attempt_no} 次执行中发布成功，无需再次发布",
                )
            in_flight_sib = next((s for s in siblings if s.state in IN_FLIGHT_PUBLISH_STATES), None)
            if in_flight_sib is not None:
                raise HTTPException(
                    409,
                    f"该排期目标已有进行中的发布任务（第 {in_flight_sib.attempt_no} 次，状态 {in_flight_sib.state}），请等待完成或取消后再试",
                )

            draft = db.get(Record, target.draft_id)
            if not draft or draft.kind != "drafts":
                raise HTTPException(404, "关联稿件不存在")
            cur_ver = int(draft.payload["version"])
            err = self._validate_draft_ready(db, draft, cur_ver)
            if err:
                raise HTTPException(409, err)

            old_snap = target.approved_snapshot_json or {}
            content_type = target.content_type or old_snap.get("content_type") or ("wechat_draft" if target.platform == "GongZhongHao" else "video")
            video_asset: Record | None = None
            cover_asset: Record | None = None
            cover2_asset: Record | None = None
            image_assets: list[Record] = []

            sched_assets = self.schedule_media(db, actor, draft)
            packaged = package_for(db, draft) is not None

            def _fallback_asset(asset_id: str | None, expected_type: str) -> Record | None:
                if not asset_id or packaged:
                    return None
                cand = db.get(Record, asset_id)
                if (live_record(cand, "assets") and cand.payload.get("type") == expected_type
                        and not (manual_media(draft) and cand.payload.get("source_type") == "ai_generated")
                        and self._asset_record_available(cand)):
                    return cand
                return None

            cover_asset = sched_assets.get("cover") or _fallback_asset(
                old_snap.get("cover_asset_id"), "cover"
            )
            if target.platform == "GongZhongHao":
                if cover_asset and (cover_asset.payload.get("storage_mode") or "server") == "local_path":
                    raise HTTPException(422, "公众号封面图必须上传至服务端托管，不支持本机路径模式")
                image_assets = [
                    img for img in list(sched_assets.get("images") or [])
                    if (img.payload.get("storage_mode") or "server") != "local_path"
                ]
            elif content_type == "pics":
                image_assets = list(sched_assets.get("images") or [])
                if not image_assets and old_snap.get("images"):
                    for item in old_snap.get("images") or []:
                        if isinstance(item, dict):
                            fb = _fallback_asset(item.get("asset_id"), "image")
                            if fb:
                                image_assets.append(fb)
                if not image_assets or len(image_assets) > 35:
                    raise HTTPException(409, "未找到可用图文图片资产（需 1～35 张），请先前往「待发布任务」关联图片")
                self._validate_local_media_node(db, actor, acc, [*image_assets, *([cover_asset] if cover_asset else [])])
            else:
                video_asset = sched_assets.get("video") or _fallback_asset(
                    old_snap.get("video_asset_id"), "video"
                )
                if not video_asset:
                    raise HTTPException(409, "未找到可用视频资产，请先前往「待发布任务」上传或关联本机视频")
                if target.platform in ("Douyin", "Channels"):
                    cover2_asset = sched_assets.get("cover2") or _fallback_asset(
                        old_snap.get("cover2_asset_id"), "cover2"
                    )
                self._validate_local_media_node(
                    db,
                    actor,
                    acc,
                    [row for row in (video_asset, cover_asset, cover2_asset) if row is not None],
                )

            if target.platform == "GongZhongHao":
                wx_creds = self._wechat_creds_for_account(db, acc, fallback_owner=actor)
                req_mode = mode or target.execution_mode
                next_mode = "publish" if (req_mode == "publish" and wx_creds["configured"] and wx_creds["certified"]) else "draft"
            else:
                next_mode = mode or target.execution_mode
            next_owner = schedule_owner or target.schedule_owner
            if planned_at is not None and str(planned_at).strip():
                try:
                    parsed_planned = datetime.fromisoformat(str(planned_at).strip())
                    if parsed_planned.tzinfo is None:
                        parsed_planned = parsed_planned.replace(tzinfo=timezone(timedelta(hours=8)))
                    planned_utc = parsed_planned.astimezone(timezone.utc).isoformat()
                except ValueError:
                    raise HTTPException(422, "计划时间格式无效")
            else:
                planned_utc = target.planned_at_utc
            if next_owner == "server" and planned_utc < now():
                planned_utc = now()
            self._check_daily_limit(db, acc.id, planned_utc, exclude_attempt_id=src.id)

            v_meta = self._asset_snapshot_meta(video_asset)
            c_meta = self._asset_snapshot_meta(cover_asset)
            c2_meta = self._asset_snapshot_meta(cover2_asset)
            img_metas = [self._asset_snapshot_meta(img) for img in image_assets]

            effective_title = (
                str(title).strip()[:120]
                if title is not None and str(title).strip()
                else str(draft.payload.get("title") or old_snap.get("title") or "")
            )
            if publish_copy is not None:
                effective_desc = str(publish_copy).strip()[:1000]
            elif target.platform == "GongZhongHao":
                effective_desc = draft.payload.get("body", "")
            else:
                effective_desc = (
                    video_publish_copy(draft.payload)
                    or (str(draft.payload.get("body") or "").strip()[:1000] if content_type == "pics" else "")
                    or str(old_snap.get("desc") or "").strip()
                )
            effective_tags = (
                self._clean_tags(tags)
                if tags is not None
                else list(old_snap.get("tags") or [])
            )
            effective_comment = (
                self._clean_comment(comment)
                if comment is not None
                else old_snap.get("comment")
            )
            raw_next_opts = (
                dict(platform_options)
                if isinstance(platform_options, dict)
                else dict(old_snap.get("platform_options") or {})
            )
            if target.platform == "Channels":
                raw_next_opts = self.normalize_channels_platform_options(
                    target.platform,
                    raw_next_opts,
                    fallback_title=effective_title,
                    strict=True,
                )

            fresh_snapshot = {
                "content_type": content_type,
                "title": effective_title,
                "desc": effective_desc,
                "video_asset_id": v_meta["asset_id"] if v_meta else None,
                "video_hash": v_meta["hash"] if v_meta else None,
                "video_filename": v_meta["filename"] if v_meta else None,
                "video_storage_mode": v_meta["storage_mode"] if v_meta else None,
                "video_local_path": v_meta["local_path"] if v_meta else None,
                "video_bytes": v_meta["bytes"] if v_meta else None,
                "video_owner_node_id": v_meta["owner_node_id"] if v_meta else None,
                "cover_asset_id": c_meta["asset_id"] if c_meta else None,
                "cover_hash": c_meta["hash"] if c_meta else None,
                "cover_filename": c_meta["filename"] if c_meta else None,
                "cover_storage_mode": c_meta["storage_mode"] if c_meta else None,
                "cover_local_path": c_meta["local_path"] if c_meta else None,
                "cover_owner_node_id": c_meta["owner_node_id"] if c_meta else None,
                "cover_bytes": c_meta["bytes"] if c_meta else None,
                "cover2_asset_id": c2_meta["asset_id"] if c2_meta else None,
                "cover2_hash": c2_meta["hash"] if c2_meta else None,
                "cover2_filename": c2_meta["filename"] if c2_meta else None,
                "cover2_storage_mode": c2_meta["storage_mode"] if c2_meta else None,
                "cover2_local_path": c2_meta["local_path"] if c2_meta else None,
                "cover2_owner_node_id": c2_meta["owner_node_id"] if c2_meta else None,
                "cover2_bytes": c2_meta["bytes"] if c2_meta else None,
                "images": [m for m in img_metas if m],
                "tags": effective_tags,
                "comment": effective_comment,
                "platform_options": raw_next_opts,
            }
            fresh_hash = _publish_snapshot_hash(fresh_snapshot)

            target.draft_version = cur_ver
            target.content_type = content_type
            target.approved_snapshot_json = fresh_snapshot
            target.snapshot_hash = fresh_hash
            target.execution_mode = next_mode
            target.schedule_owner = next_owner
            target.planned_at_utc = planned_utc
            target.status = "QUEUED"
            target.updated_at = now()

            sched = db.get(Record, target.schedule_id)
            primary_asset_id = video_asset.id if video_asset else (image_assets[0].id if image_assets else None)
            if sched and sched.kind == "schedules":
                sp = dict(sched.payload or {})
                snap_sp = dict(sp.get("snapshot") or {})
                snap_sp["publish_copy"] = effective_desc
                snap_sp["platform_options"] = raw_next_opts
                sp["snapshot"] = snap_sp
                sp["tags"] = effective_tags
                sp["comment"] = effective_comment
                sp["planned_at"] = planned_utc
                if sp.get("status") == "needs_review":
                    sp["status"] = "planned"
                sp["version"] = cur_ver
                sp["title"] = effective_title
                if primary_asset_id:
                    sp["asset_id"] = primary_asset_id
                sched.payload = sp
                sched.updated_at = now()

            max_no = max(
                (a.attempt_no for a in db.scalars(select(PublishAttempt).where(PublishAttempt.target_id == target.id))),
                default=src.attempt_no,
            )
            new_no = max_no + 1
            new_att = PublishAttempt(
                id=uid(),
                target_id=target.id,
                attempt_no=new_no,
                idempotency_key=f"republish:{target.id}:{new_no}:{uid()[:8]}",
                state="QUEUED",
                node_id=None if target.platform == "GongZhongHao" else (node.id if node else acc.node_id),
                node_name_snapshot="服务端直连微信官方 API" if target.platform == "GongZhongHao" else (node.name if node else None),
                verification_status="pending",
            )
            db.add(new_att)
            db.commit()
            new_att_id = new_att.id

        return self.execute_attempt(new_att_id, actor=actor)

    def cancel_attempt(self, actor: User, attempt_id: str) -> dict[str, Any]:
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            att = db.get(PublishAttempt, attempt_id)
            if not att:
                raise HTTPException(404, "发布任务不存在")
            target = db.get(PublishTarget, att.target_id)
            if actor is not None and not self._can_access_target(db, actor, target, write=True):
                raise HTTPException(403, "没有此发布任务的操作权限")
            acc = db.get(PlatformAccount, target.account_id)
            nodes = {n.id: n for n in db.scalars(select(ExecutorNode))}
            node = self._resolve_display_node(acc, nodes, actor=actor)
            if not self._can_access_account(db, actor, acc, node, write=True):
                raise HTTPException(403, "没有此账号的操作权限")
            self._enforce_local_node_owner(actor, acc, node)
            self._require_live_publish_schedule(db, target)
            if att.state == "CANCELLED":
                return _attempt_dict(att, target, acc)
            if att.state in ("QUEUED", "WAITING_CLIENT_ONLINE", "RETRYABLE_FAILED", "REJECTED", "MISSED", "DRAFT_PUSHED"):
                now_iso = now()
                att.state = "CANCELLED"
                att.verification_status = "cancelled"
                att.verification_detail = "任务已取消"
                if target.status != "PUBLISHED" and not self._has_newer_live_attempt(db, target.id, att):
                    target.status = "CANCELLED"
                    sched = db.get(Record, target.schedule_id)
                    if sched and sched.kind == "schedules" and (sched.payload or {}).get("status") != "published":
                        sp = dict(sched.payload or {})
                        sp["status"] = "cancelled"
                        sched.payload = sp
                        sched.updated_at = now_iso
                att.updated_at = now_iso
                db.commit()
                return _attempt_dict(att, target, acc)
            if att.state == "PUBLISHED":
                raise HTTPException(409, "已发表作品不能通过取消任务撤回")
            if not att.vendor_local_id:
                pub_sib = self._find_published_sibling(db, target.id, att.id)
                if pub_sib is not None:
                    now_iso = now()
                    att.state = "CANCELLED"
                    att.remote_status = att.remote_status or "superseded"
                    att.verification_status = "cancelled"
                    att.verification_detail = (
                        f"同排期第 {pub_sib.attempt_no} 次执行已确认发布成功，本次记录已取消收口"
                    )
                    att.last_verified_at = now_iso
                    att.updated_at = now_iso
                    db.commit()
                    return _attempt_dict(att, target, acc)
                raise HTTPException(409, "未知远端任务ID，请先核对任务状态")
            local_id = att.vendor_local_id
            account_id = acc.id
            db.commit()

        _, res = self._execute_mcp(
            actor=actor,
            node_id=None,
            account_id=account_id,
            action_type="cancel_publish",
            tool_name="vcat_cancel_publish_task",
            arguments={"localId": local_id},
            requires_rate_limit=True,
        )
        remote_missing = (not res.ok) and self._is_remote_task_not_found_error(res.error_message)
        if not res.ok and not remote_missing:
            raise HTTPException(502, res.error_message or "取消远端任务失败")
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            att = db.get(PublishAttempt, attempt_id)
            target = db.get(PublishTarget, att.target_id)
            now_iso = now()
            att.state = "CANCELLED"
            att.verification_status = "cancelled"
            if remote_missing:
                att.remote_status = "task_missing"
                att.verification_detail = "远端发布任务已不存在，已在本地收口为已取消"
            else:
                att.verification_detail = "已取消发布任务"
            att.last_verified_at = now_iso
            if target.status != "PUBLISHED" and not self._has_newer_live_attempt(db, target.id, att):
                target.status = "CANCELLED"
            att.updated_at = now_iso
            db.commit()
            return _attempt_dict(att, target, db.get(PlatformAccount, target.account_id))

    def execute_publish_draft_attempt(
        self,
        attempt_id: str,
        *,
        actor: User | None = None,
        platform_options: dict[str, Any] | None = None,
        now_dt: datetime | None = None,
    ) -> dict[str, Any]:
        """Execute a QUEUED publish-draft promotion attempt via vcat_publish_draft."""
        actor_label = (actor.username or actor.id) if actor else "system:publish-service"
        current_dt = now_dt or datetime.now(timezone.utc)
        current_utc = current_dt.isoformat()
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            promo = db.get(PublishAttempt, attempt_id)
            if not promo:
                raise HTTPException(404, "草稿转正任务不存在")
            target = db.get(PublishTarget, promo.target_id)
            acc = db.get(PlatformAccount, target.account_id)
            node = self._resolve_execution_node_for_target(db, acc, target, actor=actor) if acc else None
            if promo.state != "QUEUED":
                return _attempt_dict(promo, target, acc)
            schedule = db.get(Record, target.schedule_id)
            owner = actor
            if owner is None:
                owner_id = target.created_by or (schedule.owner_id if schedule else None)
                owner = db.get(User, owner_id) if owner_id else None
            precond_err: str | None = None
            try:
                self._assert_publish_schedule_active(db, target, owner, acc, node, check_draft=True)
            except HTTPException as exc:
                precond_err = str(exc.detail)
            if precond_err:
                promo.state = "CANCELLED"
                promo.error_class = "DRAFT_INVALID"
                promo.error_message = precond_err
                promo.updated_at = current_utc
                target.status = "NEEDS_REVIEW"
                target.last_error_stage = "publish"
                _record_publish_event(
                    db,
                    target=target,
                    attempt_id=promo.id,
                    event_type="PUBLISH_FAILED",
                    status_after="failed",
                    actor=actor_label,
                    created_at=current_utc,
                    detail={"error_class": "DRAFT_INVALID", "error_message": precond_err},
                )
                db.commit()
                return _attempt_dict(promo, target, acc)
            if not self.router.is_node_ready(node):
                promo.state = "WAITING_CLIENT_ONLINE"
                promo.error_class = "CLIENT_OFFLINE"
                promo.error_message = "当前账号暂无在线本机执行端，已挂起等待上线后自动续发"
                promo.verification_status = "confirmed_failed"
                promo.verification_detail = promo.error_message
                promo.updated_at = current_utc
                target.status = "WAITING_CLIENT_ONLINE"
                target.last_error_stage = "publish"
                _record_publish_event(
                    db,
                    target=target,
                    attempt_id=promo.id,
                    event_type="PUBLISH_FAILED",
                    status_after="failed",
                    actor=actor_label,
                    created_at=current_utc,
                    detail={"error_class": "CLIENT_OFFLINE", "error_message": promo.error_message},
                )
                db.commit()
                return _attempt_dict(promo, target, acc)

            draft_ref = str(promo.vendor_draft_id or target.vcat_draft_id or "").strip()
            batch_name = promo.vendor_batch_name or f"acq-draft-{promo.id[:8]}-{promo.attempt_no}"
            promo.vendor_batch_name = batch_name
            promo.state = "SUBMITTING"
            promo.verification_status = "verifying"
            promo.submit_started_at = current_utc
            promo.last_progress_at = current_utc
            promo.lease_until = (current_dt + timedelta(seconds=300)).isoformat()
            promo.updated_at = current_utc
            target.status = "SUBMITTING"
            target.last_error_stage = None
            _record_publish_event(
                db,
                target=target,
                attempt_id=promo.id,
                event_type="PUBLISH_STARTED",
                status_after="pending",
                actor=actor_label,
                created_at=current_utc,
                detail={"draft_id": draft_ref, "batch_name": batch_name},
            )
            draft_id_arg: Any = int(draft_ref) if draft_ref.isdigit() else draft_ref
            args: dict[str, Any] = {
                "draftId": draft_id_arg,
                "uid": acc.vendor_uid,
                "batchName": batch_name,
                "start": True,
            }
            eff_opts = platform_options if platform_options is not None else (target.approved_snapshot_json or {}).get("platform_options")
            if eff_opts:
                args["platformOptions"] = eff_opts
            promo.node_id = node.id
            promo.node_name_snapshot = node.name
            node_id = node.id
            acc_id = acc.id
            promo_no = promo.attempt_no
            db.commit()

        _, res = self._execute_mcp(
            actor=actor,
            node_id=node_id,
            account_id=acc_id,
            action_type="publish_draft",
            tool_name="vcat_publish_draft",
            arguments=args,
            requires_rate_limit=True,
            sync_wait_sec=45.0,
            timeout_sec=300,
            action_id=f"attempt-{attempt_id}-{promo_no}",
        )
        return self._finalize_attempt_from_result(
            attempt_id,
            tool_name="vcat_publish_draft",
            res=res,
            actor=actor,
            force_prepublish_draft=False,
            now_dt=current_dt,
        )

    def retry_attempt(self, actor: User, attempt_id: str) -> dict[str, Any]:
        is_publish_draft = False
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            att = db.get(PublishAttempt, attempt_id)
            if not att:
                raise HTTPException(404, "发布任务不存在")
            target = db.get(PublishTarget, att.target_id)
            if actor is not None and not self._can_access_target(db, actor, target, write=True):
                raise HTTPException(403, "没有此发布任务的操作权限")
            acc = db.get(PlatformAccount, target.account_id)
            nodes = {n.id: n for n in db.scalars(select(ExecutorNode))}
            node = self._resolve_display_node(acc, nodes, actor=actor)
            self._assert_publish_schedule_active(db, target, actor, acc, node, check_draft=True)
            if att.state not in ("RETRYABLE_FAILED", "WAITING_CLIENT_ONLINE"):
                raise HTTPException(409, f"状态 {att.state} 禁止重试（结果未知或已提交任务须先核对）")
            is_publish_draft = bool(att.idempotency_key.startswith("publish-draft:") and (att.vendor_draft_id or target.vcat_draft_id))
            att.attempt_no += 1
            att.state = "QUEUED"
            att.error_class = None
            att.error_message = None
            att.updated_at = now()
            db.commit()
        if is_publish_draft:
            return self.execute_publish_draft_attempt(attempt_id, actor=actor)
        return self.execute_attempt(attempt_id, actor=actor)

    def confirm_wechat_published(self, actor: User, attempt_id: str, evidence_url: str) -> dict[str, Any]:
        parsed = urlparse((evidence_url or "").strip())
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise HTTPException(422, "请填写有效的公众号公开文章 URL 作为发表凭证")
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            att = db.get(PublishAttempt, attempt_id)
            if not att:
                raise HTTPException(404, "发布任务不存在")
            target = db.get(PublishTarget, att.target_id)
            if actor is not None and not self._can_access_target(db, actor, target, write=True):
                raise HTTPException(403, "没有此发布任务的操作权限")
            acc = db.get(PlatformAccount, target.account_id)
            nodes = {n.id: n for n in db.scalars(select(ExecutorNode))}
            node = self._resolve_display_node(acc, nodes, actor=actor)
            if not self._can_access_account(db, actor, acc, node, write=True):
                raise HTTPException(403, "没有此账号的操作权限")
            self._enforce_local_node_owner(actor, acc, node)
            self._require_live_publish_schedule(db, target)
            if att.state != "DRAFT_PUSHED":
                raise HTTPException(409, "仅草稿态记录可确认群发")
            att.state = "PUBLISHED"
            att.evidence_url = evidence_url.strip()
            pub_ts = now()
            target.status = "PUBLISHED"
            target.published_at_utc = target.published_at_utc or pub_ts
            target.last_error_stage = None
            self._settle_superseded_attempts(db, target, att, now_iso=pub_ts)
            _record_publish_event(
                db,
                target=target,
                attempt_id=att.id,
                event_type="PUBLISH_SUCCEEDED",
                status_after="published",
                actor=actor.username or actor.id,
                detail={"evidence_url": att.evidence_url},
            )
            att.updated_at = pub_ts
            db.commit()
            return _attempt_dict(att, target, acc)

    def list_drafts(self, actor: User, ip_id: str = "", sync_remote: bool = False) -> dict[str, Any]:
        local = [t for t in self.list_attempts(actor, ip_id=ip_id) if t.get("state") == "DRAFT_PUSHED" and not t.get("removal_reason")]
        remote_drafts: list[dict[str, Any]] = []
        node_id = self._owned_operation_node(actor, None) if sync_remote else None
        if sync_remote and (actor.role == "admin" or node_id):
            _, res = self._execute_mcp(
                actor=actor,
                node_id=node_id,
                account_id=None,
                action_type="list_drafts",
                tool_name="vcat_list_drafts",
                arguments={"page": 1, "pageSize": 50},
                requires_rate_limit=False,
            )
            if res.ok and isinstance(res.payload, dict):
                remote_drafts = res.payload.get("list") or []
        return {"items": local, "remote_drafts": remote_drafts}

    def publish_draft(
        self,
        actor: User | None,
        attempt_id: str,
        *,
        confirm: bool = False,
        schedule_owner: str = "server",
        planned_at: str | None = None,
        platform_options: dict[str, Any] | None = None,
        now_dt: datetime | None = None,
    ) -> dict[str, Any]:
        if not confirm:
            raise HTTPException(422, "草稿转正式发布必须显式确认 confirm=true")
        if schedule_owner not in ("server", "platform"):
            raise HTTPException(422, "定时归属仅支持 server 或 platform")

        current_dt = now_dt or datetime.now(timezone.utc)
        promo_key = f"publish-draft:{attempt_id}"
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            src = db.get(PublishAttempt, attempt_id)
            if not src:
                raise HTTPException(404, "草稿任务不存在")
            target = db.get(PublishTarget, src.target_id)
            if actor is not None and not self._can_access_target(db, actor, target, write=True):
                raise HTTPException(403, "没有此发布任务的操作权限")
            acc = db.get(PlatformAccount, target.account_id)
            nodes = {n.id: n for n in db.scalars(select(ExecutorNode))}
            node = self._resolve_display_node(acc, nodes, actor=actor)
            schedule = db.get(Record, target.schedule_id)
            owner = actor
            if owner is None:
                owner_id = target.created_by or (schedule.owner_id if schedule else None)
                owner = db.get(User, owner_id) if owner_id else None
            _, draft = self._assert_publish_schedule_active(db, target, owner, acc, node, check_draft=True)
            if target.platform == "GongZhongHao":
                draft_ref = str(src.vendor_draft_id or target.vcat_draft_id or "").strip()
                if src.state != "DRAFT_PUSHED" or not draft_ref or draft_ref.startswith("manual-"):
                    raise HTTPException(422, "当前草稿未通过微信官方 API 入箱，请先配置公众号 API 重新推送草稿，或前往公众平台群发后登记链接")
                wx_creds = self._wechat_creds_for_account(db, acc)
                if not wx_creds["configured"]:
                    raise HTTPException(422, "尚未配置微信公众号 AppID/AppSecret，请先在「账号与授权」或「系统设置」配置")
                if not wx_creds["certified"]:
                    raise HTTPException(422, "该公众号未勾选「已认证」，暂不可调用正式发表（freepublish）接口")
                pub_res = submit_official_account_publish(
                    app_id=wx_creds["app_id"],
                    app_secret=wx_creds["app_secret"],
                    media_id=draft_ref,
                )
                if not pub_res.ok or not pub_res.publish_id:
                    raise HTTPException(502, pub_res.error_message or "调用微信正式发表接口失败")
                ts_now = current_dt.isoformat()
                src.state = "PUBLISHING"
                src.platform_post_id = pub_res.publish_id
                src.remote_status = "freepublish_submitted"
                src.verification_status = "verifying"
                src.verification_detail = "已提交微信官方正式发表（freepublish），系统将自动核对状态并回填链接"
                src.error_class = None
                src.error_message = None
                src.last_verified_at = ts_now
                src.updated_at = ts_now
                target.execution_mode = "publish"
                target.status = "PUBLISHING"
                target.last_error_stage = None
                _record_publish_event(
                    db,
                    target=target,
                    attempt_id=src.id,
                    event_type="PUBLISH_SUBMITTED",
                    status_after="publishing",
                    actor=(actor.username or actor.id) if actor else "scheduler",
                    detail={"vcat_draft_id": draft_ref, "publish_id": pub_res.publish_id},
                )
                db.commit()
                return _attempt_dict(src, target, acc)
            draft_ref = str(src.vendor_draft_id or target.vcat_draft_id or "").strip()
            if src.state != "DRAFT_PUSHED" or not draft_ref:
                raise HTTPException(409, "仅带有远端草稿 ID 的草稿态记录可转正式发布")
            existing_promo = db.scalar(select(PublishAttempt).where(PublishAttempt.idempotency_key == promo_key))
            if existing_promo and existing_promo.state not in ("WAITING_CLIENT_ONLINE", "RETRYABLE_FAILED"):
                raise HTTPException(409, "该草稿已发起过转正式发布，请在任务列表查看或核对结果")
            if (target.approved_snapshot_json or {}).get("desc", "") != video_publish_copy(draft.payload):
                raise HTTPException(409, "本机发布端旧草稿的描述与当前简述不一致，请取消旧排期，重新排期并推送草稿")

            planned_utc = target.planned_at_utc
            if planned_at:
                planned_utc = datetime.fromisoformat(planned_at).astimezone(timezone.utc).isoformat()
            self._check_daily_limit(db, acc.id, planned_utc, exclude_attempt_id=attempt_id)

            if existing_promo:
                promo_id = existing_promo.id
                existing_promo.attempt_no += 1
                existing_promo.state = "QUEUED"
                existing_promo.error_class = None
                existing_promo.error_message = None
                existing_promo.updated_at = current_dt.isoformat()
            else:
                max_no = max((a.attempt_no for a in db.scalars(select(PublishAttempt).where(PublishAttempt.target_id == target.id))), default=1)
                promo_id = uid()
                promo_no = max_no + 1
                batch_name = f"acq-draft-{promo_id[:8]}-{promo_no}"
                promo = PublishAttempt(
                    id=promo_id,
                    target_id=target.id,
                    attempt_no=promo_no,
                    idempotency_key=promo_key,
                    state="QUEUED",
                    node_id=node.id if node else acc.node_id,
                    node_name_snapshot=node.name if node else None,
                    vendor_draft_id=draft_ref,
                    vendor_batch_name=batch_name,
                    verification_status="pending",
                )
                db.add(promo)

            target.execution_mode = "publish"
            target.schedule_owner = schedule_owner
            target.planned_at_utc = planned_utc
            target.status = "QUEUED"
            target.last_error_stage = None
            db.commit()

        return self.execute_publish_draft_attempt(
            promo_id,
            actor=actor,
            platform_options=platform_options,
            now_dt=current_dt,
        )

    # ---------- Posts, Stats, Comments, Messages, Monitors ----------

    @staticmethod
    def _is_official_api_wechat_account(acc: PlatformAccount) -> bool:
        if acc.platform != "GongZhongHao":
            return False
        vuid = str(acc.vendor_uid or "").strip()
        return acc.source in ("user_wechat_settings", "wechat_api") or vuid.startswith(("wx", "wxmp_", "wxpersonal_"))

    @staticmethod
    def _clean_vcat_sync_error(msg: str | None, default_msg: str) -> str:
        raw = str(msg or "").strip()
        if not raw:
            return default_msg
        if "vcat_list_accounts" in raw or "未找到账号" in raw:
            return "本机执行端未找到该账号，请确认该账号已在本机发布端登录，并先在「账号与授权」点击「同步账号」"
        return raw

    def _resolve_vcat_wechat_uid(self, actor: User, nickname: str) -> str | None:
        clean_nick = (nickname or "").strip().lower()
        if not clean_nick:
            return None
        try:
            node_id = self._owned_operation_node(actor, None)
            if not node_id:
                return None
            _, items, _ = self._fetch_all_remote_accounts(actor, node_id=node_id)
        except HTTPException:
            return None
        for raw in items:
            if not isinstance(raw, dict):
                continue
            if str(raw.get("platform") or "") == "GongZhongHao" and str(raw.get("nickname") or "").strip().lower() == clean_nick:
                uid_val = str(raw.get("uid") or "").strip()
                if uid_val:
                    return uid_val
        return None

    def refresh_account_stats(self, actor: User, account_id: str) -> dict[str, Any]:
        with self.Session() as db:
            acc = db.get(PlatformAccount, account_id)
            if not acc:
                raise HTTPException(404, "账号不存在")
            nodes = {n.id: n for n in db.scalars(select(ExecutorNode))}
            node = self._resolve_display_node(acc, nodes, actor=actor)
            if not self._can_access_account(db, actor, acc, node, write=True):
                raise HTTPException(403, "无权刷新该账号")
            vendor_uid, ip_id, acc_nickname = acc.vendor_uid, acc.ip_id, acc.nickname
            is_wx_api = self._is_official_api_wechat_account(acc)
            wx_creds = self._wechat_creds_for_account(db, acc, fallback_owner=actor) if is_wx_api else None

        if is_wx_api:
            wx_err: str | None = None
            if wx_creds and wx_creds["configured"]:
                wstats = fetch_official_account_stats(app_id=wx_creds["app_id"], app_secret=wx_creds["app_secret"])
                if wstats.ok:
                    total = {"fans": wstats.fans_total, "like": wstats.likes, "favorite": wstats.favorites}
                    daily = wstats.daily
                    with self.Session() as db:
                        db.connection().exec_driver_sql("BEGIN IMMEDIATE")
                        today = business_today()
                        snap = db.scalar(
                            select(MetricSnapshot).where(
                                MetricSnapshot.subject_type == "account",
                                MetricSnapshot.subject_id == account_id,
                                MetricSnapshot.observed_date == today,
                                MetricSnapshot.metric_type == "cumulative",
                            )
                        )
                        vals = {
                            "fans_total": clean_metric_number(total.get("fans")),
                            "likes": clean_metric_number(total.get("like")),
                            "favorites": clean_metric_number(total.get("favorite")),
                        }
                        if snap:
                            for k, v in vals.items():
                                setattr(snap, k, v)
                            snap.updated_at = now()
                        else:
                            db.add(
                                MetricSnapshot(
                                    id=uid(),
                                    subject_type="account",
                                    subject_id=account_id,
                                    ip_id=ip_id,
                                    observed_date=today,
                                    metric_type="cumulative",
                                    **vals,
                                )
                            )
                        for d in daily:
                            if not isinstance(d, dict) or not d.get("date"):
                                continue
                            obs = str(d["date"])[:10]
                            dsnap = db.scalar(
                                select(MetricSnapshot).where(
                                    MetricSnapshot.subject_type == "account",
                                    MetricSnapshot.subject_id == account_id,
                                    MetricSnapshot.observed_date == obs,
                                    MetricSnapshot.metric_type == "daily_delta",
                                )
                            )
                            dvals = {
                                "views": clean_metric_number(d.get("view")),
                                "likes": clean_metric_number(d.get("like")),
                                "comments": clean_metric_number(d.get("comment")),
                                "forwards": clean_metric_number(d.get("forward")),
                                "favorites": clean_metric_number(d.get("favorite")),
                                "fans_total": clean_metric_number(d.get("fansTotal")),
                                "fans_add": clean_metric_number(d.get("fansAdd")),
                            }
                            if dsnap:
                                for k, v in dvals.items():
                                    setattr(dsnap, k, v)
                                dsnap.updated_at = now()
                            else:
                                db.add(
                                    MetricSnapshot(
                                        id=uid(),
                                        subject_type="account",
                                        subject_id=account_id,
                                        ip_id=ip_id,
                                        observed_date=obs,
                                        metric_type="daily_delta",
                                        **dvals,
                                    )
                                )
                        db.commit()
                    return {"account_id": account_id, "total": total, "daily_count": len(daily), "source": "wechat_api"}
                wx_err = wstats.error_message
            else:
                wx_err = "当前公众号尚未配置 AppID / AppSecret，请先在「管理 → 个人配置」或「账号与授权」完成配置"
            matched_vcat_uid = self._resolve_vcat_wechat_uid(actor, acc_nickname)
            if not matched_vcat_uid:
                raise HTTPException(409, wx_err or "当前公众号暂不支持通过官方 API 同步统计数据")
            vendor_uid = matched_vcat_uid

        exec_node, ref_res = self._execute_mcp(
            actor=actor,
            node_id=None,
            account_id=account_id,
            action_type="refresh_account_stats",
            tool_name="vcat_refresh_account_stats",
            arguments={"uids": [vendor_uid]},
            requires_rate_limit=True,
        )
        if not ref_res.ok:
            raise HTTPException(502, self._clean_vcat_sync_error(ref_res.error_message, "刷新账号统计失败"))

        _, get_res = self._execute_mcp(
            actor=actor,
            node_id=exec_node.id,
            account_id=account_id,
            action_type="get_account_stats",
            tool_name="vcat_get_account_stats",
            arguments={"uid": vendor_uid},
            requires_rate_limit=False,
        )
        if not get_res.ok or not isinstance(get_res.payload, dict):
            raise HTTPException(502, self._clean_vcat_sync_error(get_res.error_message, "读取账号统计失败"))
        data = get_res.payload
        total = data.get("total") or {}
        daily = data.get("daily") or []
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            today = business_today()
            snap = db.scalar(
                select(MetricSnapshot).where(
                    MetricSnapshot.subject_type == "account",
                    MetricSnapshot.subject_id == account_id,
                    MetricSnapshot.observed_date == today,
                    MetricSnapshot.metric_type == "cumulative",
                )
            )
            vals = {
                "fans_total": clean_metric_number(total.get("fans")),
                "likes": clean_metric_number(total.get("like")),
                "favorites": clean_metric_number(total.get("favorite")),
            }
            if snap:
                for k, v in vals.items():
                    setattr(snap, k, v)
                snap.updated_at = now()
            else:
                db.add(
                    MetricSnapshot(
                        id=uid(),
                        subject_type="account",
                        subject_id=account_id,
                        ip_id=ip_id,
                        observed_date=today,
                        metric_type="cumulative",
                        **vals,
                    )
                )
            for d in daily:
                if not isinstance(d, dict) or not d.get("date"):
                    continue
                obs = str(d["date"])[:10]
                dsnap = db.scalar(
                    select(MetricSnapshot).where(
                        MetricSnapshot.subject_type == "account",
                        MetricSnapshot.subject_id == account_id,
                        MetricSnapshot.observed_date == obs,
                        MetricSnapshot.metric_type == "daily_delta",
                    )
                )
                dvals = {
                    "views": clean_metric_number(d.get("view")),
                    "likes": clean_metric_number(d.get("like")),
                    "comments": clean_metric_number(d.get("comment")),
                    "forwards": clean_metric_number(d.get("forward")),
                    "favorites": clean_metric_number(d.get("favorite")),
                    "fans_total": clean_metric_number(d.get("fansTotal")),
                    "fans_add": clean_metric_number(d.get("fansAdd")),
                }
                if dsnap:
                    for k, v in dvals.items():
                        setattr(dsnap, k, v)
                    dsnap.updated_at = now()
                else:
                    db.add(
                        MetricSnapshot(
                            id=uid(),
                            subject_type="account",
                            subject_id=account_id,
                            ip_id=ip_id,
                            observed_date=obs,
                            metric_type="daily_delta",
                            **dvals,
                        )
                    )
            db.commit()
        return {"account_id": account_id, "total": total, "daily_count": len(daily)}

    def sync_posts(self, actor: User, account_id: str) -> dict[str, Any]:
        with self.Session() as db:
            acc = db.get(PlatformAccount, account_id)
            if not acc:
                raise HTTPException(404, "账号不存在")
            nodes = {n.id: n for n in db.scalars(select(ExecutorNode))}
            node = self._resolve_display_node(acc, nodes, actor=actor)
            if not self._can_access_account(db, actor, acc, node, write=True):
                raise HTTPException(403, "无权同步该账号作品")
            vendor_uid, ip_id, acc_nickname = acc.vendor_uid, acc.ip_id, acc.nickname
            is_wx_api = self._is_official_api_wechat_account(acc)
            wx_creds = self._wechat_creds_for_account(db, acc, fallback_owner=actor) if is_wx_api else None

        if is_wx_api:
            wx_err: str | None = None
            if wx_creds and wx_creds["configured"]:
                wposts = fetch_official_account_posts(app_id=wx_creds["app_id"], app_secret=wx_creds["app_secret"])
                if wposts.ok:
                    upserted = 0
                    with self.Session() as db:
                        db.connection().exec_driver_sql("BEGIN IMMEDIATE")
                        for p in wposts.items:
                            pid = str(p.get("postId") or "").strip()
                            if not pid:
                                continue
                            row = db.scalar(
                                select(PublishedPost).where(
                                    PublishedPost.platform == "GongZhongHao",
                                    PublishedPost.vendor_uid == vendor_uid,
                                    PublishedPost.vendor_post_id == pid,
                                )
                            )
                            if not row:
                                row = PublishedPost(
                                    id=uid(),
                                    platform="GongZhongHao",
                                    account_id=account_id,
                                    ip_id=ip_id,
                                    vendor_uid=vendor_uid,
                                    vendor_post_id=pid,
                                    title=str(p.get("title") or ""),
                                    url=str(p.get("url") or ""),
                                    publish_status=str(p.get("publishStatus") or "published"),
                                    post_time_utc=p.get("postTime"),
                                    last_synced_at=now(),
                                )
                                db.add(row)
                            else:
                                row.title = str(p.get("title") or row.title)
                                row.url = str(p.get("url") or row.url)
                                row.post_time_utc = p.get("postTime") or row.post_time_utc
                                row.last_synced_at = now()
                                row.updated_at = now()
                            upserted += 1
                        db.commit()
                    return {"account_id": account_id, "synced": upserted, "source": "wechat_api"}
                wx_err = wposts.error_message
            else:
                wx_err = "当前公众号尚未配置 AppID / AppSecret，请先在「管理 → 个人配置」或「账号与授权」完成配置"
            matched_vcat_uid = self._resolve_vcat_wechat_uid(actor, acc_nickname)
            if not matched_vcat_uid:
                raise HTTPException(409, wx_err or "当前公众号暂不支持通过官方 API 拉取已发布作品")
            vendor_uid = matched_vcat_uid

        exec_node, start_res = self._execute_mcp(
            actor=actor,
            node_id=None,
            account_id=account_id,
            action_type="start_post_sync",
            tool_name="vcat_start_post_sync",
            arguments={"uids": [vendor_uid], "postRangeType": "latest", "limit": 20, "daily": True, "maxRun": 1, "errorNotice": False},
            requires_rate_limit=True,
        )
        if not start_res.ok:
            raise HTTPException(502, self._clean_vcat_sync_error(start_res.error_message, "启动作品同步失败"))

        for _ in range(8):
            _, st_res = self._execute_mcp(
                actor=actor,
                node_id=exec_node.id,
                account_id=account_id,
                action_type="poll_post_sync",
                tool_name="vcat_get_post_sync",
                arguments={},
                requires_rate_limit=False,
            )
            if st_res.ok and isinstance(st_res.payload, dict) and int(st_res.payload.get("looping", 0)) == 0:
                break
            time.sleep(1.5)

        _, list_res = self._execute_mcp(
            actor=actor,
            node_id=exec_node.id,
            account_id=account_id,
            action_type="list_posts",
            tool_name="vcat_list_posts",
            arguments={"uids": [vendor_uid], "page": 1, "pageSize": 50},
            requires_rate_limit=False,
        )
        if not list_res.ok or not isinstance(list_res.payload, dict):
            raise HTTPException(502, list_res.error_message or "读取作品列表失败")
        items = list_res.payload.get("list") or []
        upserted = 0
        seen_pids: set[str] = set()
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            today = business_today()
            for p in items:
                if not isinstance(p, dict) or not p.get("postId"):
                    continue
                plat = str(p.get("platform") or acc.platform).strip()
                plat_norm = self._normalize_platform_key(plat)
                pid = str(p["postId"]).strip()
                if not pid or pid in seen_pids:
                    continue
                seen_pids.add(pid)
                existing_candidates = db.scalars(
                    select(PublishedPost).where(
                        PublishedPost.vendor_uid == vendor_uid,
                        PublishedPost.vendor_post_id == pid,
                    )
                ).all()
                row = next(
                    (
                        cand for cand in existing_candidates
                        if not plat_norm or self._normalize_platform_key(cand.platform) == plat_norm
                    ),
                    existing_candidates[0] if existing_candidates else None,
                )
                if not row:
                    row = PublishedPost(
                        id=uid(),
                        platform=plat,
                        account_id=account_id,
                        ip_id=ip_id,
                        vendor_uid=vendor_uid,
                        vendor_post_id=pid,
                    )
                    db.add(row)
                    db.flush()
                row.title = str(p.get("title") or "")
                row.desc = p.get("desc")
                row.cover_url = p.get("cover")
                row.url = p.get("url")
                row.publish_status = str(p.get("publishStatus") or "published")
                row.post_time_utc = str(p.get("postTime") or "")
                row.last_synced_at = now()

                snap = db.scalar(
                    select(MetricSnapshot).where(
                        MetricSnapshot.subject_type == "post",
                        MetricSnapshot.subject_id == row.id,
                        MetricSnapshot.observed_date == today,
                        MetricSnapshot.metric_type == "cumulative",
                    )
                )
                mvals = {
                    "views": clean_metric_number(p.get("view")),
                    "likes": clean_metric_number(p.get("like")),
                    "comments": clean_metric_number(p.get("comment")),
                    "forwards": clean_metric_number(p.get("forward")),
                    "favorites": clean_metric_number(p.get("favorite") if p.get("favorite") is not None else p.get("love")),
                    "fans_add": clean_metric_number(p.get("fansAdd")),
                    "full_view_rate": clean_metric_number(p.get("fullView"), as_float=True),
                    "avg_view_sec": clean_metric_number(p.get("viewTime"), as_float=True),
                }
                if snap:
                    for k, v in mvals.items():
                        setattr(snap, k, v)
                    snap.updated_at = now()
                else:
                    db.add(
                        MetricSnapshot(
                            id=uid(),
                            subject_type="post",
                            subject_id=row.id,
                            ip_id=ip_id,
                            observed_date=today,
                            metric_type="cumulative",
                            **mvals,
                        )
                    )
                upserted += 1
            db.commit()
        return {"synced": upserted, "posts": self.list_posts(actor, ip_id=ip_id or "")}

    @staticmethod
    def _normalize_platform_key(raw: str | None) -> str:
        s = str(raw or "").strip().lower()
        if not s:
            return ""
        aliases = {
            "douyin": "douyin",
            "抖音": "douyin",
            "dy": "douyin",
            "xiaohongshu": "xiaohongshu",
            "小红书": "xiaohongshu",
            "xhs": "xiaohongshu",
            "channels": "channels",
            "视频号": "channels",
            "微信视频号": "channels",
            "gongzhonghao": "gongzhonghao",
            "公众号": "gongzhonghao",
            "微信公众号": "gongzhonghao",
            "wechat": "gongzhonghao",
            "kuaishou": "kuaishou",
            "快手": "kuaishou",
            "bilibili": "bilibili",
            "哔哩哔哩": "bilibili",
            "b站": "bilibili",
            "toutiao": "toutiao",
            "头条号": "toutiao",
            "今日头条": "toutiao",
            "weibo": "weibo",
            "微博": "weibo",
            "zhihu": "zhihu",
            "知乎": "zhihu",
            "baijiahao": "baijiahao",
            "百家号": "baijiahao",
        }
        return aliases.get(s, s)

    def _select_platform_batch_accounts(
        self,
        actor: User,
        platform: str,
    ) -> tuple[str, str, list[dict[str, Any]], list[dict[str, Any]], int]:
        """Select deduplicated runnable & skipped accounts for a platform without creating any new account rows."""
        target_key = self._normalize_platform_key(platform)
        if not target_key:
            raise HTTPException(422, "请指定要同步的平台")
        all_accs = self.list_accounts(actor)
        matched = [
            a for a in all_accs
            if (a.get("account_status") or "active") != "disabled"
            and (
                self._normalize_platform_key(a.get("platform")) == target_key
                or self._normalize_platform_key(a.get("platform_name")) == target_key
            )
        ]
        if not matched:
            raise HTTPException(404, f"未找到平台「{platform}」下的可用账号")

        def _is_login_invalid(acc_item: dict[str, Any]) -> bool:
            st = str(acc_item.get("login_status") or "").strip().lower()
            return any(tok in st for tok in ("失效", "过期", "未登录", "expired", "invalid"))

        def _is_wx_api(acc_item: dict[str, Any]) -> bool:
            return (
                self._normalize_platform_key(acc_item.get("platform")) == "gongzhonghao"
                and str(acc_item.get("source") or "") in ("user_wechat_settings", "wechat_api")
            )

        def _rank_candidate(acc_item: dict[str, Any]) -> tuple[int, int, int, int]:
            can_op = 0 if acc_item.get("can_operate_node") is not False else 1
            ready = 0 if (acc_item.get("availability_status") == "ready" or _is_wx_api(acc_item)) else 1
            valid_login = 0 if not _is_login_invalid(acc_item) else 1
            owned = 0 if acc_item.get("owner_user_id") == actor.id else 1
            return (can_op, ready, valid_login, owned)

        # Idempotent deduplication by (normalized_platform, vendor_uid) so the same business account is synced at most once
        grouped: dict[str, list[dict[str, Any]]] = {}
        for a in matched:
            v_uid = str(a.get("vendor_uid") or a.get("id") or "").strip()
            grouped.setdefault(v_uid, []).append(a)

        deduped_count = 0
        unique_accounts: list[dict[str, Any]] = []
        for _vuid, cands in grouped.items():
            cands_sorted = sorted(cands, key=_rank_candidate)
            unique_accounts.append(cands_sorted[0])
            if len(cands_sorted) > 1:
                deduped_count += len(cands_sorted) - 1

        plat_code = str(unique_accounts[0].get("platform") or platform)
        plat_name = str(unique_accounts[0].get("platform_name") or PLATFORM_CN_MAP.get(plat_code, platform))

        runnable: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []
        for a in unique_accounts:
            nick = str(a.get("nickname") or a.get("vendor_uid") or a.get("id"))
            if a.get("can_operate_node") is False:
                skipped.append({"account_id": a["id"], "nickname": nick, "status": "skipped", "reason": "仅账号所属执行节点可触发同步"})
                continue
            if not _is_wx_api(a):
                if _is_login_invalid(a):
                    skipped.append({"account_id": a["id"], "nickname": nick, "status": "skipped", "reason": "账号登录已失效，请先重新登录"})
                    continue
                if a.get("availability_status") and a.get("availability_status") != "ready":
                    skipped.append({"account_id": a["id"], "nickname": nick, "status": "skipped", "reason": "所属本机执行端离线或未就绪"})
                    continue
            runnable.append(a)
        return plat_code, plat_name, runnable, skipped, deduped_count

    def refresh_platform_account_stats(self, actor: User, platform: str) -> dict[str, Any]:
        plat_code, plat_name, runnable, skipped, deduped_count = self._select_platform_batch_accounts(actor, platform)
        if not runnable:
            first_reason = skipped[0]["reason"] if skipped else "无可用在线账号"
            raise HTTPException(409, f"{plat_name}当前没有可刷新统计的在线有效账号（已跳过 {len(skipped)} 个：{first_reason}）")
        results: list[dict[str, Any]] = []
        succeeded = 0
        failed = 0
        for a in runnable:
            nick = str(a.get("nickname") or a.get("vendor_uid") or a["id"])
            try:
                r = self.refresh_account_stats(actor, a["id"])
                succeeded += 1
                results.append({"account_id": a["id"], "nickname": nick, "status": "succeeded", "daily_count": r.get("daily_count", 0)})
            except HTTPException as exc:
                failed += 1
                results.append({"account_id": a["id"], "nickname": nick, "status": "failed", "reason": str(exc.detail or "刷新失败")})
            except Exception as exc:
                failed += 1
                results.append({"account_id": a["id"], "nickname": nick, "status": "failed", "reason": str(exc) or "刷新失败"})
        results.extend(skipped)
        parts = [f"成功 {succeeded} 个账号"]
        if skipped:
            parts.append(f"跳过 {len(skipped)} 个（离线/失效/只读）")
        if failed:
            parts.append(f"失败 {failed} 个")
        if deduped_count:
            parts.append(f"已自动去重 {deduped_count} 个重复账号记录")
        return {
            "platform": plat_code,
            "platform_name": plat_name,
            "total_accounts": len(runnable) + len(skipped),
            "deduped_accounts": deduped_count,
            "succeeded_count": succeeded,
            "skipped_count": len(skipped),
            "failed_count": failed,
            "results": results,
            "message": f"{plat_name}账号统计刷新完成：{'，'.join(parts)}",
        }

    def sync_platform_posts(self, actor: User, platform: str) -> dict[str, Any]:
        plat_code, plat_name, runnable, skipped, deduped_count = self._select_platform_batch_accounts(actor, platform)
        if not runnable:
            first_reason = skipped[0]["reason"] if skipped else "无可用在线账号"
            raise HTTPException(409, f"{plat_name}当前没有可同步作品的在线有效账号（已跳过 {len(skipped)} 个：{first_reason}）")
        results: list[dict[str, Any]] = []
        succeeded = 0
        failed = 0
        synced_posts = 0
        for a in runnable:
            nick = str(a.get("nickname") or a.get("vendor_uid") or a["id"])
            try:
                r = self.sync_posts(actor, a["id"])
                cnt = int(r.get("synced") or 0)
                succeeded += 1
                synced_posts += cnt
                results.append({"account_id": a["id"], "nickname": nick, "status": "succeeded", "synced": cnt})
            except HTTPException as exc:
                failed += 1
                results.append({"account_id": a["id"], "nickname": nick, "status": "failed", "reason": str(exc.detail or "同步失败")})
            except Exception as exc:
                failed += 1
                results.append({"account_id": a["id"], "nickname": nick, "status": "failed", "reason": str(exc) or "同步失败"})
        results.extend(skipped)
        parts = [f"成功 {succeeded} 个账号（共同步 {synced_posts} 条作品）"]
        if skipped:
            parts.append(f"跳过 {len(skipped)} 个（离线/失效/只读）")
        if failed:
            parts.append(f"失败 {failed} 个")
        if deduped_count:
            parts.append(f"已自动去重 {deduped_count} 个重复账号记录")
        return {
            "platform": plat_code,
            "platform_name": plat_name,
            "total_accounts": len(runnable) + len(skipped),
            "deduped_accounts": deduped_count,
            "succeeded_count": succeeded,
            "skipped_count": len(skipped),
            "failed_count": failed,
            "synced_posts": synced_posts,
            "results": results,
            "message": f"{plat_name}作品同步完成：{'，'.join(parts)}",
        }

    def list_posts(self, actor: User, ip_id: str = "") -> list[dict[str, Any]]:
        with self.Session() as db:
            if ip_id:
                require_ip(db, actor, ip_id)
            accounts = {a.id: a for a in db.scalars(select(PlatformAccount))}
            nodes = {n.id: n for n in db.scalars(select(ExecutorNode))}
            snaps = {}
            for s in db.scalars(select(MetricSnapshot).where(MetricSnapshot.subject_type == "post").order_by(MetricSnapshot.observed_date.asc())):
                snaps[s.subject_id] = s
            posts = list(db.scalars(select(PublishedPost).order_by(PublishedPost.last_synced_at.desc())))
            out = []
            for p in posts:
                if ip_id and p.ip_id != ip_id:
                    continue
                acc = accounts.get(p.account_id) if p.account_id else None
                node = self._resolve_display_node(acc, nodes, actor=actor) if acc else None
                if self._can_access_post(db, actor, p, acc, node):
                    s = snaps.get(p.id)
                    acc_owner = (acc.owner_user_id or acc.bound_by) if acc else None
                    out.append(
                        {
                            "id": p.id,
                            "platform": p.platform,
                            "platform_name": PLATFORM_CN_MAP.get(p.platform, p.platform),
                            "account_id": p.account_id,
                            "account_nickname": acc.nickname if acc else p.vendor_uid,
                            "ip_id": p.ip_id,
                            "vendor_post_id": p.vendor_post_id,
                            "title": p.title,
                            "url": p.url,
                            "publish_status": p.publish_status,
                            "post_time": p.post_time_utc,
                            "views": s.views if s else None,
                            "likes": s.likes if s else None,
                            "comments": s.comments if s else None,
                            "forwards": s.forwards if s else None,
                            "favorites": s.favorites if s else None,
                            "fans_add": s.fans_add if s else None,
                            "full_view_rate": s.full_view_rate if s else None,
                            "avg_view_sec": s.avg_view_sec if s else None,
                            "can_operate_node": bool(
                                actor.role == "admin"
                                or (acc_owner and acc_owner == actor.id)
                                or (node and node.owner_user_id == actor.id)
                            ),
                        }
                    )
            return out

    def list_account_stats(self, actor: User, ip_id: str = "") -> list[dict[str, Any]]:
        accs = self.list_accounts(actor, ip_id=ip_id)
        acc_ids = [a["id"] for a in accs]
        if not acc_ids:
            return []
        with self.Session() as db:
            latest = {}
            for s in db.scalars(
                select(MetricSnapshot)
                .where(MetricSnapshot.subject_type == "account", MetricSnapshot.subject_id.in_(acc_ids), MetricSnapshot.metric_type == "cumulative")
                .order_by(MetricSnapshot.observed_date.asc())
            ):
                latest[s.subject_id] = s
        for a in accs:
            s = latest.get(a["id"])
            a["stats"] = (
                {
                    "observed_date": s.observed_date,
                    "fans_total": s.fans_total,
                    "likes": s.likes,
                    "favorites": s.favorites,
                }
                if s
                else None
            )
        return accs

    def _require_interaction_write(self, db) -> None:
        ex = self._settings(db).get("executor", {})
        if not bool(ex.get("allow_interaction_write", False)):
            raise HTTPException(403, "当前系统未开启互动外发，请在「系统设置 → 发布执行器」启用后再试")

    def _resolve_accessible_account(self, actor: User, account_id: str, *, write=False) -> tuple[PlatformAccount, ExecutorNode | None]:
        with self.Session() as db:
            acc = db.get(PlatformAccount, account_id)
            if not acc or not acc.active:
                raise HTTPException(404, "平台账号不存在")
            nodes = {n.id: n for n in db.scalars(select(ExecutorNode))}
            node = self._resolve_display_node(acc, nodes, actor=actor)
            if not self._can_access_account(db, actor, acc, node, write=write):
                raise HTTPException(403, "没有此账号的操作权限")
            return acc, node

    @staticmethod
    def _extract_interaction_rows(payload: Any, _depth: int = 0) -> list[dict[str, Any]]:
        if _depth > 3:
            return []
        if isinstance(payload, str):
            txt = payload.strip()
            if txt.startswith(("{", "[")):
                try:
                    return VcatOperationsService._extract_interaction_rows(json.loads(txt), _depth + 1)
                except Exception:
                    return []
            return []
        if isinstance(payload, list):
            out: list[dict[str, Any]] = []
            for x in payload:
                if not isinstance(x, dict):
                    continue
                # Flatten per-account grouped responses like [{"uid": "...", "comments": [...]}]
                nested_found = False
                for sub_key in (
                    "comments", "commentList", "sessions", "sessionList",
                    "conversations", "messages", "messageList", "msgList", "list", "items",
                ):
                    sub = x.get(sub_key)
                    if isinstance(sub, list) and sub and all(isinstance(it, dict) for it in sub):
                        parent_uid = x.get("accountUid") or x.get("uid") or x.get("vendor_uid")
                        parent_nick = x.get("accountNickname") or x.get("nickname") or x.get("accountName")
                        parent_plat = x.get("platform")
                        for it in sub:
                            merged = dict(it)
                            if parent_uid and not merged.get("accountUid"):
                                merged["accountUid"] = parent_uid
                            if parent_nick and not merged.get("accountNickname"):
                                merged["accountNickname"] = parent_nick
                            if parent_plat and not merged.get("platform"):
                                merged["platform"] = parent_plat
                            out.append(merged)
                        nested_found = True
                        break
                if not nested_found:
                    out.append(x)
            return out
        if not isinstance(payload, dict):
            return []
        for key in (
            "list", "items", "comments", "commentList", "comment_list",
            "sessions", "sessionList", "session_list", "conversations", "dialogs", "chats",
            "records", "rows", "messages", "messageList", "msgList", "accounts",
        ):
            val = payload.get(key)
            if isinstance(val, list):
                return VcatOperationsService._extract_interaction_rows(val, _depth + 1)
        for wrap in ("data", "result", "payload"):
            inner = payload.get(wrap)
            if isinstance(inner, (dict, list, str)):
                found = VcatOperationsService._extract_interaction_rows(inner, _depth + 1)
                if found:
                    return found
        return []

    @staticmethod
    def _extract_candidate_uids(raw: dict[str, Any]) -> list[str]:
        """Collect all candidate account UIDs from a comment/session row, preferring explicit accountUid fields over generic uid."""
        cands: list[str] = []
        primary_keys = (
            "accountUid", "account_uid", "accountId", "account_id",
            "ownerUid", "owner_uid", "belongUid", "myUid", "selfUid",
            "platformUid", "platform_uid", "vendor_uid",
        )
        secondary_keys = ("uid", "authorUid", "author_uid")
        for key in primary_keys:
            val = raw.get(key)
            if val is not None and str(val).strip():
                s = str(val).strip()
                if s not in cands:
                    cands.append(s)
        for obj_key in ("account", "accountInfo", "account_info", "owner", "myAccount", "selfAccount"):
            acc_obj = raw.get(obj_key)
            if isinstance(acc_obj, dict):
                for key in ("uid", "accountUid", "account_uid", "vendor_uid", "id"):
                    val = acc_obj.get(key)
                    if val is not None and str(val).strip():
                        s = str(val).strip()
                        if s not in cands:
                            cands.append(s)
        for key in secondary_keys:
            val = raw.get(key)
            if val is not None and str(val).strip():
                s = str(val).strip()
                if s not in cands:
                    cands.append(s)
        return cands

    @staticmethod
    def _parse_interaction_timestamp(val: Any, *, now_bj: datetime | None = None) -> tuple[str, int | None]:
        """Parse heterogeneous platform/VCAT timestamps into Beijing time string and Unix seconds."""
        if val is None or val == "":
            return "", None
        tz_bj = timezone(timedelta(hours=8))
        ref = now_bj or datetime.now(tz_bj)
        if isinstance(val, (int, float)) or (isinstance(val, str) and val.strip().isdigit() and len(val.strip()) in (10, 13)):
            try:
                num = float(val)
                if num > 1e11:
                    num = num / 1000.0
                if num > 1e8:
                    dt = datetime.fromtimestamp(num, tz=tz_bj)
                    return dt.strftime("%Y-%m-%d %H:%M"), int(dt.timestamp())
            except Exception:
                pass
        s = str(val).strip()
        if not s:
            return "", None
        if s == "刚刚":
            return ref.strftime("%Y-%m-%d %H:%M"), int(ref.timestamp())
        m = re.match(r"^(\d+)\s*分钟前$", s)
        if m:
            dt = ref - timedelta(minutes=int(m.group(1)))
            return dt.strftime("%Y-%m-%d %H:%M"), int(dt.timestamp())
        m = re.match(r"^(\d+)\s*小时前$", s)
        if m:
            dt = ref - timedelta(hours=int(m.group(1)))
            return dt.strftime("%Y-%m-%d %H:%M"), int(dt.timestamp())
        m = re.match(r"^(\d+)\s*天前$", s)
        if m:
            dt = ref - timedelta(days=int(m.group(1)))
            return dt.strftime("%Y-%m-%d"), int(dt.replace(hour=23, minute=59, second=59, microsecond=0).timestamp())
        m = re.match(r"^(今天|昨天|前天)(?:\s+(\d{1,2}):(\d{2})(?::(\d{2}))?)?$", s)
        if m:
            day_offset = {"今天": 0, "昨天": 1, "前天": 2}[m.group(1)]
            base = ref - timedelta(days=day_offset)
            if m.group(2) is not None:
                dt = base.replace(hour=int(m.group(2)), minute=int(m.group(3)), second=int(m.group(4) or 0), microsecond=0)
                return dt.strftime("%Y-%m-%d %H:%M"), int(dt.timestamp())
            dt_end = base.replace(hour=23, minute=59, second=59, microsecond=0)
            return base.strftime("%Y-%m-%d"), int(dt_end.timestamp())
        # Full ISO / standard datetime
        if "T" in s:
            try:
                iso_dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
                if iso_dt.tzinfo is None:
                    iso_dt = iso_dt.replace(tzinfo=tz_bj)
                else:
                    iso_dt = iso_dt.astimezone(tz_bj)
                return iso_dt.strftime("%Y-%m-%d %H:%M"), int(iso_dt.timestamp())
            except Exception:
                pass
        m = re.match(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})(?:\s+(\d{1,2}):(\d{2})(?::(\d{2}))?)?$", s)
        if m:
            try:
                y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
                if m.group(4) is not None:
                    dt = datetime(y, mo, d, int(m.group(4)), int(m.group(5)), int(m.group(6) or 0), tzinfo=tz_bj)
                    return dt.strftime("%Y-%m-%d %H:%M"), int(dt.timestamp())
                dt_end = datetime(y, mo, d, 23, 59, 59, tzinfo=tz_bj)
                return f"{y:04d}-{mo:02d}-{d:02d}", int(dt_end.timestamp())
            except ValueError:
                pass
        # Short MM-DD or MM-DD HH:mm (e.g. Xiaovmao Xiaohongshu DM list: "12-10", "11-23")
        m = re.match(r"^(\d{1,2})[-/月](\d{1,2})日?(?:\s+(\d{1,2}):(\d{2})(?::(\d{2}))?)?$", s)
        if m:
            try:
                mo, d = int(m.group(1)), int(m.group(2))
                year = ref.year
                try:
                    probe = datetime(year, mo, d, tzinfo=tz_bj)
                except ValueError:
                    year -= 1
                    probe = datetime(year, mo, d, tzinfo=tz_bj)
                if probe > ref + timedelta(days=2):
                    year -= 1
                if m.group(3) is not None:
                    dt = datetime(year, mo, d, int(m.group(3)), int(m.group(4)), int(m.group(5) or 0), tzinfo=tz_bj)
                    return dt.strftime("%Y-%m-%d %H:%M"), int(dt.timestamp())
                dt_end = datetime(year, mo, d, 23, 59, 59, tzinfo=tz_bj)
                return f"{year:04d}-{mo:02d}-{d:02d}", int(dt_end.timestamp())
            except ValueError:
                pass
        return s, None

    @staticmethod
    def _format_interaction_time(val: Any) -> str:
        formatted, _ = VcatOperationsService._parse_interaction_timestamp(val)
        return formatted

    @staticmethod
    def _within_interaction_period(time_ts: int | None, days: int, *, now_bj: datetime) -> bool:
        if days <= 0 or time_ts is None:
            return True
        if days == 1:
            start_today = now_bj.replace(hour=0, minute=0, second=0, microsecond=0)
            return time_ts >= int(start_today.timestamp())
        cutoff = now_bj - timedelta(days=days)
        return time_ts >= int(cutoff.timestamp())

    @staticmethod
    def _parse_bool_flag(val: Any) -> bool | None:
        if val is None:
            return None
        if isinstance(val, bool):
            return val
        if isinstance(val, (int, float)):
            if val == 1:
                return True
            if val == 0:
                return False
            return None
        s = str(val).strip().lower()
        if s in ("true", "1", "yes", "y", "on"):
            return True
        if s in ("false", "0", "no", "n", "off"):
            return False
        return None

    @staticmethod
    def _extract_session_meta(payload: Any) -> dict[str, Any]:
        """Extract top-level session metadata returned alongside vcat_get_session_messages."""
        if not isinstance(payload, dict):
            return {}
        if isinstance(payload.get("session"), dict):
            return payload["session"]
        for wrap in ("data", "result", "payload"):
            inner = payload.get(wrap)
            if isinstance(inner, dict) and isinstance(inner.get("session"), dict):
                return inner["session"]
        return {}

    @staticmethod
    def _infer_message_direction(
        raw: dict[str, Any],
        *,
        account_uid: str = "",
        account_nickname: str = "",
        peer_uid: str = "",
        peer_nickname: str = "",
        sender_name: str = "",
    ) -> bool:
        """Infer whether a DM message was sent by our own account (True) or by the peer (False)."""
        parse_bool = VcatOperationsService._parse_bool_flag
        # 1. Explicit self-send boolean flags (Xiaovmao uses `fromSelf`)
        for flag_key in (
            "fromSelf", "from_self", "isSelf", "is_self", "fromMe", "from_me",
            "isFromMe", "is_from_me", "isMe", "is_me", "isMine", "is_mine",
            "selfSend", "self_send", "isSend", "is_send", "isSender", "is_sender",
            "sentByMe", "sendBySelf", "isOwner", "is_owner", "isAuthor", "is_author",
            "self", "mine",
        ):
            parsed = parse_bool(raw.get(flag_key))
            if parsed is not None:
                return parsed

        # 2. Explicit inverse peer flags
        for inv_key in (
            "fromPeer", "from_peer", "isPeer", "is_peer", "isOther", "is_other",
            "fromOther", "from_other", "isReceive", "is_receive",
        ):
            parsed = parse_bool(raw.get(inv_key))
            if parsed is not None:
                return not parsed

        # 3. Explicit direction / role / side / senderType tokens
        out_tokens = {
            "out", "outbound", "outgoing", "send", "sent", "self", "me", "mine",
            "owner", "author", "host", "right", "seller", "kf", "assistant",
            "我", "自己", "我方", "发送",
        }
        in_tokens = {
            "in", "inbound", "incoming", "recv", "receive", "received", "peer",
            "other", "user", "fan", "fans", "customer", "buyer", "left",
            "对方", "粉丝", "接收",
        }
        for dir_key in (
            "direction", "dir", "msgDirection", "msg_direction", "side", "align",
            "role", "senderRole", "sender_role", "senderType", "sender_type",
            "fromType", "from_type", "flow",
        ):
            raw_val = raw.get(dir_key)
            if raw_val not in (None, "") and not isinstance(raw_val, (dict, list)):
                tok = str(raw_val).strip().lower()
                if tok in out_tokens:
                    return True
                if tok in in_tokens:
                    return False

        # 4. Sender UID vs account/peer UID
        sender_obj = raw.get("sender") if isinstance(raw.get("sender"), dict) else {}
        from_obj = raw.get("from") if isinstance(raw.get("from"), dict) else {}
        sender_uid = str(
            raw.get("senderUid")
            or raw.get("sender_uid")
            or raw.get("senderId")
            or raw.get("sender_id")
            or raw.get("fromUid")
            or raw.get("from_uid")
            or raw.get("fromId")
            or raw.get("from_id")
            or raw.get("fromUserId")
            or raw.get("from_user_id")
            or sender_obj.get("uid")
            or sender_obj.get("id")
            or sender_obj.get("userId")
            or from_obj.get("uid")
            or from_obj.get("id")
            or from_obj.get("userId")
            or ""
        ).strip()
        acc_uid_clean = (account_uid or "").strip()
        peer_uid_clean = (peer_uid or "").strip()
        if sender_uid:
            if acc_uid_clean and sender_uid == acc_uid_clean:
                return True
            if peer_uid_clean and sender_uid == peer_uid_clean:
                return False

        # 5. Receiver UID vs account/peer UID
        to_obj = raw.get("to") if isinstance(raw.get("to"), dict) else {}
        receiver_uid = str(
            raw.get("toUid")
            or raw.get("to_uid")
            or raw.get("toId")
            or raw.get("to_id")
            or raw.get("toUserId")
            or raw.get("to_user_id")
            or raw.get("receiverUid")
            or raw.get("receiver_uid")
            or raw.get("receiverId")
            or raw.get("receiver_id")
            or to_obj.get("uid")
            or to_obj.get("id")
            or to_obj.get("userId")
            or ""
        ).strip()
        if receiver_uid:
            if acc_uid_clean and receiver_uid == acc_uid_clean:
                return False
            if peer_uid_clean and receiver_uid == peer_uid_clean:
                return True

        # 6. Sender nickname fallback
        s_name = (sender_name or "").strip()
        acc_nick = (account_nickname or "").strip()
        peer_nick = (peer_nickname or "").strip()
        if s_name:
            if acc_nick and s_name == acc_nick and s_name != peer_nick:
                return True
            if peer_nick and s_name == peer_nick:
                return False

        return False

    @staticmethod
    def _format_interaction_content(raw_val: Any, raw_row: dict[str, Any] | None = None) -> tuple[str, str]:
        """Normalize message/comment body whitespace and classify messageType."""
        raw_txt = VcatOperationsService._unwrap_text_field(raw_val)
        lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in raw_txt.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
        clean_txt = "\n".join(ln for ln in lines if ln).strip()

        msg_type = "text"
        if isinstance(raw_row, dict):
            raw_type = str(
                raw_row.get("messageType")
                or raw_row.get("message_type")
                or raw_row.get("msgType")
                or raw_row.get("contentType")
                or raw_row.get("type")
                or ""
            ).strip().lower()
            if raw_type in ("image", "img", "pic", "picture", "photo", "2"):
                msg_type = "image"
            elif raw_type in ("video", "sharevideo", "share_video", "4"):
                msg_type = "video"
            elif raw_type in ("audio", "voice", "3"):
                msg_type = "audio"
            elif raw_type in ("note", "post", "sharenote", "share_note", "feed", "article", "sharefeed", "share_feed"):
                msg_type = "note"
            elif raw_type in ("card", "share", "sharecard", "share_card", "shareuser", "share_user", "link", "product", "goods", "sharegoods", "share_goods", "businesscard"):
                msg_type = "card"
            elif raw_type in ("emoji", "sticker", "emotion", "emoticon"):
                msg_type = "emoji"
            elif raw_type in ("system", "recall", "revoke", "notice", "tips", "tip"):
                msg_type = "system"

        placeholder_map: dict[str, tuple[str, str]] = {
            "[sharevideo消息]": ("[分享视频]", "video"),
            "[video消息]": ("[视频]", "video"),
            "[sharenote消息]": ("[分享笔记]", "note"),
            "[sharefeed消息]": ("[分享笔记]", "note"),
            "[note消息]": ("[笔记]", "note"),
            "[image消息]": ("[图片]", "image"),
            "[img消息]": ("[图片]", "image"),
            "[picture消息]": ("[图片]", "image"),
            "[audio消息]": ("[语音]", "audio"),
            "[voice消息]": ("[语音]", "audio"),
            "[sharecard消息]": ("[分享卡片]", "card"),
            "[sharegoods消息]": ("[分享商品]", "card"),
            "[shareproduct消息]": ("[分享商品]", "card"),
            "[shareuser消息]": ("[分享名片]", "card"),
            "[card消息]": ("[卡片]", "card"),
            "[emoji消息]": ("[表情]", "emoji"),
            "[sticker消息]": ("[表情]", "emoji"),
            "[recall消息]": ("[消息已撤回]", "system"),
            "[revoke消息]": ("[消息已撤回]", "system"),
        }
        lower_clean = clean_txt.lower()
        if lower_clean in placeholder_map:
            human_label, inferred_type = placeholder_map[lower_clean]
            clean_txt = human_label
            if msg_type == "text":
                msg_type = inferred_type

        if msg_type == "text" and clean_txt:
            if clean_txt.startswith(("[笔记]", "[分享笔记]")):
                msg_type = "note"
            elif clean_txt.startswith(("[图片]", "[图像]", "[照片]")):
                msg_type = "image"
            elif clean_txt.startswith(("[视频]", "[分享视频]")):
                msg_type = "video"
            elif clean_txt.startswith("[语音]"):
                msg_type = "audio"
            elif clean_txt.startswith(("[卡片]", "[链接]", "[分享]", "[商品]", "[分享卡片]", "[分享名片]", "[分享商品]")):
                msg_type = "card"
            elif clean_txt.startswith("[消息已撤回]"):
                msg_type = "system"
            elif not clean_txt.endswith("消息]") and re.match(r"^(?:\[[^\[\]\n]{1,12}\]\s*)+$", clean_txt):
                msg_type = "emoji"

        if not clean_txt and msg_type != "text":
            fallback_labels = {
                "image": "[图片]",
                "video": "[视频]",
                "audio": "[语音]",
                "note": "[笔记]",
                "card": "[卡片]",
                "emoji": "[表情]",
                "system": "[系统消息]",
            }
            clean_txt = fallback_labels.get(msg_type, "")
        return clean_txt, msg_type

    @staticmethod
    def _unwrap_text_field(val: Any) -> str:
        if val is None:
            return ""
        if isinstance(val, dict):
            for k in ("text", "content", "msg", "message", "summary", "body", "snippet"):
                if val.get(k) not in (None, ""):
                    return str(val[k]).strip()
            return ""
        return str(val).strip()

    @staticmethod
    def _extract_nested_name(raw: dict[str, Any], flat_keys: tuple[str, ...], obj_keys: tuple[str, ...]) -> str:
        for k in flat_keys:
            val = raw.get(k)
            if val not in (None, "") and not isinstance(val, (dict, list)):
                s = str(val).strip()
                if s:
                    return s
        for ok in obj_keys:
            obj = raw.get(ok)
            if isinstance(obj, dict):
                for nk in ("nickname", "nickName", "name", "userName", "user_name", "displayName"):
                    val = obj.get(nk)
                    if val not in (None, ""):
                        s = str(val).strip()
                        if s:
                            return s
        return ""

    def _interaction_query_targets(
        self,
        actor: User,
        account_id: str | None = None,
    ) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], dict[tuple[str, str], dict[str, Any]], dict[str, list[str]], str | None]:
        """Prepare deduplicated VCAT node->uids batches for comments/messages, skipping official-API WeChat UIDs."""
        all_accs = [
            a for a in self.list_accounts(actor)
            if a.get("can_operate_node") and (a.get("account_status") or "active") != "disabled"
        ]
        if account_id:
            all_accs = [a for a in all_accs if a["id"] == account_id]
        if not all_accs:
            return [], {}, {}, {}, None

        def _is_official_wx_dict(a: dict[str, Any]) -> bool:
            if a.get("platform") != "GongZhongHao":
                return False
            vuid = str(a.get("vendor_uid") or "").strip()
            return a.get("source") in ("user_wechat_settings", "wechat_api") or vuid.startswith(("wx", "wxmp_", "wxpersonal_"))

        # Prefer ready accounts when deduplicating identical vendor_uids across admin/team copies
        ordered = sorted(
            all_accs,
            key=lambda a: (
                0 if a.get("availability_status") == "ready" else 1,
                0 if a.get("owner_user_id") == actor.id else 1,
                str(a.get("id") or ""),
            ),
        )
        fallback_nid = self._owned_operation_node(actor, None)
        uid_to_acc: dict[str, dict[str, Any]] = {}
        nick_to_acc: dict[tuple[str, str], dict[str, Any]] = {}
        by_node: dict[str, list[str]] = {}
        seen_node_uid: set[tuple[str, str]] = set()
        wx_only_notice: str | None = None

        for a in ordered:
            is_wx_api = _is_official_wx_dict(a)
            vuid = str(a.get("vendor_uid") or "").strip()
            nid = a.get("effective_node_id") or fallback_nid
            if is_wx_api:
                if account_id:
                    matched_uid = self._resolve_vcat_wechat_uid(actor, str(a.get("nickname") or ""))
                    if matched_uid and fallback_nid:
                        vuid = matched_uid
                        nid = fallback_nid
                    else:
                        wx_only_notice = (
                            f"公众号「{a.get('nickname') or '未命名'}」通过微信官方 API 接入，暂不支持在此拉取评论与私信；"
                            "如需在本页查看，可在本机执行端登录该公众号，或前往微信公众平台后台查看。"
                        )
                        continue
                else:
                    # Never poison multi-account VCAT batches with WeChat AppIDs (wx...)
                    continue
            if not vuid or not nid:
                continue
            uid_to_acc.setdefault(vuid, a)
            plat_key = str(a.get("platform") or "").strip().lower()
            nick_key = str(a.get("nickname") or "").strip().lower()
            if nick_key:
                nick_to_acc.setdefault((plat_key, nick_key), a)
                nick_to_acc.setdefault(("", nick_key), a)
            if (nid, vuid) not in seen_node_uid:
                seen_node_uid.add((nid, vuid))
                by_node.setdefault(nid, []).append(vuid)
        return ordered, uid_to_acc, nick_to_acc, by_node, wx_only_notice

    def _match_interaction_account(
        self,
        raw: dict[str, Any],
        uids: list[str],
        uid_to_acc: dict[str, dict[str, Any]],
        nick_to_acc: dict[tuple[str, str], dict[str, Any]],
        *,
        scoped_to_single_uid: bool = False,
    ) -> tuple[dict[str, Any] | None, str]:
        cand_uids = self._extract_candidate_uids(raw)
        for cand in cand_uids:
            if cand in uid_to_acc:
                return uid_to_acc[cand], cand
        raw_plat = str(
            raw.get("platform")
            or (raw.get("account") if isinstance(raw.get("account"), dict) else {}).get("platform")
            or (raw.get("accountInfo") if isinstance(raw.get("accountInfo"), dict) else {}).get("platform")
            or ""
        ).strip().lower()
        raw_acc_nick = self._extract_nested_name(
            raw,
            ("accountNickname", "account_nickname", "accountName", "account_name", "myNickname", "ownerNickname", "ownerName"),
            ("account", "accountInfo", "account_info", "owner", "myAccount", "selfAccount"),
        ).lower()
        if raw_acc_nick:
            matched = nick_to_acc.get((raw_plat, raw_acc_nick)) or nick_to_acc.get(("", raw_acc_nick))
            if matched:
                return matched, str(matched.get("vendor_uid") or "")
        # If VCAT was explicitly queried with a single account UID (or raw omitted account UID on a single-account node),
        # trust the scoped account so commenter/peer UIDs or platform display IDs never cause rows to be dropped.
        if len(uids) == 1 and (scoped_to_single_uid or not cand_uids):
            return uid_to_acc.get(uids[0]), uids[0]
        return None, (cand_uids[0] if cand_uids else "")

    def _query_vcat_interaction_list(
        self,
        *,
        actor: User,
        node_id: str,
        account_id: str | None,
        uids: list[str],
        platform_code: str | None = None,
        action_type: str,
        tool_name: str,
        days: int = 0,
        now_bj: datetime | None = None,
        priority: int | None = None,
        ttl_sec: float | None = None,
        single_flight: bool = True,
        page_size: int = 50,
        include_author: bool = False,
        start_date: str | None = None,
        end_date: str | None = None,
        allow_unfiltered_empty_fallback: bool = False,
    ) -> tuple[list[dict[str, Any]], str | None, bool, dict[str, Any]]:
        """Call vcat_list_comments / vcat_list_message_sessions; only fall back on actual MCP errors or cross-device UID mismatch."""
        last_err: str | None = None
        ref_bj = now_bj or datetime.now(timezone(timedelta(hours=8)))
        if start_date and end_date:
            date_args = {"startDate": start_date, "endDate": end_date}
        else:
            end_d = ref_bj.date()
            span_days = 0 if days == 1 else (min(int(days), 89) if days and days > 1 else 89)
            start_d = end_d - timedelta(days=span_days)
            date_args = {"startDate": start_d.isoformat(), "endDate": end_d.isoformat()}
        clamped_page_size = max(1, min(int(page_size or 50), 100))
        extra_args: dict[str, Any] = {}
        if include_author and tool_name == "vcat_list_comments":
            extra_args["includeAuthor"] = True
        attempts: list[tuple[dict[str, Any], bool]] = []
        if uids:
            attempts.append(({"uids": uids[:20], **date_args, **extra_args, "page": 1, "pageSize": clamped_page_size}, len(uids) == 1))
            if len(uids) == 1:
                attempts.append(({"uid": uids[0], **extra_args, "page": 1, "pageSize": clamped_page_size}, True))
        attempts.append(({**date_args, **extra_args, "page": 1, "pageSize": clamped_page_size}, False))

        last_meta: dict[str, Any] = {}
        for idx, (args, is_single_scoped) in enumerate(attempts):
            _, res = self._call_mcp_routed(
                actor=actor,
                node_id=node_id,
                account_id=account_id,
                action_type=action_type,
                tool_name=tool_name,
                arguments=args,
                requires_rate_limit=True,
                priority=priority,
                ttl_sec=ttl_sec,
                single_flight=single_flight,
            )
            if res.ok:
                rows = self._extract_interaction_rows(res.payload)
                payload_keys = list(res.payload.keys())[:12] if isinstance(res.payload, dict) else [type(res.payload).__name__]
                sample_keys = list(rows[0].keys())[:15] if rows and isinstance(rows[0], dict) else []
                last_meta = {
                    "attempt": idx,
                    "args_keys": list(args.keys()),
                    "raw_count": len(rows),
                    "payload_keys": payload_keys,
                    "sample_keys": sample_keys,
                    "date_range": [date_args["startDate"], date_args["endDate"]],
                }
                # Cross-device UID mismatch fallback: when querying a different local node than where the account
                # was originally synced, VCat may assign a different local UID; retry unfiltered once so nickname matching works.
                if (
                    not rows
                    and allow_unfiltered_empty_fallback
                    and ("uids" in args or "uid" in args)
                    and idx < len(attempts) - 1
                ):
                    # Jump directly to the final unfiltered attempt (skip redundant uid= alias when uids=[] already returned empty)
                    if "uids" in args and len(attempts) >= 3 and "uid" in attempts[idx + 1][0]:
                        continue_to_unfiltered = True
                    else:
                        continue_to_unfiltered = False
                    if continue_to_unfiltered:
                        # Skip intermediate uid-only attempt
                        attempts[idx + 1] = attempts[-1]
                        del attempts[idx + 2:]
                    continue
                # Return immediately on valid MCP response (including legitimate empty list []) to avoid wasting 3s quota
                return rows, None, is_single_scoped, last_meta
            last_err = self._clean_vcat_sync_error(res.error_message, f"{tool_name} 调用失败")
            last_meta = {"attempt": idx, "args_keys": list(args.keys()), "error": last_err}
            if res.status in ("TIMEOUT", "NODE_OFFLINE"):
                break
        return [], last_err, False, last_meta

    _POST_META_ALLOWED_DOMAINS = (
        "xiaohongshu.com",
        "xhslink.com",
        "rednote.com",
        "douyin.com",
        "iesdouyin.com",
        "mp.weixin.qq.com",
        "bilibili.com",
        "b23.tv",
        "kuaishou.com",
        "weibo.com",
        "zhihu.com",
    )
    _POST_MATCH_SOURCE_RANK = {
        "direct": 5,
        "message": 4,
        "session": 3,
        "comment": 2,
        "inferred": 1,
        "": 0,
    }
    _POST_URL_META_OK_TTL_SEC = 7 * 86400.0
    _POST_URL_META_ERR_TTL_SEC = 1800.0
    _GENERIC_POST_TITLES = frozenset({
        "招聘信息", "招聘", "测试", "测试内容", "通知", "分享", "视频", "图文", "笔记",
        "日记", "日常", "公告", "求职", "岗位", "工作", "小红书", "rednote", "抖音", "登录",
    })
    _DM_MATCH_STOPWORDS = frozenset({
        "你好", "您好", "谢谢", "感谢", "好的", "可以", "没问题", "没有", "不是", "是的",
        "什么", "怎么", "哪里", "多少", "这个", "那个", "一下", "我们", "你们", "他们",
        "自己", "目前", "现在", "已经", "如果", "接受", "还有", "有没有", "需要", "付费",
        "有偿", "推荐", "岗位", "招聘", "工作", "公司", "人员", "联系", "报名", "面试",
        "合同", "签订", "安排", "三方", "人力", "资源", "人力资源", "咨询", "看看", "等等",
        "其他", "另外", "打扰", "抱歉", "客气", "开始", "聊天", "关注", "相互", "信息",
        "了解", "请问", "年龄", "学历", "经验", "要求", "条件", "薪资", "待遇", "地址",
    })

    @staticmethod
    def _fallback_post_url(platform: str, post_id: str) -> str:
        pid = str(post_id or "").strip()
        if not pid or any(ch.isspace() for ch in pid):
            return ""
        plat = str(platform or "").strip().lower()
        if "xiaohongshu" in plat or "小红书" in plat or plat == "xhs":
            return f"https://www.xiaohongshu.com/explore/{pid}"
        if "douyin" in plat or "抖音" in plat:
            return f"https://www.douyin.com/video/{pid}"
        if "bilibili" in plat or "哔哩哔哩" in plat or plat in ("bili", "b站"):
            return f"https://www.bilibili.com/video/{pid}"
        if "kuaishou" in plat or "快手" in plat:
            return f"https://www.kuaishou.com/short-video/{pid}"
        if "weibo" in plat or "微博" in plat:
            return f"https://weibo.com/detail/{pid}"
        if "zhihu" in plat or "知乎" in plat:
            return f"https://www.zhihu.com/p/{pid}"
        return ""

    @staticmethod
    def _clean_http_url(raw: Any) -> str:
        s = str(raw or "").strip()
        if re.match(r"^https?://\S+$", s, flags=re.IGNORECASE):
            return s
        return ""

    @staticmethod
    def _canonical_post_url_key(url: str) -> str:
        s = str(url or "").strip()
        if not s:
            return ""
        try:
            p = urlparse(s)
            host = (p.hostname or "").lower().removeprefix("www.")
            path = (p.path or "").rstrip("/")
            if not host:
                return ""
            return f"{host}{path}"
        except Exception:
            return ""

    @staticmethod
    def _extract_post_id_from_url(url: str) -> str:
        s = str(url or "").strip()
        if not s:
            return ""
        for pat in (
            r"xiaohongshu\.com/(?:explore|discovery/item)/([a-zA-Z0-9]{12,40})",
            r"rednote\.com/(?:explore|discovery/item)/([a-zA-Z0-9]{12,40})",
            r"douyin\.com/(?:video|note)/([0-9]{10,30})",
            r"bilibili\.com/video/(BV[0-9A-Za-z]{8,16}|av[0-9]+)",
            r"kuaishou\.com/short-video/([a-zA-Z0-9_-]{8,32})",
            r"weibo\.com/(?:detail|\d+)/([a-zA-Z0-9]{8,24})",
            r"zhihu\.com/p/([0-9]{6,20})",
        ):
            m = re.search(pat, s, flags=re.IGNORECASE)
            if m:
                return m.group(1)
        return ""

    @classmethod
    def _is_placeholder_post_title(cls, title: str) -> bool:
        t = str(title or "").strip()
        if not t:
            return True
        if t in ("查看原帖链接", "打开原始帖子", "打开查看"):
            return True
        if re.match(r"^原帖\s+[a-zA-Z0-9_-]{4,}$", t):
            return True
        return False

    @classmethod
    def _is_safe_post_meta_url(cls, url: str) -> bool:
        s = str(url or "").strip()
        if not s or len(s) > 2000 or any(ch in s for ch in ("\r", "\n", "\x00", " ", "\t")):
            return False
        try:
            parsed = urlparse(s)
        except Exception:
            return False
        if parsed.scheme.lower() not in ("http", "https"):
            return False
        if parsed.username or parsed.password:
            return False
        host = (parsed.hostname or "").strip().lower().rstrip(".")
        if not host:
            return False
        if not any(host == d or host.endswith(f".{d}") for d in cls._POST_META_ALLOWED_DOMAINS):
            return False
        try:
            infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme.lower() == "https" else 80), type=socket.SOCK_STREAM)
        except OSError:
            return False
        if not infos:
            return False
        for info in infos:
            addr = info[4][0]
            try:
                ip_obj = ipaddress.ip_address(addr)
            except ValueError:
                return False
            if not ip_obj.is_global:
                return False
        return True

    @classmethod
    def _clean_scraped_post_title(cls, raw_title: str) -> str:
        t = html_lib.unescape(str(raw_title or "")).strip()
        t = re.sub(r"\s+", " ", t)
        t = re.sub(
            r"\s*[-–—_|·]\s*(?:小红书|rednote|抖音|抖音短视频|哔哩哔哩_bilibili|哔哩哔哩|bilibili|知乎|微博|快手|微信公众平台).*$",
            "",
            t,
            flags=re.IGNORECASE,
        ).strip()
        low = t.lower()
        if not t or low in ("小红书", "rednote", "抖音", "登录", "login", "安全验证", "验证码", "404", "页面不存在"):
            return ""
        if "你的生活兴趣社区" in t or "标记我的生活" in t or "小红书_沪icp" in low or "扫码登录" in t:
            return ""
        return t[:160]

    @classmethod
    def _clean_scraped_post_desc(cls, raw_desc: str) -> str:
        d = html_lib.unescape(str(raw_desc or "")).strip()
        d = re.sub(r"\r\n?", "\n", d)
        d = re.sub(r"[ \t]+", " ", d)
        d = re.sub(r"\n{3,}", "\n\n", d).strip()
        if not d:
            return ""
        if any(bad in d for bad in ("小红书，标记我的生活", "你的生活兴趣社区", "扫码登录", "安全验证", "请完成验证")):
            return ""
        return d[:600]

    @classmethod
    def _parse_post_html_meta(cls, html_text: str, final_url: str = "") -> dict[str, str]:
        if final_url:
            fpath = (urlparse(final_url).path or "").lower()
            if any(seg in fpath for seg in ("/login", "/captcha", "/verify", "/404")):
                return {}
        if not html_text:
            return {}

        def _meta_content(names: tuple[str, ...]) -> str:
            for nm in names:
                esc = re.escape(nm)
                m = re.search(
                    rf'<meta[^>]+(?:property|name)\s*=\s*["\']{esc}["\'][^>]+content\s*=\s*["\']([^"\']*)["\']',
                    html_text,
                    flags=re.IGNORECASE,
                )
                if not m:
                    m = re.search(
                        rf'<meta[^>]+content\s*=\s*["\']([^"\']*)["\'][^>]+(?:property|name)\s*=\s*["\']{esc}["\']',
                        html_text,
                        flags=re.IGNORECASE,
                    )
                if m and m.group(1).strip():
                    return m.group(1).strip()
            return ""

        title = cls._clean_scraped_post_title(_meta_content(("og:title", "twitter:title")))
        if not title:
            tm = re.search(r"<title[^>]*>(.*?)</title>", html_text, flags=re.IGNORECASE | re.DOTALL)
            if tm:
                title = cls._clean_scraped_post_title(tm.group(1))

        desc = cls._clean_scraped_post_desc(_meta_content(("og:description", "twitter:description", "description")))
        # Xiaohongshu embeds full line-broken note desc inside window.__INITIAL_STATE__
        if "__INITIAL_STATE__" in html_text:
            m_desc = re.search(r'"desc"\s*:\s*"((?:[^"\\]|\\.)*)"', html_text)
            if m_desc:
                try:
                    decoded = json.loads(f'"{m_desc.group(1)}"')
                except Exception:
                    decoded = m_desc.group(1)
                state_desc = cls._clean_scraped_post_desc(decoded)
                if len(state_desc) > len(desc):
                    desc = state_desc
            if not title:
                m_nt = re.search(r'"note"\s*:\s*\{[^{}]{0,500}"title"\s*:\s*"((?:[^"\\]|\\.)*)"', html_text)
                if m_nt:
                    try:
                        decoded_t = json.loads(f'"{m_nt.group(1)}"')
                    except Exception:
                        decoded_t = m_nt.group(1)
                    title = cls._clean_scraped_post_title(decoded_t)

        if not title and not desc:
            return {}
        out: dict[str, str] = {}
        if title:
            out["postTitle"] = title
        if desc and desc != title:
            out["postExcerpt"] = desc
        if final_url:
            out["postUrl"] = final_url
        return out

    def _fetch_post_url_meta_live(self, url: str) -> dict[str, str]:
        target_url = self._clean_http_url(url)
        if not target_url or not self._is_safe_post_meta_url(target_url):
            return {}
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9",
        }
        cur_url = target_url
        try:
            with httpx.Client(follow_redirects=False, timeout=httpx.Timeout(8.0, connect=4.0), headers=headers) as client:
                for _hop in range(5):
                    if not self._is_safe_post_meta_url(cur_url):
                        return {}
                    with client.stream("GET", cur_url) as resp:
                        if resp.status_code in (301, 302, 303, 307, 308):
                            loc = str(resp.headers.get("location") or "").strip()
                            if not loc:
                                return {}
                            if loc.startswith("/"):
                                p = urlparse(cur_url)
                                loc = f"{p.scheme}://{p.netloc}{loc}"
                            cur_url = loc
                            continue
                        if resp.status_code != 200:
                            return {}
                        chunks: list[bytes] = []
                        total = 0
                        for ch in resp.iter_bytes(16384):
                            chunks.append(ch)
                            total += len(ch)
                            if total >= 520_000:
                                break
                            if total >= 40_000 and b"</head>" in ch.lower():
                                joined_so_far = b"".join(chunks)
                                if b"og:description" in joined_so_far.lower():
                                    break
                        html_text = b"".join(chunks).decode("utf-8", "ignore")
                        return self._parse_post_html_meta(html_text, final_url=str(resp.url))
        except Exception:
            return {}
        return {}

    def _load_post_url_meta_cache(self) -> dict[str, dict[str, Any]]:
        with self._post_url_meta_lock:
            if self._post_url_meta_loaded:
                return dict(self._post_url_meta_mem)
        items: dict[str, dict[str, Any]] = {}
        try:
            with self.Session() as db:
                row = db.get(Record, "ops-post-url-meta-cache")
                if row and isinstance(row.payload, dict) and isinstance(row.payload.get("items"), dict):
                    for k, v in row.payload["items"].items():
                        if isinstance(v, dict):
                            items[str(k)] = dict(v)
        except Exception:
            items = {}
        with self._post_url_meta_lock:
            self._post_url_meta_mem.update(items)
            self._post_url_meta_loaded = True
            return dict(self._post_url_meta_mem)

    def _get_cached_post_url_meta(self, *, post_id: str = "", post_url: str = "") -> dict[str, Any] | None:
        cache = self._load_post_url_meta_cache()
        keys: list[str] = []
        if post_id:
            keys.append(f"id:{post_id}")
        canon = self._canonical_post_url_key(post_url)
        if canon:
            keys.append(f"url:{canon}")
        url_pid = self._extract_post_id_from_url(post_url)
        if url_pid and f"id:{url_pid}" not in keys:
            keys.append(f"id:{url_pid}")
        now_ts = time.time()
        for k in keys:
            entry = cache.get(k)
            if not isinstance(entry, dict):
                continue
            ts = float(entry.get("fetched_ts") or 0.0)
            ttl = self._POST_URL_META_OK_TTL_SEC if entry.get("ok") else self._POST_URL_META_ERR_TTL_SEC
            if ts > 0 and (now_ts - ts) <= ttl:
                return dict(entry)
        return None

    def _save_post_url_meta_cache(
        self,
        *,
        post_id: str = "",
        post_url: str = "",
        meta: dict[str, str],
        ok: bool,
    ) -> None:
        keys: list[str] = []
        eff_pid = str(post_id or self._extract_post_id_from_url(post_url) or "").strip()
        if eff_pid:
            keys.append(f"id:{eff_pid}")
        canon = self._canonical_post_url_key(post_url)
        if canon:
            keys.append(f"url:{canon}")
        if not keys:
            return
        now_ts = time.time()
        rec_val = {
            "postTitle": str(meta.get("postTitle") or "")[:160],
            "postExcerpt": str(meta.get("postExcerpt") or "")[:600],
            "postUrl": self._clean_http_url(meta.get("postUrl") or post_url),
            "ok": bool(ok and (meta.get("postTitle") or meta.get("postExcerpt"))),
            "fetched_ts": now_ts,
        }
        with self._post_url_meta_lock:
            for k in keys:
                self._post_url_meta_mem[k] = dict(rec_val)
            if len(self._post_url_meta_mem) > 600:
                trimmed = sorted(
                    self._post_url_meta_mem.items(),
                    key=lambda kv: float((kv[1] or {}).get("fetched_ts") or 0.0),
                    reverse=True,
                )[:500]
                self._post_url_meta_mem = dict(trimmed)
            snapshot = dict(self._post_url_meta_mem)
        ts_str = now()
        try:
            with self.Session() as db:
                row = db.get(Record, "ops-post-url-meta-cache")
                payload = {"items": snapshot, "updated_at": ts_str}
                if row is None:
                    db.add(Record(id="ops-post-url-meta-cache", kind="ops_post_url_meta_cache", owner_id="system", payload=payload))
                else:
                    row.payload = payload
                    row.updated_at = ts_str
                # Also backfill PublishedPost.desc / title when we found rich copy
                if rec_val["ok"] and (rec_val["postExcerpt"] or rec_val["postTitle"]):
                    q = select(PublishedPost)
                    if eff_pid:
                        q = q.where(PublishedPost.vendor_post_id == eff_pid)
                    elif post_url:
                        q = q.where(PublishedPost.url == post_url)
                    else:
                        q = None
                    if q is not None:
                        for pp in db.scalars(q.limit(5)):
                            if rec_val["postExcerpt"] and not str(pp.desc or "").strip():
                                pp.desc = rec_val["postExcerpt"]
                                pp.updated_at = ts_str
                            if rec_val["postTitle"] and not str(pp.title or "").strip():
                                pp.title = rec_val["postTitle"]
                                pp.updated_at = ts_str
                db.commit()
        except Exception:
            pass

    @staticmethod
    def _extract_first_http_url(text: str) -> str:
        m = re.search(r"https?://[^\s<>\"'）】\]，。；！？]+", str(text or ""), flags=re.IGNORECASE)
        if not m:
            return ""
        return m.group(0).rstrip(".,;:!?，。；！？）)】]")

    @staticmethod
    def _strip_shared_post_prefix(text: str) -> tuple[str, bool]:
        s = str(text or "").strip()
        if not s:
            return "", False
        prefix_re = re.compile(
            r"^(?:\[(?:笔记|分享笔记|视频|分享视频|作品|分享作品|文章|图文|卡片)\]|【(?:笔记|视频|作品|图文)】|(?:作品|笔记|帖子)\s*[:：])\s*"
        )
        m = prefix_re.match(s)
        if not m:
            return s, False
        rest = s[m.end():].strip()
        return rest, True

    @staticmethod
    def _is_stripped_share_card(msg: dict[str, Any]) -> bool:
        if not isinstance(msg, dict):
            return False
        mtype = str(msg.get("type") or msg.get("msgType") or msg.get("msg_type") or msg.get("messageType") or "").strip().lower()
        if mtype in (
            "sharevideo", "sharenote", "sharepost", "sharework", "sharecard", "share_video",
            "share_note", "share_post", "note_card", "video_card", "post_card", "card",
        ):
            return True
        txt = str(msg.get("text") or msg.get("content") or msg.get("message") or "").strip()
        if re.match(r"^\[(?:sharevideo|sharenote|sharepost|sharecard|分享视频|分享笔记|分享作品|分享帖子|作品卡片|笔记卡片)[^\]]*\]$", txt, flags=re.IGNORECASE):
            return True
        return False

    @classmethod
    def _normalize_post_title_key(cls, text: str) -> str:
        rest, _ = cls._strip_shared_post_prefix(text)
        cleaned = re.sub(r"\s+", " ", rest).strip().lower()
        return cleaned

    def _extract_direct_post_info(self, raw: dict[str, Any], *, platform: str = "") -> dict[str, str]:
        nested_objs: list[dict[str, Any]] = []
        for nk in ("post", "note", "work", "video", "article", "sourcePost", "source_post", "sourceNote", "source_note", "feed", "media", "card", "extra", "share"):
            nv = raw.get(nk)
            if isinstance(nv, dict):
                nested_objs.append(nv)

        def pick_str(top_keys: tuple[str, ...], nested_keys: tuple[str, ...]) -> str:
            for k in top_keys:
                val = raw.get(k)
                txt = self._unwrap_text_field(val) if isinstance(val, (dict, list)) else str(val or "").strip()
                if txt:
                    return txt
            for obj in nested_objs:
                for k in nested_keys:
                    val = obj.get(k)
                    txt = self._unwrap_text_field(val) if isinstance(val, (dict, list)) else str(val or "").strip()
                    if txt:
                        return txt
            return ""

        post_id = pick_str(
            ("postId", "post_id", "noteId", "note_id", "workId", "work_id", "awemeId", "aweme_id", "itemId", "item_id", "feedId", "feed_id", "videoId", "video_id", "articleId", "article_id"),
            ("postId", "post_id", "noteId", "note_id", "workId", "awemeId", "itemId", "id"),
        )
        post_title = pick_str(
            ("postTitle", "post_title", "noteTitle", "note_title", "workTitle", "work_title", "videoTitle", "articleTitle", "title"),
            ("title", "postTitle", "noteTitle", "name"),
        )
        post_excerpt = pick_str(
            ("postExcerpt", "post_excerpt", "postDesc", "post_desc", "postContent", "post_content", "noteDesc", "noteContent"),
            ("desc", "description", "content", "summary", "text"),
        )
        post_type = pick_str(
            ("postType", "post_type", "noteType", "note_type"),
            ("postType", "post_type", "type", "mediaType"),
        )
        raw_url = pick_str(
            ("postUrl", "post_url", "noteUrl", "note_url", "workUrl", "work_url", "shareUrl", "share_url", "jumpUrl", "jump_url", "originUrl", "origin_url", "articleUrl", "link", "url"),
            ("url", "postUrl", "noteUrl", "shareUrl", "jumpUrl", "link"),
        )
        post_url = self._clean_http_url(raw_url)
        if not post_id and post_url:
            post_id = self._extract_post_id_from_url(post_url)
        if not post_url and post_id and platform:
            post_url = self._fallback_post_url(platform, post_id)
        return {
            "postId": post_id,
            "postTitle": post_title[:160],
            "postExcerpt": post_excerpt[:600],
            "postUrl": post_url,
            "postType": post_type[:32],
        }

    def _merge_post_info(self, base: dict[str, Any] | None, extra: dict[str, Any] | None, *, platform: str = "") -> dict[str, str]:
        a = base or {}
        b = extra or {}
        post_id = str(a.get("postId") or b.get("postId") or "").strip()
        t_a = str(a.get("postTitle") or "").strip()
        t_b = str(b.get("postTitle") or "").strip()
        if t_a and not self._is_placeholder_post_title(t_a):
            post_title = t_a
        elif t_b and not self._is_placeholder_post_title(t_b):
            post_title = t_b
        else:
            post_title = t_a or t_b
        e_a = str(a.get("postExcerpt") or "").strip()
        e_b = str(b.get("postExcerpt") or "").strip()
        post_excerpt = e_a if len(e_a) >= len(e_b) else e_b
        post_type = str(a.get("postType") or b.get("postType") or "").strip()
        # Prefer URL containing richer query parameters (e.g. xsec_token) over plain synthesized fallback
        url_a = self._clean_http_url(a.get("postUrl"))
        url_b = self._clean_http_url(b.get("postUrl"))
        if url_a and url_b:
            post_url = url_b if ("?" in url_b and "?" not in url_a) else url_a
        else:
            post_url = url_a or url_b
        if not post_id and post_url:
            post_id = self._extract_post_id_from_url(post_url)
        if not post_url and post_id and platform:
            post_url = self._fallback_post_url(platform, post_id)
        if not post_title and post_excerpt:
            post_title = post_excerpt[:80]
        if post_excerpt == post_title:
            post_excerpt = ""
        return {
            "postId": post_id,
            "postTitle": post_title[:160],
            "postExcerpt": post_excerpt[:600],
            "postUrl": post_url,
            "postType": post_type[:32],
        }

    def _build_interaction_post_lookup(
        self,
        actor: User,
        by_node: dict[str, list[str]],
        uid_to_acc: dict[str, dict[str, Any]],
        *,
        needed_post_ids: set[str] | None = None,
        fetch_missing_accounts: bool = False,
    ) -> dict[str, Any]:
        by_uid_id: dict[tuple[str, str], dict[str, str]] = {}
        by_id: dict[str, dict[str, str]] = {}
        by_uid_title: dict[tuple[str, str], dict[str, str]] = {}
        by_title: dict[str, dict[str, str]] = {}
        by_url: dict[str, dict[str, str]] = {}
        by_uid_posts_map: dict[tuple[str, str], dict[str, Any]] = {}
        uids_with_posts: set[str] = set()
        tz_bj = timezone(timedelta(hours=8))
        now_bj = datetime.now(tz_bj)

        # Preload local PublishTarget / Draft copy map so posts published via this system always have full body copy
        draft_copy_by_id: dict[str, tuple[str, str]] = {}
        target_copy_by_id: dict[str, tuple[str, str]] = {}
        target_copy_by_acc_title: dict[tuple[str, str], str] = {}
        all_uids = [u for u in uid_to_acc.keys() if u]
        all_acc_ids = [str(a.get("id") or "") for a in uid_to_acc.values() if a.get("id")]
        acc_id_to_vuid = {str(a.get("id") or ""): str(u) for u, a in uid_to_acc.items() if a.get("id") and u}

        def _hydrate_with_url_meta(entry: dict[str, str], plat: str) -> dict[str, str]:
            merged = self._merge_post_info(entry, None, platform=plat)
            if not merged["postExcerpt"] or self._is_placeholder_post_title(merged["postTitle"]):
                cached_meta = self._get_cached_post_url_meta(
                    post_id=merged["postId"],
                    post_url=merged["postUrl"],
                )
                if cached_meta and cached_meta.get("ok"):
                    merged = self._merge_post_info(merged, cached_meta, platform=plat)
            return merged

        def register_post(entry: dict[str, Any], v_uid: str, plat: str, *, post_time_ts: int | None = None) -> None:
            pid = str(entry.get("postId") or "").strip()
            merged = _hydrate_with_url_meta(entry, plat)
            if not (merged["postId"] or merged["postTitle"] or merged["postUrl"]):
                return
            eff_pid = merged["postId"] or pid
            if v_uid:
                uids_with_posts.add(v_uid)
                p_uniq = eff_pid or self._canonical_post_url_key(merged["postUrl"]) or self._normalize_post_title_key(merged["postTitle"])
                if p_uniq:
                    prev_p = by_uid_posts_map.get((v_uid, p_uniq))
                    if prev_p:
                        comb = self._merge_post_info(prev_p, merged, platform=plat)
                        prev_ts = prev_p.get("postTimeTs")
                        eff_ts = post_time_ts if post_time_ts is not None else prev_ts
                        by_uid_posts_map[(v_uid, p_uniq)] = {**comb, "postTimeTs": eff_ts, "platform": plat}
                    else:
                        by_uid_posts_map[(v_uid, p_uniq)] = {**merged, "postTimeTs": post_time_ts, "platform": plat}
            if eff_pid:
                if v_uid:
                    by_uid_id[(v_uid, eff_pid)] = self._merge_post_info(by_uid_id.get((v_uid, eff_pid)), merged, platform=plat)
                by_id[eff_pid] = self._merge_post_info(by_id.get(eff_pid), merged, platform=plat)
            tkey = self._normalize_post_title_key(merged["postTitle"])
            if len(tkey) >= 2:
                if v_uid:
                    prev_ut = by_uid_title.get((v_uid, tkey))
                    by_uid_title[(v_uid, tkey)] = self._merge_post_info(prev_ut, merged, platform=plat)
                prev_t = by_title.get(tkey)
                by_title[tkey] = self._merge_post_info(prev_t, merged, platform=plat)
            ukey = self._canonical_post_url_key(merged["postUrl"])
            if ukey:
                by_url[ukey] = self._merge_post_info(by_url.get(ukey), merged, platform=plat)

        if all_uids or all_acc_ids:
            try:
                with self.Session() as db:
                    if all_acc_ids:
                        pt_rows = list(
                            db.scalars(
                                select(PublishTarget)
                                .where(PublishTarget.account_id.in_(all_acc_ids))
                                .order_by(PublishTarget.updated_at.desc())
                                .limit(200)
                            )
                        )
                        draft_ids_needed: set[str] = set()
                        for pt in pt_rows:
                            snap = {}
                            try:
                                snap = json.loads(pt.approved_snapshot_json or "{}") if pt.approved_snapshot_json else {}
                            except Exception:
                                snap = {}
                            st = str(snap.get("title") or "").strip()
                            sd = str(snap.get("desc") or "").strip()
                            if st or sd:
                                target_copy_by_id[pt.id] = (st, sd)
                                tk = self._normalize_post_title_key(st)
                                if len(tk) >= 2 and sd:
                                    target_copy_by_acc_title.setdefault((pt.account_id, tk), sd)
                            if pt.draft_id:
                                draft_ids_needed.add(pt.draft_id)
                        if draft_ids_needed:
                            for drow in db.scalars(select(Record).where(Record.id.in_(list(draft_ids_needed)))):
                                if isinstance(drow.payload, dict):
                                    dt = str(drow.payload.get("title") or "").strip()
                                    dd = str(
                                        drow.payload.get("content")
                                        or drow.payload.get("body")
                                        or drow.payload.get("script")
                                        or ""
                                    ).strip()
                                    if dt or dd:
                                        draft_copy_by_id[drow.id] = (dt, dd)

                    q = select(PublishedPost)
                    if all_uids and all_acc_ids:
                        q = q.where((PublishedPost.vendor_uid.in_(all_uids)) | (PublishedPost.account_id.in_(all_acc_ids)))
                    elif all_uids:
                        q = q.where(PublishedPost.vendor_uid.in_(all_uids))
                    else:
                        q = q.where(PublishedPost.account_id.in_(all_acc_ids))
                    rows = list(db.scalars(q.order_by(PublishedPost.post_time_utc.desc(), PublishedPost.last_synced_at.desc()).limit(800)))
                    for p in rows:
                        p_title = str(p.title or "").strip()
                        p_desc = str(p.desc or "").strip()
                        if not p_desc and p.target_id and p.target_id in target_copy_by_id:
                            t_st, t_sd = target_copy_by_id[p.target_id]
                            p_title = p_title or t_st
                            p_desc = t_sd
                        if not p_desc and p.draft_id and p.draft_id in draft_copy_by_id:
                            d_st, d_sd = draft_copy_by_id[p.draft_id]
                            p_title = p_title or d_st
                            p_desc = d_sd
                        if not p_desc and p.account_id and p_title:
                            tk = self._normalize_post_title_key(p_title)
                            p_desc = target_copy_by_acc_title.get((p.account_id, tk), "")
                        _, p_ts = self._parse_interaction_timestamp(p.post_time_utc, now_bj=now_bj)
                        eff_v = str(p.vendor_uid or acc_id_to_vuid.get(str(p.account_id or ""), "") or "")
                        register_post(
                            {
                                "postId": str(p.vendor_post_id or ""),
                                "postTitle": p_title,
                                "postExcerpt": p_desc,
                                "postUrl": self._clean_http_url(p.url),
                                "postType": "",
                            },
                            eff_v,
                            str(p.platform or ""),
                            post_time_ts=p_ts,
                        )
            except Exception:
                pass

        needed = {str(x).strip() for x in (needed_post_ids or set()) if str(x).strip()}
        now_mono = time.monotonic()
        for nid, uids in by_node.items():
            if not uids:
                continue
            cache_key = (nid, tuple(sorted(uids[:20])))
            cached_rows: list[dict[str, Any]] | None = None
            with self._post_lookup_lock:
                hit = self._post_lookup_cache.get(cache_key)
                if hit and hit[0] > now_mono:
                    cached_rows = hit[1]
            if cached_rows is not None:
                for item in cached_rows:
                    register_post(item, item.get("uid") or "", item.get("platform") or "", post_time_ts=item.get("postTimeTs"))
                continue
            has_unresolved_id = any(
                (pid not in by_id) or not by_id[pid].get("postTitle") or ("?" not in by_id[pid].get("postUrl", "") and "xiaohongshu" in str(uid_to_acc.get(uids[0], {}).get("platform") or "").lower())
                for pid in needed
            )
            has_empty_uid = fetch_missing_accounts and (any(u not in uids_with_posts for u in uids) or bool(fetch_missing_accounts))
            if not (has_unresolved_id or has_empty_uid):
                continue
            fetched_rows: list[dict[str, Any]] = []
            ttl = 120.0
            try:
                _, p_res = self._execute_mcp(
                    actor=actor,
                    node_id=nid,
                    account_id=None,
                    action_type="list_posts",
                    tool_name="vcat_list_posts",
                    arguments={"uids": uids[:20], "page": 1, "pageSize": 50},
                    requires_rate_limit=False,
                )
                if p_res.ok:
                    raw_posts = self._extract_interaction_rows(p_res.payload)
                    for rp in raw_posts:
                        if not isinstance(rp, dict):
                            continue
                        pid = str(rp.get("postId") or rp.get("post_id") or rp.get("noteId") or rp.get("id") or "").strip()
                        v_u = str(rp.get("uid") or rp.get("accountUid") or rp.get("vendor_uid") or "").strip()
                        if not v_u and len(uids) == 1:
                            v_u = uids[0]
                        plat = str(rp.get("platform") or (uid_to_acc.get(v_u) or {}).get("platform") or "").strip()
                        _, rp_ts = self._parse_interaction_timestamp(rp.get("postTime") or rp.get("post_time") or rp.get("createTime"), now_bj=now_bj)
                        fetched_rows.append({
                            "uid": v_u,
                            "platform": plat,
                            "postId": pid,
                            "postTitle": str(rp.get("title") or rp.get("postTitle") or "").strip()[:160],
                            "postExcerpt": str(rp.get("desc") or rp.get("description") or "").strip()[:600],
                            "postUrl": self._clean_http_url(rp.get("url") or rp.get("postUrl") or rp.get("shareUrl")),
                            "postType": str(rp.get("postType") or rp.get("type") or "").strip()[:32],
                            "postTimeTs": rp_ts,
                        })
                    if fetched_rows:
                        ttl = 600.0
            except Exception:
                fetched_rows = []
            with self._post_lookup_lock:
                if len(self._post_lookup_cache) > 200:
                    self._post_lookup_cache.clear()
                self._post_lookup_cache[cache_key] = (now_mono + ttl, fetched_rows)
            for item in fetched_rows:
                register_post(item, item.get("uid") or "", item.get("platform") or "", post_time_ts=item.get("postTimeTs"))

        by_uid_posts: dict[str, list[dict[str, Any]]] = {}
        for (v_u, _), pinfo in by_uid_posts_map.items():
            by_uid_posts.setdefault(v_u, []).append(pinfo)
        for v_u in by_uid_posts:
            by_uid_posts[v_u].sort(key=lambda x: (x.get("postTimeTs") is None, -(x.get("postTimeTs") or 0)))

        return {
            "by_uid_id": by_uid_id,
            "by_id": by_id,
            "by_uid_title": by_uid_title,
            "by_title": by_title,
            "by_url": by_url,
            "by_uid_posts": by_uid_posts,
            "uids_with_posts": uids_with_posts,
        }

    def _resolve_interaction_post(
        self,
        lookup: dict[str, Any],
        *,
        v_uid: str = "",
        platform: str = "",
        direct: dict[str, str] | None = None,
        text_hint: str = "",
    ) -> tuple[dict[str, str], str]:
        by_uid_id = lookup.get("by_uid_id") or {}
        by_id = lookup.get("by_id") or {}
        by_uid_title = lookup.get("by_uid_title") or {}
        by_title = lookup.get("by_title") or {}
        by_url = lookup.get("by_url") or {}

        d = direct or {}
        pid = str(d.get("postId") or "").strip()
        if pid:
            found = by_uid_id.get((v_uid, pid)) or by_id.get(pid)
            merged = self._merge_post_info(d, found, platform=platform)
            if not merged["postTitle"]:
                merged["postTitle"] = f"原帖 {pid[:10]}"
            return merged, "direct"

        if d.get("postTitle") or d.get("postUrl"):
            found = None
            ukey = self._canonical_post_url_key(d.get("postUrl") or "")
            if ukey and ukey in by_url:
                found = by_url[ukey]
            if not found:
                url_pid = self._extract_post_id_from_url(d.get("postUrl") or "")
                if url_pid:
                    found = by_uid_id.get((v_uid, url_pid)) or by_id.get(url_pid)
            if not found:
                tkey = self._normalize_post_title_key(d.get("postTitle") or "")
                if len(tkey) >= 2:
                    found = by_uid_title.get((v_uid, tkey)) or by_title.get(tkey)
            return self._merge_post_info(d, found, platform=platform), "direct"

        hint = str(text_hint or "").strip()
        if hint:
            embedded_url = self._extract_first_http_url(hint)
            if embedded_url:
                matched_by_url = None
                ukey = self._canonical_post_url_key(embedded_url)
                if ukey and ukey in by_url:
                    matched_by_url = by_url[ukey]
                if not matched_by_url:
                    url_pid = self._extract_post_id_from_url(embedded_url)
                    if url_pid:
                        matched_by_url = by_uid_id.get((v_uid, url_pid)) or by_id.get(url_pid)
                if not matched_by_url:
                    for candidate_id, candidate_post in by_id.items():
                        if candidate_id and candidate_id in embedded_url:
                            matched_by_url = candidate_post
                            break
                if matched_by_url:
                    return self._merge_post_info({"postUrl": embedded_url}, matched_by_url, platform=platform), "message"
                cached_meta = self._get_cached_post_url_meta(post_url=embedded_url)
                if cached_meta and cached_meta.get("ok"):
                    return self._merge_post_info({"postUrl": embedded_url}, cached_meta, platform=platform), "message"
                return {
                    "postId": self._extract_post_id_from_url(embedded_url),
                    "postTitle": "查看原帖链接",
                    "postExcerpt": "",
                    "postUrl": embedded_url,
                    "postType": "",
                }, "message"

            stripped, has_card_prefix = self._strip_shared_post_prefix(hint)
            tkey = self._normalize_post_title_key(hint)
            if has_card_prefix and len(tkey) >= 2:
                found = by_uid_title.get((v_uid, tkey)) or by_title.get(tkey)
                if found:
                    return self._merge_post_info(found, None, platform=platform), "message"
                # Also try substring match against account's own posts when card title is truncated
                if v_uid:
                    for (ku, kt), pinfo in by_uid_title.items():
                        if ku == v_uid and (tkey in kt or kt in tkey):
                            return self._merge_post_info(pinfo, None, platform=platform), "message"
                return {
                    "postId": "",
                    "postTitle": stripped[:120],
                    "postExcerpt": "",
                    "postUrl": "",
                    "postType": "笔记" if "[笔记]" in hint else ("视频" if "视频" in hint else ""),
                }, "message"
            if not has_card_prefix and len(tkey) >= 4:
                found = by_uid_title.get((v_uid, tkey)) or by_title.get(tkey)
                if found:
                    return self._merge_post_info(found, None, platform=platform), "message"

        return {}, ""

    @classmethod
    def _extract_distinctive_tokens(cls, text: str) -> set[str]:
        s = re.sub(r"https?://\S+", " ", str(text or "").lower())
        tokens: set[str] = set()
        # Capture numeric+unit phrases like 32岁, 5000, 8k, 6k, 30万
        for m in re.finditer(r"\d+(?:\.\d+)?(?:岁|万|千|元|k|w|年|月|天|险|%|％)", s):
            tokens.add(m.group(0))
        # Capture Chinese chunks and generate 2-3 char substrings (skipping stopwords)
        for seg in re.findall(r"[\u4e00-\u9fff]{2,}", s):
            if len(seg) <= 4 and seg not in cls._DM_MATCH_STOPWORDS:
                tokens.add(seg)
            max_n = min(4, len(seg))
            for n in (2, 3):
                if n > max_n:
                    continue
                for i in range(0, len(seg) - n + 1):
                    gram = seg[i:i + n]
                    if gram not in cls._DM_MATCH_STOPWORDS:
                        tokens.add(gram)
        return tokens

    def _infer_post_from_dm_messages(
        self,
        lookup: dict[str, Any],
        *,
        v_uid: str,
        platform: str,
        raw_messages: list[dict[str, Any]],
        now_bj: datetime,
    ) -> dict[str, str] | None:
        """Conservatively match a DM thread (especially one starting with Xiaovcat's stripped [shareVideo消息] card) to the account's own published posts."""
        posts = list((lookup.get("by_uid_posts") or {}).get(v_uid) or [])
        if not posts or not raw_messages:
            return None

        parsed_msgs: list[tuple[int | None, bool, str]] = []
        for idx, m in enumerate(raw_messages):
            if not isinstance(m, dict):
                continue
            is_card = self._is_stripped_share_card(m)
            txt = str(m.get("text") or m.get("content") or m.get("message") or "").strip()
            ts = m.get("timeTs")
            if ts is None:
                _, ts = self._parse_interaction_timestamp(
                    m.get("createTime") or m.get("create_time") or m.get("time") or m.get("sendTime") or m.get("timestamp"),
                    now_bj=now_bj,
                )
            parsed_msgs.append((int(ts) if ts is not None else None, is_card, "" if is_card else txt))

        if not parsed_msgs:
            return None
        card_timestamps = [ts for ts, is_card, _ in parsed_msgs if is_card and ts is not None]
        has_share_card = any(is_card for _, is_card, _ in parsed_msgs)
        all_ts = [ts for ts, _, _ in parsed_msgs if ts is not None]
        first_card_ts = min(card_timestamps) if card_timestamps else None
        first_msg_ts = min(all_ts) if all_ts else None
        latest_msg_ts = max(all_ts) if all_ts else None
        ref_ts = first_card_ts if first_card_ts is not None else first_msg_ts

        non_empty_texts = [t for _, _, t in parsed_msgs if t and not re.match(r"^\[[^\]]+\]$", t)][:12]
        conv_text = " ".join(non_empty_texts).lower()
        if not has_share_card and len(conv_text.strip()) < 4:
            return None
        # Pure follow/like greetings without a share card are never tied to a post
        if not has_share_card and any(g in conv_text for g in ("相互关注", "开始聊天吧", "谢谢你的赞")):
            return None

        conv_tokens = self._extract_distinctive_tokens(conv_text)

        # Build per-post distinctive token sets & document frequency within this account
        post_token_sets: list[set[str]] = []
        doc_freq: dict[str, int] = {}
        for p in posts:
            p_blob = f"{p.get('postTitle') or ''} {p.get('postExcerpt') or ''}"
            toks = self._extract_distinctive_tokens(p_blob)
            post_token_sets.append(toks)
            for tk in toks:
                doc_freq[tk] = doc_freq.get(tk, 0) + 1

        # Determine if there is an unambiguous sole recent post before a stripped share card
        unambiguous_recent_idx: int | None = None
        if has_share_card and first_card_ts is not None:
            before_card = [
                (i, p) for i, p in enumerate(posts)
                if p.get("postTimeTs") is not None and int(p["postTimeTs"]) <= first_card_ts + 3600
            ]
            if before_card:
                before_card.sort(key=lambda pair: int(pair[1]["postTimeTs"]), reverse=True)
                top_i, top_p = before_card[0]
                delta_sec = first_card_ts - int(top_p["postTimeTs"])
                if -3600 <= delta_sec <= 21 * 86400:
                    # Unambiguous if either published within 24h before card, OR no second post within 14d before card
                    other_recent = [
                        p2 for _, p2 in before_card[1:]
                        if (first_card_ts - int(p2["postTimeTs"])) <= 14 * 86400
                        or (int(top_p["postTimeTs"]) - int(p2["postTimeTs"])) <= 7 * 86400
                    ]
                    if not other_recent:
                        unambiguous_recent_idx = top_i

        scored: list[tuple[float, float, int, dict[str, Any]]] = []
        total_posts = max(1, len(posts))
        for idx, p in enumerate(posts):
            p_ts = p.get("postTimeTs")
            # A post published strictly after the entire conversation cannot be the origin
            if latest_msg_ts is not None and p_ts is not None and int(p_ts) > latest_msg_ts + 3600:
                continue
            p_title_raw = str(p.get("postTitle") or "").strip()
            p_title_clean = re.sub(r"[^\u4e00-\u9fffa-zA-Z0-9]+", "", p_title_raw).lower()
            kw_score = 0.0

            # 1) Explicit distinctive title match in conversation
            if len(p_title_clean) >= 3 and p_title_clean not in self._GENERIC_POST_TITLES and p_title_clean in re.sub(r"\s+", "", conv_text):
                kw_score += 5.5
            else:
                # Distinctive 3+ char stem from short titles like "导诊员招聘" -> "导诊员"
                title_chunks = [c for c in re.findall(r"[\u4e00-\u9fff]{3,8}", p_title_raw.lower()) if c not in self._GENERIC_POST_TITLES]
                for tc in title_chunks:
                    stem = re.sub(r"(?:招聘|招人|信息|公告|攻略|指南|分享|避坑)$", "", tc)
                    if len(stem) >= 3 and stem not in self._DM_MATCH_STOPWORDS and doc_freq.get(stem, 0) <= 2 and stem in conv_text:
                        kw_score += 5.0
                        break

            # 2) Distinctive token overlap against post title + body copy
            overlap = conv_tokens & post_token_sets[idx]
            if overlap:
                # Filter out super-common terms appearing in >40% of account posts
                rare_hits = [tk for tk in overlap if doc_freq.get(tk, 99) <= max(2, int(total_posts * 0.4))]
                # Deduplicate overlapping substrings (prefer longer tokens)
                rare_hits.sort(key=len, reverse=True)
                kept_hits: list[str] = []
                for tk in rare_hits:
                    if any(tk in longer for longer in kept_hits):
                        continue
                    kept_hits.append(tk)
                for tk in kept_hits:
                    df = doc_freq.get(tk, 1)
                    if df == 1:
                        kw_score += 3.5 if len(tk) >= 3 else 2.6
                    else:
                        kw_score += 2.2 if len(tk) >= 3 else 1.5

            # 3) Temporal alignment score (only when a stripped share card is present)
            time_score = 0.0
            if has_share_card and first_card_ts is not None and p_ts is not None:
                if int(p_ts) <= first_card_ts + 3600:
                    delta_days = max(0.0, (first_card_ts - int(p_ts)) / 86400.0)
                    if idx == unambiguous_recent_idx:
                        time_score += 3.5
                    elif kw_score >= 2.5 and delta_days <= 30.0:
                        time_score += 1.2
                elif kw_score > 0:
                    # Mentioned AFTER initial share card (e.g. owner recommends another newer post)
                    kw_score *= 0.85

            # Without a share card, require strong lexical evidence (explicit title or >=2 distinctive rare tokens)
            total_score = kw_score + time_score
            if not has_share_card and kw_score < 4.5:
                continue
            if total_score >= 3.2:
                scored.append((total_score, kw_score, -(p_ts or 0), p))

        if not scored:
            return None
        scored.sort(key=lambda x: (-x[0], -x[1], x[2]))
        best_score, best_kw, _, winner = scored[0]
        if len(scored) >= 2:
            second_score = scored[1][0]
            if best_score < second_score * 1.2:
                return None
        if not has_share_card and best_kw < 4.5:
            return None
        return self._merge_post_info(winner, None, platform=platform)

    def _ensure_comment_peer_posts_loaded(self, owner_id: str) -> None:
        if not owner_id:
            return
        with self._post_lookup_lock:
            if owner_id in self._comment_peer_posts_loaded:
                return
            self._comment_peer_posts_loaded.add(owner_id)
        try:
            with self.Session() as db:
                row = db.get(Record, f"ops-comment-peer-posts-{owner_id}")
                if row and isinstance(row.payload, dict) and isinstance(row.payload.get("items"), dict):
                    with self._post_lookup_lock:
                        for ck, val in row.payload["items"].items():
                            if isinstance(val, dict) and "|" in str(ck):
                                v_u, norm = str(ck).split("|", 1)
                                self._comment_peer_post_cache.setdefault((owner_id, v_u, norm), dict(val))
        except Exception:
            pass
        # Also bootstrap from persisted comment view caches so restarts immediately keep commenter->post links
        try:
            views = self._load_view_cache_bucket(owner_id, "comments")
            for entry in views.values():
                if not isinstance(entry, dict):
                    continue
                for cm in (entry.get("items") or []):
                    if not isinstance(cm, dict) or not (cm.get("postTitle") or cm.get("postUrl") or cm.get("postId")):
                        continue
                    v_u = str(cm.get("uid") or cm.get("accountUid") or "").strip()
                    acc_id = str(cm.get("account_id") or "").strip()
                    pinfo = {
                        "postId": str(cm.get("postId") or ""),
                        "postTitle": str(cm.get("postTitle") or ""),
                        "postExcerpt": str(cm.get("postExcerpt") or ""),
                        "postUrl": str(cm.get("postUrl") or ""),
                        "postType": str(cm.get("postType") or ""),
                    }
                    pkeys = [
                        str(cm.get("userId") or cm.get("commenterUid") or "").strip().lower(),
                        str(cm.get("nickname") or cm.get("userName") or "").strip().lower(),
                    ]
                    with self._post_lookup_lock:
                        for pk in pkeys:
                            if not pk:
                                continue
                            if v_u:
                                self._comment_peer_post_cache.setdefault((owner_id, v_u, pk), dict(pinfo))
                            if acc_id:
                                self._comment_peer_post_cache.setdefault((owner_id, f"acc:{acc_id}", pk), dict(pinfo))
        except Exception:
            pass

    def _remember_comment_peer_post(
        self,
        actor_id: str,
        v_uid: str,
        peer_keys: list[str],
        post_info: dict[str, str],
        *,
        account_id: str = "",
        persist: bool = True,
    ) -> None:
        if not (post_info.get("postTitle") or post_info.get("postUrl")):
            return
        self._ensure_comment_peer_posts_loaded(actor_id)
        clean_info = self._merge_post_info(post_info, None)
        changed_keys: list[tuple[str, str]] = []
        with self._post_lookup_lock:
            if len(self._comment_peer_post_cache) > 4000:
                self._comment_peer_post_cache.clear()
                self._comment_peer_posts_loaded.discard(actor_id)
            for pk in peer_keys:
                norm = str(pk or "").strip().lower()
                if not norm:
                    continue
                if v_uid:
                    prev = self._comment_peer_post_cache.get((actor_id, v_uid, norm))
                    merged = self._merge_post_info(clean_info, prev) if prev and prev.get("postId") == clean_info.get("postId") else clean_info
                    if prev != merged:
                        self._comment_peer_post_cache[(actor_id, v_uid, norm)] = dict(merged)
                        changed_keys.append((v_uid, norm))
                if account_id:
                    self._comment_peer_post_cache[(actor_id, f"acc:{account_id}", norm)] = dict(clean_info)
        if not (persist and changed_keys and actor_id):
            return
        rec_id = f"ops-comment-peer-posts-{actor_id}"
        ts = now()
        try:
            with self.Session() as db:
                row = db.get(Record, rec_id)
                items = dict((row.payload or {}).get("items") or {}) if (row and isinstance(row.payload, dict)) else {}
                for vu, norm in changed_keys:
                    items[f"{vu}|{norm}"] = {**clean_info, "updated_at": ts}
                if len(items) > 800:
                    sorted_k = sorted(items.keys(), key=lambda k: str((items[k] or {}).get("updated_at") or ""), reverse=True)[:700]
                    items = {k: items[k] for k in sorted_k}
                payload = {"items": items, "updated_at": ts}
                if row is None:
                    db.add(Record(id=rec_id, kind="ops_comment_peer_posts", owner_id=actor_id, payload=payload))
                else:
                    row.payload = payload
                    row.updated_at = ts
                db.commit()
        except Exception:
            pass

    def _lookup_comment_peer_post(
        self,
        actor_id: str,
        v_uid: str,
        peer_keys: list[str],
        *,
        account_id: str = "",
    ) -> dict[str, str] | None:
        self._ensure_comment_peer_posts_loaded(actor_id)
        with self._post_lookup_lock:
            for pk in peer_keys:
                norm = str(pk or "").strip().lower()
                if not norm:
                    continue
                if v_uid:
                    hit = self._comment_peer_post_cache.get((actor_id, v_uid, norm))
                    if hit:
                        return dict(hit)
                if account_id:
                    hit2 = self._comment_peer_post_cache.get((actor_id, f"acc:{account_id}", norm))
                    if hit2:
                        return dict(hit2)
        return None

    def _ensure_dm_post_links_loaded(self, owner_id: str) -> None:
        if not owner_id:
            return
        with self._post_lookup_lock:
            if owner_id in self._dm_post_links_loaded:
                return
            self._dm_post_links_loaded.add(owner_id)
        try:
            with self.Session() as db:
                row = db.get(Record, f"ops-dm-post-links-{owner_id}")
                if row and isinstance(row.payload, dict) and isinstance(row.payload.get("items"), dict):
                    with self._post_lookup_lock:
                        for ck, val in row.payload["items"].items():
                            if isinstance(val, dict) and ":" in str(ck):
                                acc_id, sid = str(ck).split(":", 1)
                                self._dm_session_post_cache.setdefault((owner_id, acc_id, sid), dict(val))
        except Exception:
            pass

    def _remember_dm_session_post(
        self,
        actor_id: str,
        account_id: str,
        session_id: str,
        post_info: dict[str, Any],
        *,
        source: str = "",
        persist: bool = True,
    ) -> None:
        if not (account_id and session_id and (post_info.get("postTitle") or post_info.get("postUrl"))):
            return
        self._ensure_dm_post_links_loaded(actor_id)
        in_source = str(source or post_info.get("postMatchSource") or "session").strip()
        in_rank = self._POST_MATCH_SOURCE_RANK.get(in_source, 1)
        clean_new = self._merge_post_info(post_info, None)
        with self._post_lookup_lock:
            if len(self._dm_session_post_cache) > 4000:
                self._dm_session_post_cache.clear()
                self._dm_post_links_loaded.discard(actor_id)
            prev = self._dm_session_post_cache.get((actor_id, account_id, session_id))
            if prev:
                prev_source = str(prev.get("postMatchSource") or "session").strip()
                prev_rank = self._POST_MATCH_SOURCE_RANK.get(prev_source, 1)
                if prev_rank > in_rank and (prev.get("postTitle") or prev.get("postUrl")):
                    # Keep higher-confidence match; only upgrade missing excerpt/url if same post
                    same_post = (
                        (prev.get("postId") and prev.get("postId") == clean_new.get("postId"))
                        or (prev.get("postTitle") and prev.get("postTitle") == clean_new.get("postTitle"))
                    )
                    if not same_post:
                        return
                    merged = self._merge_post_info(prev, clean_new)
                    final_entry = {**merged, "postMatchSource": prev_source}
                else:
                    merged = self._merge_post_info(clean_new, prev if (prev.get("postId") == clean_new.get("postId") or not clean_new.get("postId")) else None)
                    final_entry = {**merged, "postMatchSource": in_source}
                if prev == final_entry:
                    return
            else:
                final_entry = {**clean_new, "postMatchSource": in_source}
            self._dm_session_post_cache[(actor_id, account_id, session_id)] = dict(final_entry)
        if not (persist and actor_id):
            return
        rec_id = f"ops-dm-post-links-{actor_id}"
        ts = now()
        try:
            with self.Session() as db:
                row = db.get(Record, rec_id)
                items = dict((row.payload or {}).get("items") or {}) if (row and isinstance(row.payload, dict)) else {}
                items[f"{account_id}:{session_id}"] = {**final_entry, "updated_at": ts}
                if len(items) > 800:
                    sorted_k = sorted(items.keys(), key=lambda k: str((items[k] or {}).get("updated_at") or ""), reverse=True)[:700]
                    items = {k: items[k] for k in sorted_k}
                payload = {"items": items, "updated_at": ts}
                if row is None:
                    db.add(Record(id=rec_id, kind="ops_dm_post_links", owner_id=actor_id, payload=payload))
                else:
                    row.payload = payload
                    row.updated_at = ts
                db.commit()
        except Exception:
            pass

    def _lookup_dm_session_post(self, actor_id: str, account_id: str, session_id: str) -> dict[str, str] | None:
        if not (account_id and session_id):
            return None
        self._ensure_dm_post_links_loaded(actor_id)
        with self._post_lookup_lock:
            hit = self._dm_session_post_cache.get((actor_id, account_id, session_id))
            return dict(hit) if hit else None

    def _rehydrate_post_info(
        self,
        post_info: dict[str, Any],
        lookup: dict[str, Any] | None = None,
        *,
        v_uid: str = "",
        platform: str = "",
    ) -> dict[str, str]:
        """Upgrade a cached post_info with latest title/excerpt/url from post_lookup and ops-post-url-meta-cache."""
        merged = self._merge_post_info(post_info, None, platform=platform)
        if lookup:
            by_uid_id = lookup.get("by_uid_id") or {}
            by_id = lookup.get("by_id") or {}
            by_uid_title = lookup.get("by_uid_title") or {}
            by_title = lookup.get("by_title") or {}
            by_url = lookup.get("by_url") or {}
            extra = None
            pid = merged.get("postId") or ""
            if pid:
                extra = by_uid_id.get((v_uid, pid)) or by_id.get(pid)
            if not extra and merged.get("postUrl"):
                ukey = self._canonical_post_url_key(merged["postUrl"])
                if ukey:
                    extra = by_url.get(ukey)
            if not extra and merged.get("postTitle"):
                tkey = self._normalize_post_title_key(merged["postTitle"])
                if len(tkey) >= 2:
                    extra = by_uid_title.get((v_uid, tkey)) or by_title.get(tkey)
            if extra:
                merged = self._merge_post_info(merged, extra, platform=platform)
        if not merged.get("postExcerpt") or self._is_placeholder_post_title(merged.get("postTitle") or ""):
            cached_meta = self._get_cached_post_url_meta(
                post_id=merged.get("postId") or "",
                post_url=merged.get("postUrl") or "",
            )
            if cached_meta and cached_meta.get("ok"):
                merged = self._merge_post_info(merged, cached_meta, platform=platform)
        return merged

    def _hydrate_cached_interaction_items(
        self,
        owner_id: str,
        items: list[dict[str, Any]],
        *,
        kind: str,
    ) -> list[dict[str, Any]]:
        """Fast (<3ms) hydration for cache_first responses so background post backfill & URL copy conversion surface immediately."""
        if not items:
            return items
        if kind == "dm_sessions":
            self._ensure_dm_post_links_loaded(owner_id)
            self._ensure_comment_peer_posts_loaded(owner_id)
        out: list[dict[str, Any]] = []
        for raw in items:
            if not isinstance(raw, dict):
                continue
            item = dict(raw)
            plat = str(item.get("platform") or "")
            acc_id = str(item.get("account_id") or "")
            v_uid = str(item.get("uid") or item.get("vendor_uid") or "")
            if kind == "dm_sessions":
                sid = str(item.get("sessionId") or "")
                saved = self._lookup_dm_session_post(owner_id, acc_id, sid) if (acc_id and sid) else None
                if saved and (not item.get("postTitle") or not item.get("postExcerpt") or not item.get("postUrl")):
                    merged = self._rehydrate_post_info(
                        self._merge_post_info(item, saved, platform=plat),
                        platform=plat,
                    )
                    item["postId"] = merged["postId"]
                    item["postTitle"] = merged["postTitle"]
                    item["postExcerpt"] = merged["postExcerpt"]
                    item["postUrl"] = merged["postUrl"]
                    item["postType"] = merged["postType"]
                    if not item.get("postMatchSource"):
                        item["postMatchSource"] = str(saved.get("postMatchSource") or "session")
                elif not (item.get("postTitle") or item.get("postUrl")):
                    pkeys = [
                        str(item.get("peerUid") or item.get("toUserId") or "").strip(),
                        str(item.get("peerNickname") or item.get("nickname") or "").strip(),
                    ]
                    cmt_hit = self._lookup_comment_peer_post(owner_id, v_uid, [k for k in pkeys if k], account_id=acc_id)
                    if cmt_hit:
                        merged = self._rehydrate_post_info(cmt_hit, platform=plat)
                        item["postId"] = merged["postId"]
                        item["postTitle"] = merged["postTitle"]
                        item["postExcerpt"] = merged["postExcerpt"]
                        item["postUrl"] = merged["postUrl"]
                        item["postType"] = merged["postType"]
                        item["postMatchSource"] = "comment"
            if (item.get("postUrl") or item.get("postId")) and (
                not item.get("postExcerpt") or self._is_placeholder_post_title(str(item.get("postTitle") or ""))
            ):
                cached_meta = self._get_cached_post_url_meta(
                    post_id=str(item.get("postId") or ""),
                    post_url=str(item.get("postUrl") or ""),
                )
                if cached_meta and cached_meta.get("ok"):
                    merged = self._merge_post_info(item, cached_meta, platform=plat)
                    item["postTitle"] = merged["postTitle"]
                    item["postExcerpt"] = merged["postExcerpt"]
                    if not item.get("postUrl") and merged["postUrl"]:
                        item["postUrl"] = merged["postUrl"]
            out.append(item)
        return out

    def _patch_views_with_enriched_post(
        self,
        owner_id: str,
        *,
        post_id: str = "",
        post_url: str = "",
        enriched: dict[str, str],
    ) -> None:
        if not (enriched.get("postTitle") or enriched.get("postExcerpt")):
            return
        target_canon = self._canonical_post_url_key(post_url or enriched.get("postUrl") or "")
        target_pid = str(post_id or enriched.get("postId") or "").strip()

        def _patch(view_entry: dict[str, Any]) -> bool:
            hit = False
            for item in (view_entry.get("items") or []):
                if not isinstance(item, dict):
                    continue
                ip = str(item.get("postId") or "").strip()
                iu = self._canonical_post_url_key(str(item.get("postUrl") or ""))
                if (target_pid and ip == target_pid) or (target_canon and iu == target_canon):
                    merged = self._merge_post_info(item, enriched, platform=str(item.get("platform") or ""))
                    if merged["postTitle"] != str(item.get("postTitle") or "") or merged["postExcerpt"] != str(item.get("postExcerpt") or ""):
                        item["postTitle"] = merged["postTitle"]
                        item["postExcerpt"] = merged["postExcerpt"]
                        hit = True
            return hit

        self._mutate_interaction_view_caches(owner_id, "comments", _patch)
        self._mutate_interaction_view_caches(owner_id, "dm_sessions", _patch)

    def _schedule_post_copy_enrichment(
        self,
        owner_id: str,
        candidates: list[dict[str, str]],
        *,
        force: bool = False,
    ) -> int:
        """Non-blocking background worker that converts post URLs into full postTitle + postExcerpt and caches them in SQLite."""
        if not candidates:
            return 0
        if not force:
            if os.environ.get("ACQ_DISABLE_BG_POST_ENRICH", "").strip() == "1":
                return 0
            if "PYTEST_CURRENT_TEST" in os.environ:
                return 0
        todo: list[tuple[str, str, str]] = []
        with self._post_url_meta_lock:
            for c in candidates:
                url = self._clean_http_url(c.get("postUrl"))
                pid = str(c.get("postId") or self._extract_post_id_from_url(url) or "").strip()
                if not url:
                    continue
                if c.get("postExcerpt") and not self._is_placeholder_post_title(str(c.get("postTitle") or "")):
                    continue
                if not any((urlparse(url).hostname or "").lower().endswith(d) for d in self._POST_META_ALLOWED_DOMAINS):
                    continue
                dedup_k = f"id:{pid}" if pid else f"url:{self._canonical_post_url_key(url)}"
                if not dedup_k or dedup_k in self._post_copy_enrich_inflight:
                    continue
                # Skip if already recently fetched
                existing = self._post_url_meta_mem.get(dedup_k)
                if existing and not force:
                    ts = float(existing.get("fetched_ts") or 0.0)
                    ttl = self._POST_URL_META_OK_TTL_SEC if existing.get("ok") else self._POST_URL_META_ERR_TTL_SEC
                    if ts > 0 and (time.time() - ts) <= ttl:
                        continue
                self._post_copy_enrich_inflight.add(dedup_k)
                todo.append((dedup_k, pid, url))
                if len(todo) >= 6:
                    break
        if not todo:
            return 0

        def _worker() -> None:
            try:
                for dedup_k, pid, url in todo:
                    try:
                        meta = self._fetch_post_url_meta_live(url)
                        ok = bool(meta.get("postTitle") or meta.get("postExcerpt"))
                        self._save_post_url_meta_cache(post_id=pid, post_url=url, meta=meta, ok=ok)
                        if ok and owner_id:
                            self._patch_views_with_enriched_post(
                                owner_id,
                                post_id=pid,
                                post_url=url,
                                enriched={**meta, "postId": pid},
                            )
                    except Exception:
                        pass
                    finally:
                        with self._post_url_meta_lock:
                            self._post_copy_enrich_inflight.discard(dedup_k)
                    time.sleep(0.2)
            finally:
                with self._post_url_meta_lock:
                    for dedup_k, _, _ in todo:
                        self._post_copy_enrich_inflight.discard(dedup_k)

        threading.Thread(target=_worker, daemon=True, name=f"post-meta-{owner_id[:8]}").start()
        return len(todo)

    def _resolve_post_from_dm_thread(
        self,
        actor_id: str,
        post_lookup: dict[str, Any],
        *,
        account_id: str,
        v_uid: str,
        platform: str,
        session_id: str,
        session_meta: dict[str, Any] | None,
        raw_messages: list[dict[str, Any]],
        peer_keys: list[str],
        now_bj: datetime,
    ) -> tuple[dict[str, str] | None, str]:
        """Resolve original post for a DM thread across all tiers: direct meta -> thread card/URL -> saved session -> comment peer -> share-card/context inference."""
        meta_direct = self._extract_direct_post_info(session_meta or {}, platform=platform)
        if meta_direct.get("postId") or meta_direct.get("postTitle") or meta_direct.get("postUrl"):
            rp, rs = self._resolve_interaction_post(post_lookup, v_uid=v_uid, platform=platform, direct=meta_direct)
            if rp:
                return rp, rs

        # Scan messages newest-first for explicit cards / URLs / direct fields
        for m in reversed(raw_messages):
            if not isinstance(m, dict):
                continue
            md = self._extract_direct_post_info(m, platform=platform)
            mtxt = str(m.get("text") or m.get("content") or m.get("message") or "").strip()
            if md.get("postId") or md.get("postTitle") or md.get("postUrl") or self._extract_first_http_url(mtxt) or self._strip_shared_post_prefix(mtxt)[1]:
                rp, rs = self._resolve_interaction_post(post_lookup, v_uid=v_uid, platform=platform, direct=md, text_hint=mtxt)
                if rp:
                    return rp, rs

        # Saved persistent DM session post link (preserves previously seen [笔记] card even after later replies)
        if account_id and session_id:
            cached_sess = self._lookup_dm_session_post(actor_id, account_id, session_id)
            if cached_sess:
                rehydrated = self._rehydrate_post_info(cached_sess, post_lookup, v_uid=v_uid, platform=platform)
                return rehydrated, str(cached_sess.get("postMatchSource") or "session")

        # Persistent comment peer link (user commented on one of our posts, then sent DM)
        if (v_uid or account_id) and peer_keys:
            cached_cmt = self._lookup_comment_peer_post(actor_id, v_uid, peer_keys, account_id=account_id)
            if cached_cmt:
                rehydrated = self._rehydrate_post_info(cached_cmt, post_lookup, v_uid=v_uid, platform=platform)
                return rehydrated, "comment"

        # Conservative share-card & conversation-context matching against this account's own posts
        inferred = self._infer_post_from_dm_messages(
            post_lookup,
            v_uid=v_uid,
            platform=platform,
            raw_messages=raw_messages,
            now_bj=now_bj,
        )
        if inferred:
            return inferred, "inferred"

        return None, ""

    def _schedule_dm_post_backfill(
        self,
        actor: User,
        targets: list[dict[str, Any]],
        post_lookup: dict[str, Any],
        *,
        force: bool = False,
    ) -> int:
        """Background worker that reads local VCat DM thread cache (refresh=False, zero platform requests) to backfill missing DM original posts."""
        if not targets:
            return 0
        if not force:
            if os.environ.get("ACQ_DISABLE_BG_DM_HEARTBEAT", "").strip() == "1":
                return 0
            if "PYTEST_CURRENT_TEST" in os.environ:
                return 0
        now_mono = time.monotonic()
        due: list[dict[str, Any]] = []
        with self._dm_post_backfill_lock:
            if actor.id in self._dm_post_backfill_inflight:
                return 0
            for t in targets:
                tk = (actor.id, str(t["account_id"]), str(t["session_id"]))
                if not force and now_mono - self._dm_post_backfill_tried.get(tk, 0.0) < 300.0:
                    continue
                due.append(t)
                if len(due) >= 10:
                    break
            if not due:
                return 0
            self._dm_post_backfill_inflight.add(actor.id)
            for t in due:
                self._dm_post_backfill_tried[(actor.id, str(t["account_id"]), str(t["session_id"]))] = now_mono

        actor_snap = User(
            id=actor.id,
            username=actor.username,
            name=actor.name,
            role=actor.role,
            team_id=actor.team_id,
            active=actor.active,
        )
        lookup_snap = copy.deepcopy(post_lookup)

        def _worker() -> None:
            tz_bj = timezone(timedelta(hours=8))
            enrich_candidates: list[dict[str, str]] = []
            try:
                for item in due:
                    try:
                        _, mres = self._call_mcp_routed(
                            actor=actor_snap,
                            node_id=item.get("node_id"),
                            account_id=item["account_id"],
                            action_type="get_session_messages",
                            tool_name="vcat_get_session_messages",
                            arguments={
                                "sessionId": item["session_id"],
                                "uid": item["vendor_uid"],
                                "limit": 20,
                                "refresh": False,
                            },
                            requires_rate_limit=False,
                            priority=85,
                            ttl_sec=15.0,
                            single_flight=True,
                        )
                        if not mres.ok:
                            continue
                        raw_msgs = self._extract_interaction_rows(mres.payload)
                        sess_meta = self._extract_session_meta(mres.payload)
                        rp, rs = self._resolve_post_from_dm_thread(
                            actor_snap.id,
                            lookup_snap,
                            account_id=str(item["account_id"]),
                            v_uid=str(item.get("vendor_uid") or ""),
                            platform=str(item.get("platform") or ""),
                            session_id=str(item["session_id"]),
                            session_meta=sess_meta,
                            raw_messages=raw_msgs,
                            peer_keys=list(item.get("peer_keys") or []),
                            now_bj=datetime.now(tz_bj),
                        )
                        if rp:
                            self._remember_dm_session_post(
                                actor_snap.id,
                                str(item["account_id"]),
                                str(item["session_id"]),
                                rp,
                                source=rs,
                            )
                            if rp.get("postUrl") and not rp.get("postExcerpt"):
                                enrich_candidates.append(rp)

                            def _patch_session_post(view_entry: dict[str, Any], _it=item, _rp=rp, _rs=rs) -> bool:
                                hit = False
                                for row_item in (view_entry.get("items") or []):
                                    if (
                                        isinstance(row_item, dict)
                                        and str(row_item.get("account_id") or "") == str(_it["account_id"])
                                        and str(row_item.get("sessionId") or "") == str(_it["session_id"])
                                        and not (row_item.get("postTitle") and row_item.get("postUrl"))
                                    ):
                                        row_item["postId"] = _rp.get("postId", "")
                                        row_item["postTitle"] = _rp.get("postTitle", "")
                                        row_item["postExcerpt"] = _rp.get("postExcerpt", "")
                                        row_item["postUrl"] = _rp.get("postUrl", "")
                                        row_item["postType"] = _rp.get("postType", "")
                                        row_item["postMatchSource"] = _rs
                                        hit = True
                                return hit

                            self._mutate_interaction_view_caches(actor_snap.id, "dm_sessions", _patch_session_post)
                    except Exception:
                        pass
                    time.sleep(0.08)
                if enrich_candidates:
                    self._schedule_post_copy_enrichment(actor_snap.id, enrich_candidates)
            finally:
                with self._dm_post_backfill_lock:
                    self._dm_post_backfill_inflight.discard(actor_snap.id)

        threading.Thread(target=_worker, daemon=True, name=f"dm-post-{actor.id[:8]}").start()
        return len(due)

    def resolve_interaction_post_copy(
        self,
        actor: User,
        *,
        account_id: str | None = None,
        post_id: str = "",
        post_url: str = "",
        platform: str = "",
        session_id: str = "",
        comment_id: str = "",
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        """On-demand conversion of a post ID / URL into full postTitle + postExcerpt (DB -> Drafts -> URL HTML meta)."""
        eff_pid = str(post_id or self._extract_post_id_from_url(post_url) or "").strip()
        eff_url = self._clean_http_url(post_url)
        eff_plat = str(platform or "").strip()
        if account_id:
            acc, _ = self._resolve_accessible_account(actor, account_id, write=False)
            eff_plat = eff_plat or str(acc.platform or "")
            uid_to_acc = {str(acc.vendor_uid or ""): {"id": acc.id, "platform": eff_plat, "vendor_uid": acc.vendor_uid or ""}}
        else:
            uid_to_acc = {}

        lookup = self._build_interaction_post_lookup(actor, {}, uid_to_acc)
        seed: dict[str, str] = {"postId": eff_pid, "postUrl": eff_url, "postTitle": "", "postExcerpt": "", "postType": ""}
        merged = self._rehydrate_post_info(seed, lookup, platform=eff_plat)
        source = "db" if merged.get("postExcerpt") else ""

        if (not merged.get("postExcerpt") or self._is_placeholder_post_title(merged.get("postTitle") or "") or force_refresh) and merged.get("postUrl"):
            cached = None if force_refresh else self._get_cached_post_url_meta(post_id=merged["postId"], post_url=merged["postUrl"])
            if cached and cached.get("ok"):
                merged = self._merge_post_info(merged, cached, platform=eff_plat)
                source = "cache"
            elif self._is_safe_post_meta_url(merged["postUrl"]):
                live_meta = self._fetch_post_url_meta_live(merged["postUrl"])
                ok = bool(live_meta.get("postTitle") or live_meta.get("postExcerpt"))
                self._save_post_url_meta_cache(post_id=merged["postId"], post_url=merged["postUrl"], meta=live_meta, ok=ok)
                if ok:
                    merged = self._merge_post_info(merged, live_meta, platform=eff_plat)
                    source = "url_converted"

        enriched = bool(merged.get("postExcerpt") or (merged.get("postTitle") and not self._is_placeholder_post_title(merged["postTitle"])))
        if enriched:
            self._patch_views_with_enriched_post(
                actor.id,
                post_id=merged.get("postId") or eff_pid,
                post_url=merged.get("postUrl") or eff_url,
                enriched=merged,
            )
            if account_id and session_id:
                self._remember_dm_session_post(actor.id, account_id, session_id, merged, source="session")
        return {
            "ok": True,
            "enriched": enriched,
            "source": source or ("fallback" if enriched else "unavailable"),
            "post": merged,
            "comment_id": comment_id,
            "session_id": session_id,
        }

    # ---------- Demand-Driven View-Scoped Interaction Cache (LRU <= 20 views/user) ----------

    _VIEW_CACHE_MAX_ENTRIES = 20
    _VIEW_CACHE_FRESH_SEC = 30.0
    _VIEW_CACHE_MAX_REUSE_SEC = 600.0
    _EMPTY_VIEW_CACHE_MAX_REUSE_SEC = 10.0
    _DM_UNREAD_ZERO_SKIP_SEC = 45.0
    _DM_THREAD_CACHE_TTL_SEC = 20.0

    def _fallback_home_nodes_for_accounts(
        self,
        actor: User,
        ordered_accs: list[dict[str, Any]],
        primary_by_node: dict[str, list[str]],
    ) -> tuple[dict[str, list[str]], set[str]]:
        """Find online home nodes (acc.node_id) that differ from primary effective_node_id, and nodes with cross-device UIDs."""
        alt_by_node: dict[str, list[str]] = {}
        cross_device_nodes: set[str] = set()
        candidate_home_ids: set[str] = set()
        for a in ordered_accs:
            home_nid = str(a.get("node_id") or "").strip()
            eff_nid = str(a.get("effective_node_id") or "").strip()
            if home_nid and eff_nid and home_nid != eff_nid:
                cross_device_nodes.add(eff_nid)
                candidate_home_ids.add(home_nid)
        if not candidate_home_ids:
            return alt_by_node, cross_device_nodes
        ready_home_ids: set[str] = set()
        try:
            with self.Session() as db:
                for nid in candidate_home_ids:
                    node = db.get(ExecutorNode, nid)
                    if (
                        node
                        and node.status != "revoked"
                        and self.router.is_node_ready(node)
                        and (actor.role == "admin" or node.owner_user_id == actor.id)
                    ):
                        ready_home_ids.add(nid)
        except Exception:
            ready_home_ids = set()
        seen: set[tuple[str, str]] = set()
        for a in ordered_accs:
            home_nid = str(a.get("node_id") or "").strip()
            vuid = str(a.get("vendor_uid") or "").strip()
            if not (home_nid and vuid and home_nid in ready_home_ids):
                continue
            if vuid in primary_by_node.get(home_nid, []):
                continue
            if (home_nid, vuid) not in seen:
                seen.add((home_nid, vuid))
                alt_by_node.setdefault(home_nid, []).append(vuid)
        return alt_by_node, cross_device_nodes

    def _find_cross_node_view_cache(
        self,
        actor: User,
        kind: str,
        ordered_accs: list[dict[str, Any]],
        *,
        account_id: str | None,
        days_clamped: int,
        now_bj: datetime,
    ) -> tuple[list[dict[str, Any]], str, float] | None:
        """Fallback to non-empty cached interactions synced on another device for the exact same authorized accounts."""
        allowed_acc_ids = {str(a.get("id") or "") for a in ordered_accs if a.get("id")}
        if account_id:
            allowed_acc_ids &= {str(account_id)}
        if not allowed_acc_ids:
            return None
        owner_ids = [actor.id]
        for a in ordered_accs:
            oid = str(a.get("owner_user_id") or "").strip()
            if oid and oid not in owner_ids:
                owner_ids.append(oid)
        best: tuple[float, list[dict[str, Any]], str] | None = None
        for oid in owner_ids:
            views = self._load_view_cache_bucket(oid, kind)
            for entry in views.values():
                if not isinstance(entry, dict):
                    continue
                raw_items = entry.get("items") or []
                if not raw_items:
                    continue
                matched = [
                    copy.deepcopy(it)
                    for it in raw_items
                    if isinstance(it, dict)
                    and str(it.get("account_id") or "") in allowed_acc_ids
                    and self._within_interaction_period(it.get("timeTs"), days_clamped, now_bj=now_bj)
                ]
                if not matched:
                    continue
                cts = float(entry.get("cached_ts") or 0.0)
                if best is None or cts > best[0]:
                    best = (cts, matched, str(entry.get("fetched_at") or now_bj.strftime("%Y-%m-%d %H:%M:%S")))
        if best is None:
            return None
        age = max(0.0, time.time() - best[0]) if best[0] > 0 else 0.0
        return best[1], best[2], age

    @staticmethod
    def _interaction_view_key(by_node: dict[str, list[str]], account_id: str | None, days: int) -> str:
        nodes_sig = ",".join(sorted(by_node.keys()))
        return f"{nodes_sig}|{account_id or 'all'}|{int(days)}"

    @staticmethod
    def _unread_signature_from_sessions(sessions: list[dict[str, Any]]) -> str:
        pairs = sorted(
            (str(s.get("sessionId") or ""), int(s.get("unreadCount") or 0))
            for s in sessions
            if isinstance(s, dict) and int(s.get("unreadCount") or 0) > 0 and s.get("sessionId")
        )
        return json.dumps(pairs, ensure_ascii=False)

    @staticmethod
    def _unread_signature_from_raw_rows(rows: list[dict[str, Any]]) -> str:
        pairs: list[tuple[str, int]] = []
        for raw in rows:
            if not isinstance(raw, dict):
                continue
            sid = str(
                raw.get("sessionId")
                or raw.get("session_id")
                or raw.get("conversationId")
                or raw.get("dialogId")
                or raw.get("chatId")
                or raw.get("id")
                or ""
            )
            val = raw.get("unreadCount")
            if val is None:
                for uk in ("unread_count", "unread", "unreadNum", "unReadCount"):
                    if raw.get(uk) is not None:
                        val = raw[uk]
                        break
            try:
                cnt = max(0, int(val or 0))
            except (TypeError, ValueError):
                cnt = 0
            if sid and cnt > 0:
                pairs.append((sid, cnt))
        pairs.sort()
        return json.dumps(pairs, ensure_ascii=False)

    def _load_view_cache_bucket(self, owner_id: str, kind: str) -> dict[str, dict[str, Any]]:
        mem_k = (owner_id, kind)
        with self._view_cache_lock:
            cached = self._view_cache_mem.get(mem_k)
            if cached is not None:
                return copy.deepcopy(cached)
        rec_id = f"ops-view-cache-{kind}-{owner_id}"
        views: dict[str, dict[str, Any]] = {}
        try:
            with self.Session() as db:
                row = db.get(Record, rec_id)
                if row and isinstance(row.payload, dict) and isinstance(row.payload.get("views"), dict):
                    views = copy.deepcopy(row.payload["views"])
        except Exception:
            views = {}
        with self._view_cache_lock:
            self._view_cache_mem[mem_k] = copy.deepcopy(views)
        return views

    def _get_interaction_view_cache(self, owner_id: str, kind: str, view_key: str) -> dict[str, Any] | None:
        views = self._load_view_cache_bucket(owner_id, kind)
        hit = views.get(view_key)
        return copy.deepcopy(hit) if isinstance(hit, dict) else None

    def _save_interaction_view_cache(
        self,
        owner_id: str,
        kind: str,
        view_key: str,
        entry: dict[str, Any],
    ) -> None:
        views = self._load_view_cache_bucket(owner_id, kind)
        entry_copy = copy.deepcopy(entry)
        entry_copy["cached_ts"] = float(entry_copy.get("cached_ts") or time.time())
        views[view_key] = entry_copy
        if len(views) > self._VIEW_CACHE_MAX_ENTRIES:
            ordered = sorted(
                views.items(),
                key=lambda kv: float((kv[1] or {}).get("cached_ts") or 0.0),
                reverse=True,
            )[: self._VIEW_CACHE_MAX_ENTRIES]
            views = dict(ordered)
        mem_k = (owner_id, kind)
        with self._view_cache_lock:
            self._view_cache_mem[mem_k] = copy.deepcopy(views)
        rec_id = f"ops-view-cache-{kind}-{owner_id}"
        ts = now()
        try:
            with self.Session() as db:
                row = db.get(Record, rec_id)
                payload = {"views": views, "updated_at": ts}
                if row is None:
                    db.add(Record(id=rec_id, kind=f"ops_view_cache_{kind}", owner_id=owner_id, payload=payload))
                else:
                    row.payload = payload
                    row.updated_at = ts
                db.commit()
        except Exception:
            pass

    def _mutate_interaction_view_caches(
        self,
        owner_id: str,
        kind: str,
        mutator: Callable[[dict[str, Any]], bool],
    ) -> None:
        views = self._load_view_cache_bucket(owner_id, kind)
        if not views:
            return
        changed = False
        for entry in views.values():
            if isinstance(entry, dict) and mutator(entry):
                changed = True
        if not changed:
            return
        mem_k = (owner_id, kind)
        with self._view_cache_lock:
            self._view_cache_mem[mem_k] = copy.deepcopy(views)
        rec_id = f"ops-view-cache-{kind}-{owner_id}"
        ts = now()
        try:
            with self.Session() as db:
                row = db.get(Record, rec_id)
                payload = {"views": views, "updated_at": ts}
                if row is None:
                    db.add(Record(id=rec_id, kind=f"ops_view_cache_{kind}", owner_id=owner_id, payload=payload))
                else:
                    row.payload = payload
                    row.updated_at = ts
                db.commit()
        except Exception:
            pass

    def list_comments(
        self,
        actor: User,
        account_id: str | None = None,
        *,
        days: int = 0,
        status: str = "all",
        mode: str = "live",
        limit: int | None = None,
        include_author: bool = False,
        priority_override: int | None = None,
    ) -> dict[str, Any]:
        days_clamped = max(0, min(int(days or 0), 365))
        effective_limit = max(1, min(int(limit), 100)) if limit is not None else None
        status_norm = (status or "all").strip().lower()
        if status_norm not in ("all", "unreplied", "replied"):
            status_norm = "all"
        mode_norm = (mode or "live").strip().lower()
        if mode_norm not in ("cache_first", "live", "incremental"):
            mode_norm = "live"
        tz_bj = timezone(timedelta(hours=8))
        now_bj = datetime.now(tz_bj)
        with self.Session() as db:
            allow_write = bool(self._settings(db).get("executor", {}).get("allow_interaction_write", False))
        ordered_accs, uid_to_acc, nick_to_acc, by_node, wx_notice = self._interaction_query_targets(actor, account_id=account_id)
        if not by_node:
            out: dict[str, Any] = {
                "list": [],
                "total": 0,
                "period_days": days_clamped,
                "status": status_norm,
                "summary_counts": {"total": 0, "unreplied": 0, "replied": 0},
                "fetched_at": now_bj.strftime("%Y-%m-%d %H:%M:%S"),
                "allow_interaction_write": allow_write,
                "from_cache": False,
                "stale": False,
            }
            if effective_limit is not None:
                out["limit"] = effective_limit
            if wx_notice:
                out["notice"] = wx_notice
            return out

        def _build_comment_response(
            all_rows: list[dict[str, Any]],
            *,
            fetched_at: str,
            from_cache: bool,
            stale: bool = False,
            cache_age_sec: float | None = None,
            diag_list: list[dict[str, Any]] | None = None,
            notice_text: str = "",
        ) -> dict[str, Any]:
            annotated_all = self._apply_comment_read_state(actor.id, all_rows)
            if not account_id:
                self._save_comment_unread_snapshot(actor.id, annotated_all, account_id=None)
            elif not from_cache:
                self._save_comment_unread_snapshot(actor.id, annotated_all, account_id=account_id)
            sorted_all = sorted(annotated_all, key=lambda x: (x.get("timeTs") is None, -(x.get("timeTs") or 0)))
            if effective_limit is not None:
                sorted_all = sorted_all[:effective_limit]
            summary_counts = {
                "total": len(sorted_all),
                "unreplied": sum(1 for x in sorted_all if not x.get("replied")),
                "replied": sum(1 for x in sorted_all if x.get("replied")),
                "unread": sum(1 for x in sorted_all if x.get("isUnread")),
            }
            if status_norm == "unreplied":
                filtered = [x for x in sorted_all if not x.get("replied")]
            elif status_norm == "replied":
                filtered = [x for x in sorted_all if x.get("replied")]
            elif status_norm == "unread":
                filtered = [x for x in sorted_all if x.get("isUnread")]
            else:
                filtered = list(sorted_all)
            res_obj: dict[str, Any] = {
                "list": filtered,
                "total": len(filtered),
                "unread_total": summary_counts["unread"],
                "period_days": days_clamped,
                "status": status_norm,
                "summary_counts": summary_counts,
                "fetched_at": fetched_at,
                "allow_interaction_write": allow_write,
                "from_cache": from_cache,
                "stale": stale,
                "meta": diag_list or [],
            }
            if effective_limit is not None:
                res_obj["limit"] = effective_limit
            if cache_age_sec is not None:
                res_obj["cache_age_sec"] = round(max(0.0, cache_age_sec), 1)
            if notice_text:
                res_obj["notice"] = notice_text
            return res_obj

        view_key = self._interaction_view_key(by_node, account_id, days_clamped)
        cached_entry = self._get_interaction_view_cache(actor.id, "comments", view_key)
        now_ts = time.time()
        cache_age = (now_ts - float(cached_entry.get("cached_ts") or 0.0)) if cached_entry else None
        cached_items = list(cached_entry.get("items") or []) if cached_entry else []
        cache_ttl = self._VIEW_CACHE_MAX_REUSE_SEC if cached_items else self._EMPTY_VIEW_CACHE_MAX_REUSE_SEC

        if (
            mode_norm == "cache_first"
            and not include_author
            and cached_entry is not None
            and cache_age is not None
            and cache_age <= cache_ttl
        ):
            hydrated_comments = self._hydrate_cached_interaction_items(actor.id, cached_items, kind="comments")
            self._schedule_post_copy_enrichment(actor.id, hydrated_comments)
            return _build_comment_response(
                hydrated_comments,
                fetched_at=str(cached_entry.get("fetched_at") or now_bj.strftime("%Y-%m-%d %H:%M:%S")),
                from_cache=True,
                stale=False,
                cache_age_sec=cache_age,
            )

        # Incremental comment heartbeat only fetches last 3 days and merges into cached view
        is_incremental_merge = bool(
            mode_norm == "incremental"
            and cached_entry is not None
            and (days_clamped == 0 or days_clamped > 3)
        )
        fetch_days = 3 if is_incremental_merge else days_clamped
        call_priority = priority_override if priority_override is not None else (80 if mode_norm == "incremental" else 30)
        call_ttl = 15.0 if mode_norm == "incremental" else 25.0
        query_page_size = effective_limit if effective_limit is not None else 50

        in_period: list[dict[str, Any]] = []
        pending_enrich: list[tuple[dict[str, Any], str, str, dict[str, str], list[str]]] = []
        needed_post_ids: set[str] = set()
        errors: list[str] = []
        seen_ids: set[str] = set()
        diag: list[dict[str, Any]] = []
        alt_by_node, cross_device_nodes = self._fallback_home_nodes_for_accounts(actor, ordered_accs, by_node)

        def _collect_comments_from_nodes(node_batches: dict[str, list[str]], *, allow_unfiltered: bool) -> None:
            for nid, uids in node_batches.items():
                single_plat = str(uid_to_acc[uids[0]].get("platform") or "") if len(uids) == 1 and uids[0] in uid_to_acc else None
                rows, err, scoped_single, meta = self._query_vcat_interaction_list(
                    actor=actor,
                    node_id=nid,
                    account_id=account_id,
                    uids=uids,
                    platform_code=single_plat,
                    action_type="list_comments",
                    tool_name="vcat_list_comments",
                    days=fetch_days,
                    now_bj=now_bj,
                    priority=call_priority,
                    ttl_sec=call_ttl,
                    single_flight=True,
                    page_size=query_page_size,
                    include_author=include_author,
                    allow_unfiltered_empty_fallback=allow_unfiltered and (nid in cross_device_nodes),
                )
                diag.append(meta)
                if err:
                    errors.append(err)
                for raw in rows:
                    acc_info, v_uid = self._match_interaction_account(
                        raw, uids, uid_to_acc, nick_to_acc, scoped_to_single_uid=scoped_single,
                    )
                    if account_id and (not acc_info or acc_info["id"] != account_id):
                        continue
                    if not acc_info:
                        if actor.role != "admin" or account_id:
                            continue
                    elif not scoped_single and v_uid and v_uid not in uids and acc_info.get("vendor_uid") not in uids:
                        continue
                    cid = str(raw.get("commentId") or raw.get("comment_id") or raw.get("cid") or raw.get("id") or "")
                    dedup_k = f"{acc_info['id'] if acc_info else ''}:{cid}" if cid else ""
                    if dedup_k and dedup_k in seen_ids:
                        continue
                    if dedup_k:
                        seen_ids.add(dedup_k)
                    content_txt, msg_type = self._format_interaction_content(
                        raw.get("content") or raw.get("text") or raw.get("comment") or raw.get("commentText") or raw.get("comment_content") or raw.get("body"),
                        raw,
                    )
                    commenter_nick = self._extract_nested_name(
                        raw,
                        ("nickname", "nickName", "userName", "user_name", "commenterName", "fromNickname", "fromUserName", "authorName"),
                        ("user", "commenter", "from", "fromUser", "author"),
                    )
                    commenter_uid = str(
                        raw.get("userId")
                        or raw.get("user_id")
                        or raw.get("commenterUid")
                        or raw.get("fromUserId")
                        or (raw.get("user") if isinstance(raw.get("user"), dict) else {}).get("uid")
                        or (raw.get("user") if isinstance(raw.get("user"), dict) else {}).get("id")
                        or ""
                    ).strip()
                    replied_flag = None
                    for rk in ("replied", "isReplied", "is_replied", "hasAuthorReply", "has_author_reply"):
                        if raw.get(rk) is not None:
                            replied_flag = raw.get(rk)
                            break
                    if replied_flag is None:
                        r_stat = str(raw.get("replyStatus") or raw.get("status") or "").strip().lower()
                        replied_flag = r_stat in ("1", "replied", "done", "true") or int(raw.get("replyCount") or raw.get("reply_count") or 0) > 0
                    c_time, c_ts = self._parse_interaction_timestamp(
                        raw.get("createTime") or raw.get("create_time") or raw.get("commentTime") or raw.get("comment_time") or raw.get("time") or raw.get("createdAt") or raw.get("timestamp"),
                        now_bj=now_bj,
                    )
                    if not self._within_interaction_period(c_ts, days_clamped, now_bj=now_bj):
                        continue
                    plat_val = str((acc_info.get("platform") if acc_info else None) or raw.get("platform") or "")
                    direct_post = self._extract_direct_post_info(raw, platform=plat_val)
                    if direct_post.get("postId"):
                        needed_post_ids.add(direct_post["postId"])
                    try:
                        like_raw = raw.get("likeCount")
                        if like_raw is None:
                            for lk in ("like_count", "likes", "like", "diggCount"):
                                if raw.get(lk) is not None:
                                    like_raw = raw[lk]
                                    break
                        like_count = int(like_raw or 0)
                    except (TypeError, ValueError):
                        like_count = 0
                    raw_acc_str = raw.get("account") if isinstance(raw.get("account"), str) else ""
                    eff_vuid = str((acc_info.get("vendor_uid") if acc_info else None) or v_uid or "")
                    is_author_flag = bool(
                        self._parse_bool_flag(raw.get("isAuthor"))
                        or self._parse_bool_flag(raw.get("is_author"))
                        or self._parse_bool_flag(raw.get("fromAuthor"))
                        or self._parse_bool_flag(raw.get("selfComment"))
                    )
                    entry = {
                        **raw,
                        "commentId": cid or raw.get("commentId"),
                        "content": content_txt,
                        "messageType": msg_type,
                        "nickname": commenter_nick,
                        "replied": bool(replied_flag),
                        "isAuthor": is_author_flag,
                        "likeCount": like_count,
                        "createTime": c_time,
                        "timeTs": c_ts,
                        "postId": direct_post.get("postId", ""),
                        "postTitle": direct_post.get("postTitle", ""),
                        "postExcerpt": direct_post.get("postExcerpt", ""),
                        "postUrl": direct_post.get("postUrl", ""),
                        "postType": direct_post.get("postType", ""),
                        "account_id": acc_info["id"] if acc_info else None,
                        "account_nickname": (acc_info.get("nickname") if acc_info else None) or raw.get("accountNickname") or raw.get("accountName") or raw_acc_str or "",
                        "platform": plat_val,
                        "platform_name": (acc_info.get("platform_name") if acc_info else None) or PLATFORM_CN_MAP.get(plat_val, plat_val),
                    }
                    in_period.append(entry)
                    peer_keys = [k for k in (commenter_uid, commenter_nick) if k]
                    pending_enrich.append((entry, eff_vuid, plat_val, direct_post, peer_keys))

        _collect_comments_from_nodes(by_node, allow_unfiltered=True)
        if not in_period and alt_by_node:
            _collect_comments_from_nodes(alt_by_node, allow_unfiltered=False)

        if pending_enrich:
            post_lookup = self._build_interaction_post_lookup(
                actor,
                by_node,
                uid_to_acc,
                needed_post_ids=needed_post_ids,
                fetch_missing_accounts=bool(needed_post_ids),
            )
            comment_enrich_candidates: list[dict[str, str]] = []
            # Sort oldest-first when populating peer cache so the newest comment wins
            for entry, eff_vuid, plat_val, direct_post, peer_keys in sorted(
                pending_enrich, key=lambda item: (item[0]["timeTs"] is None, item[0]["timeTs"] or 0)
            ):
                resolved, _ = self._resolve_interaction_post(
                    post_lookup,
                    v_uid=eff_vuid,
                    platform=plat_val,
                    direct=direct_post,
                )
                if resolved:
                    entry["postId"] = resolved.get("postId", "")
                    entry["postTitle"] = resolved.get("postTitle", "")
                    entry["postExcerpt"] = resolved.get("postExcerpt", "")
                    entry["postUrl"] = resolved.get("postUrl", "")
                    entry["postType"] = resolved.get("postType", "")
                    if (eff_vuid or entry.get("account_id")) and peer_keys:
                        self._remember_comment_peer_post(
                            actor.id,
                            eff_vuid,
                            peer_keys,
                            resolved,
                            account_id=str(entry.get("account_id") or ""),
                        )
                    if resolved.get("postUrl") and (not resolved.get("postExcerpt") or self._is_placeholder_post_title(resolved.get("postTitle", ""))):
                        comment_enrich_candidates.append(resolved)
            if comment_enrich_candidates:
                self._schedule_post_copy_enrichment(actor.id, comment_enrich_candidates)

        # Merge incremental fetch into cached items, or fall back to stale cache if live fetch errored
        if errors and not in_period and cached_entry is not None:
            return _build_comment_response(
                list(cached_entry.get("items") or []),
                fetched_at=str(cached_entry.get("fetched_at") or now_bj.strftime("%Y-%m-%d %H:%M:%S")),
                from_cache=True,
                stale=True,
                cache_age_sec=cache_age,
                diag_list=diag,
                notice_text=errors[0],
            )

        merged_rows = list(in_period)
        if is_incremental_merge and cached_entry is not None:
            fresh_keys = {
                f"{x.get('account_id') or ''}:{x.get('commentId') or ''}"
                for x in in_period
                if x.get("commentId")
            }
            for old in (cached_entry.get("items") or []):
                if not isinstance(old, dict):
                    continue
                ok = f"{old.get('account_id') or ''}:{old.get('commentId') or ''}"
                if ok in fresh_keys:
                    continue
                if self._within_interaction_period(old.get("timeTs"), days_clamped, now_bj=now_bj):
                    merged_rows.append(old)

        if not merged_rows:
            cross_cached = self._find_cross_node_view_cache(
                actor,
                "comments",
                ordered_accs,
                account_id=account_id,
                days_clamped=days_clamped,
                now_bj=now_bj,
            )
            if cross_cached:
                c_items, c_fetched, c_age = cross_cached
                return _build_comment_response(
                    c_items,
                    fetched_at=c_fetched,
                    from_cache=True,
                    stale=True,
                    cache_age_sec=c_age,
                    diag_list=diag,
                    notice_text="当前本机发布端暂未拉取到新评论，已为您展示在其他设备同步的缓存记录；如需本机实时更新，请在本机发布端打开账号互动页同步一次。",
                )

        fetched_str = now_bj.strftime("%Y-%m-%d %H:%M:%S")
        if merged_rows or (not errors and not cached_items):
            annotated_comments = self._apply_comment_read_state(actor.id, merged_rows)
            self._save_interaction_view_cache(
                actor.id,
                "comments",
                view_key,
                {
                    "items": annotated_comments,
                    "fetched_at": fetched_str,
                    "cached_ts": time.time(),
                },
            )
        return _build_comment_response(
            merged_rows,
            fetched_at=fetched_str,
            from_cache=False,
            stale=False,
            diag_list=diag,
            notice_text=(errors[0] if (not merged_rows and errors) else ""),
        )

    def get_comment_summary(self, actor: User, node_id: str | None = None) -> dict[str, Any]:
        if actor.role != "admin":
            node_id = self._owned_operation_node(actor, node_id)
            if not node_id:
                return {"list": [], "total": 0}
        _, res = self._execute_mcp(
            actor=actor,
            node_id=node_id,
            account_id=None,
            action_type="comment_summary",
            tool_name="vcat_get_comment_summary",
            arguments={},
            requires_rate_limit=False,
        )
        if not res.ok:
            raise HTTPException(502, self._clean_vcat_sync_error(res.error_message, "获取评论概况失败"))
        if not isinstance(res.payload, dict):
            return {"raw": res.payload}
        p = res.payload
        inner = p.get("data") if isinstance(p.get("data"), dict) else (p.get("result") if isinstance(p.get("result"), dict) else p)
        out = dict(p)
        if "todayNew" not in out:
            for k in ("todayNew", "today_new", "todayCount", "today_count", "newToday", "todayComment", "today"):
                if inner.get(k) is not None:
                    out["todayNew"] = inner[k]
                    break
        if "unreplied" not in out:
            for k in (
                "unreplied", "unrepliedCount", "unreplied_count", "todayUnreplied", "today_unreplied",
                "unreplyCount", "unreply_count", "unreply", "pendingReply", "pending_reply", "waitReply", "noReplyCount",
            ):
                if inner.get(k) is not None:
                    out["unreplied"] = inner[k]
                    break
        if "total" not in out:
            for k in ("total", "totalCount", "total_count", "commentCount", "count"):
                if inner.get(k) is not None:
                    out["total"] = inner[k]
                    break
        return out

    def list_message_sessions(
        self,
        actor: User,
        account_id: str | None = None,
        *,
        days: int = 0,
        unread_only: bool = False,
        mode: str = "live",
        limit: int | None = None,
        priority_override: int | None = None,
    ) -> dict[str, Any]:
        days_clamped = max(0, min(int(days or 0), 365))
        effective_limit = max(1, min(int(limit), 100)) if limit is not None else None
        mode_norm = (mode or "live").strip().lower()
        if mode_norm not in ("cache_first", "live", "incremental"):
            mode_norm = "live"
        tz_bj = timezone(timedelta(hours=8))
        now_bj = datetime.now(tz_bj)
        with self.Session() as db:
            allow_write = bool(self._settings(db).get("executor", {}).get("allow_interaction_write", False))
        ordered_accs, uid_to_acc, nick_to_acc, by_node, wx_notice = self._interaction_query_targets(actor, account_id=account_id)
        if not by_node:
            out: dict[str, Any] = {
                "list": [],
                "total": 0,
                "period_days": days_clamped,
                "unread_only": bool(unread_only),
                "unread_total": 0,
                "summary_counts": {"total": 0, "unread_sessions": 0, "unread_messages": 0},
                "fetched_at": now_bj.strftime("%Y-%m-%d %H:%M:%S"),
                "allow_interaction_write": allow_write,
                "from_cache": False,
                "stale": False,
            }
            if effective_limit is not None:
                out["limit"] = effective_limit
            if wx_notice:
                out["notice"] = wx_notice
            return out

        def _build_session_response(
            all_rows: list[dict[str, Any]],
            *,
            fetched_at: str,
            from_cache: bool,
            stale: bool = False,
            unchanged: bool = False,
            cache_age_sec: float | None = None,
            diag_list: list[dict[str, Any]] | None = None,
            notice_text: str = "",
        ) -> dict[str, Any]:
            annotated_all = self._apply_dm_read_state(actor.id, all_rows)
            sorted_all = sorted(
                annotated_all,
                key=lambda x: (
                    0 if int(x.get("unreadCount") or 0) > 0 else 1,
                    x.get("timeTs") is None,
                    -(x.get("timeTs") or 0),
                ),
            )
            if effective_limit is not None:
                sorted_all = sorted_all[:effective_limit]
            summary_counts = {
                "total": len(sorted_all),
                "unread_sessions": sum(1 for x in sorted_all if int(x.get("unreadCount") or 0) > 0),
                "unread_messages": sum(int(x.get("unreadCount") or 0) for x in sorted_all),
            }
            unverified_dir_cnt = sum(1 for x in sorted_all if not x.get("lastDirectionVerified"))
            filtered = [x for x in sorted_all if int(x.get("unreadCount") or 0) > 0] if unread_only else list(sorted_all)
            res_obj: dict[str, Any] = {
                "list": filtered,
                "total": len(filtered),
                "period_days": days_clamped,
                "unread_only": bool(unread_only),
                "unread_total": summary_counts["unread_messages"],
                "unverified_direction_count": unverified_dir_cnt,
                "summary_counts": summary_counts,
                "fetched_at": fetched_at,
                "allow_interaction_write": allow_write,
                "from_cache": from_cache,
                "stale": stale,
                "unchanged": unchanged,
                "meta": diag_list or [],
            }
            if effective_limit is not None:
                res_obj["limit"] = effective_limit
            if cache_age_sec is not None:
                res_obj["cache_age_sec"] = round(max(0.0, cache_age_sec), 1)
            if notice_text:
                res_obj["notice"] = notice_text
            return res_obj

        view_key = self._interaction_view_key(by_node, account_id, days_clamped)
        cached_entry = self._get_interaction_view_cache(actor.id, "dm_sessions", view_key)
        now_ts = time.time()
        cache_age = (now_ts - float(cached_entry.get("cached_ts") or 0.0)) if cached_entry else None
        cached_items = list(cached_entry.get("items") or []) if cached_entry else []
        cache_ttl = self._VIEW_CACHE_MAX_REUSE_SEC if cached_items else self._EMPTY_VIEW_CACHE_MAX_REUSE_SEC

        if mode_norm == "cache_first" and cached_entry is not None and cache_age is not None and cache_age <= cache_ttl:
            hydrated_sessions = self._hydrate_cached_interaction_items(actor.id, cached_items, kind="dm_sessions")
            self._schedule_post_copy_enrichment(actor.id, hydrated_sessions)
            return _build_session_response(
                hydrated_sessions,
                fetched_at=str(cached_entry.get("fetched_at") or now_bj.strftime("%Y-%m-%d %H:%M:%S")),
                from_cache=True,
                stale=False,
                cache_age_sec=cache_age,
            )

        # Two-stage change-driven DM heartbeat: probe unread signature first; skip heavy list call if unchanged,
        # but when unread == 0 ("[]") cap skip window to 45s so messages sent/read on mobile or VCat stay fresh!
        probed_unread_sig: str | None = None
        if mode_norm == "incremental" and cached_entry is not None and cached_items and cache_age is not None and cache_age <= self._VIEW_CACHE_MAX_REUSE_SEC:
            probe_rows_all: list[dict[str, Any]] = []
            probe_ok = True
            for nid in by_node.keys():
                try:
                    _, ures = self._call_mcp_routed(
                        actor=actor,
                        node_id=nid,
                        account_id=account_id,
                        action_type="get_unread_messages",
                        tool_name="vcat_get_unread_messages",
                        arguments={},
                        requires_rate_limit=True,
                        priority=80,
                        ttl_sec=15.0,
                        single_flight=True,
                    )
                    if ures.ok:
                        probe_rows_all.extend(self._extract_interaction_rows(ures.payload))
                    else:
                        probe_ok = False
                except HTTPException:
                    probe_ok = False
            if probe_ok:
                probed_unread_sig = self._unread_signature_from_raw_rows(probe_rows_all)
                prev_sig = str(cached_entry.get("unread_sig") or "")
                max_skip_age = self._DM_UNREAD_ZERO_SKIP_SEC if probed_unread_sig == "[]" else 120.0
                if prev_sig and probed_unread_sig == prev_sig and cache_age <= max_skip_age:
                    hydrated_unchanged = self._hydrate_cached_interaction_items(actor.id, cached_items, kind="dm_sessions")
                    return _build_session_response(
                        hydrated_unchanged,
                        fetched_at=str(cached_entry.get("fetched_at") or now_bj.strftime("%Y-%m-%d %H:%M:%S")),
                        from_cache=True,
                        stale=False,
                        unchanged=True,
                        cache_age_sec=cache_age,
                        diag_list=[{"probe": "unread_unchanged"}],
                    )

        is_incremental_merge = bool(
            mode_norm == "incremental"
            and cached_entry is not None
            and (days_clamped == 0 or days_clamped > 7)
        )
        fetch_days = 7 if is_incremental_merge else days_clamped
        call_priority = priority_override if priority_override is not None else (80 if mode_norm == "incremental" else 30)
        call_ttl = 15.0 if mode_norm == "incremental" else 25.0
        query_page_size = effective_limit if effective_limit is not None else 50

        in_period: list[dict[str, Any]] = []
        all_fetched: list[dict[str, Any]] = []
        pending_enrich: list[tuple[dict[str, Any], str, str, str, dict[str, str], list[str], str]] = []
        needed_post_ids: set[str] = set()
        errors: list[str] = []
        seen_ids: set[str] = set()
        diag: list[dict[str, Any]] = []
        dir_cache = self._load_dm_direction_cache(actor.id)
        alt_by_node, cross_device_nodes = self._fallback_home_nodes_for_accounts(actor, ordered_accs, by_node)

        def _collect_sessions_from_nodes(node_batches: dict[str, list[str]], *, allow_unfiltered: bool) -> None:
            for nid, uids in node_batches.items():
                single_plat = str(uid_to_acc[uids[0]].get("platform") or "") if len(uids) == 1 and uids[0] in uid_to_acc else None
                rows, err, scoped_single, meta = self._query_vcat_interaction_list(
                    actor=actor,
                    node_id=nid,
                    account_id=account_id,
                    uids=uids,
                    platform_code=single_plat,
                    action_type="list_message_sessions",
                    tool_name="vcat_list_message_sessions",
                    days=fetch_days,
                    now_bj=now_bj,
                    priority=call_priority,
                    ttl_sec=call_ttl,
                    single_flight=True,
                    page_size=query_page_size,
                    allow_unfiltered_empty_fallback=allow_unfiltered and (nid in cross_device_nodes),
                )
                diag.append(meta)
                if err:
                    errors.append(err)
                if not rows and (err or int(meta.get("attempt") or 0) > 0):
                    try:
                        _, unread_res = self._call_mcp_routed(
                            actor=actor,
                            node_id=nid,
                            account_id=account_id,
                            action_type="get_unread_messages",
                            tool_name="vcat_get_unread_messages",
                            arguments={},
                            requires_rate_limit=True,
                            priority=call_priority,
                            ttl_sec=call_ttl,
                            single_flight=True,
                        )
                        if unread_res.ok:
                            rows = self._extract_interaction_rows(unread_res.payload)
                            scoped_single = False
                            diag.append({"fallback": "unread_messages", "raw_count": len(rows)})
                    except HTTPException:
                        pass
                for raw in rows:
                    acc_info, v_uid = self._match_interaction_account(
                        raw, uids, uid_to_acc, nick_to_acc, scoped_to_single_uid=scoped_single,
                    )
                    if account_id and (not acc_info or acc_info["id"] != account_id):
                        continue
                    if not acc_info:
                        if actor.role != "admin" or account_id:
                            continue
                    elif not scoped_single and v_uid and v_uid not in uids and acc_info.get("vendor_uid") not in uids:
                        continue
                    sid = str(raw.get("sessionId") or raw.get("session_id") or raw.get("conversationId") or raw.get("dialogId") or raw.get("chatId") or raw.get("id") or "")
                    dedup_k = f"{acc_info['id'] if acc_info else ''}:{sid}" if sid else ""
                    if dedup_k and dedup_k in seen_ids:
                        continue
                    if dedup_k:
                        seen_ids.add(dedup_k)
                    peer_nick = self._extract_nested_name(
                        raw,
                        ("peerNickname", "peer_nickname", "peerName", "peer_name", "targetNickname", "fromNickname", "userNickname", "nickname", "userName", "fromName", "name"),
                        ("peer", "target", "user", "from", "fromUser", "contact"),
                    )
                    peer_uid = str(
                        raw.get("peerUid")
                        or raw.get("peer_uid")
                        or raw.get("toUserId")
                        or raw.get("to_user_id")
                        or raw.get("targetUid")
                        or (raw.get("peer") if isinstance(raw.get("peer"), dict) else {}).get("uid")
                        or (raw.get("peer") if isinstance(raw.get("peer"), dict) else {}).get("id")
                        or ""
                    ).strip()
                    last_self_send = None
                    for ls_key in ("lastSelfSend", "last_self_send", "lastFromSelf", "last_from_self", "isSelfLast"):
                        parsed_ls = self._parse_bool_flag(raw.get(ls_key))
                        if parsed_ls is not None:
                            last_self_send = parsed_ls
                            break
                    last_msg, msg_type = self._format_interaction_content(
                        raw.get("latestMessage") or raw.get("lastMessage") or raw.get("last_message") or raw.get("lastMsg") or raw.get("lastMsgContent") or raw.get("lastContent") or raw.get("content") or raw.get("text") or raw.get("snippet") or raw.get("preview"),
                        raw,
                    )
                    unread_val = raw.get("unreadCount")
                    if unread_val is None:
                        for uk in ("unread_count", "unread", "unreadNum", "unReadCount"):
                            if raw.get(uk) is not None:
                                unread_val = raw[uk]
                                break
                    try:
                        unread_cnt = max(0, int(unread_val or 0))
                    except (TypeError, ValueError):
                        unread_cnt = 0
                    last_time, last_ts = self._parse_interaction_timestamp(
                        raw.get("lastTime") or raw.get("last_time") or raw.get("lastMsgTime") or raw.get("updateTime") or raw.get("update_time") or raw.get("updatedAt") or raw.get("createTime") or raw.get("time") or raw.get("timestamp"),
                        now_bj=now_bj,
                    )
                    raw_acc_str = raw.get("account") if isinstance(raw.get("account"), str) else ""
                    plat_val = str((acc_info.get("platform") if acc_info else None) or raw.get("platform") or "")
                    eff_vuid = str((acc_info.get("vendor_uid") if acc_info else None) or v_uid or "")
                    direct_post = self._extract_direct_post_info(raw, platform=plat_val)
                    if direct_post.get("postId"):
                        needed_post_ids.add(direct_post["postId"])
                    entry = {
                        **raw,
                        "sessionId": sid or raw.get("sessionId"),
                        "peerUid": peer_uid,
                        "peerNickname": peer_nick,
                        "lastMessage": last_msg,
                        "lastSelfSend": last_self_send,
                        "lastDirection": ("out" if last_self_send is True else ("in" if last_self_send is False else "")),
                        "lastDirectionVerified": bool(last_self_send is True or unread_cnt > 0),
                        "directionSource": ("vcat_self" if last_self_send is True else ("unread" if unread_cnt > 0 else "unverified_vcat")),
                        "messageType": msg_type,
                        "unreadCount": unread_cnt,
                        "lastTime": last_time,
                        "timeTs": last_ts,
                        "postId": direct_post.get("postId", ""),
                        "postTitle": direct_post.get("postTitle", ""),
                        "postExcerpt": direct_post.get("postExcerpt", ""),
                        "postUrl": direct_post.get("postUrl", ""),
                        "postType": direct_post.get("postType", ""),
                        "postMatchSource": "direct" if (direct_post.get("postId") or direct_post.get("postTitle") or direct_post.get("postUrl")) else "",
                        "account_id": acc_info["id"] if acc_info else None,
                        "account_nickname": (acc_info.get("nickname") if acc_info else None) or raw.get("accountNickname") or raw.get("accountName") or raw_acc_str or "",
                        "platform": plat_val,
                        "platform_name": (acc_info.get("platform_name") if acc_info else None) or PLATFORM_CN_MAP.get(plat_val, plat_val),
                    }
                    all_fetched.append(entry)
                    if not self._within_interaction_period(last_ts, days_clamped, now_bj=now_bj):
                        continue
                    in_period.append(entry)
                    peer_keys = [k for k in (peer_uid, peer_nick) if k]
                    pending_enrich.append((entry, nid, eff_vuid, plat_val, direct_post, peer_keys, last_msg))

        _collect_sessions_from_nodes(by_node, allow_unfiltered=True)
        if not in_period and alt_by_node:
            _collect_sessions_from_nodes(alt_by_node, allow_unfiltered=False)

        if pending_enrich:
            # Apply persisted SQLite direction/latest-message cache instantaneously (0ms);
            # for unverified sessions on live loads, allow <=3 fast local-only probes (refresh=False, requires_rate_limit=False, ~20ms each!)
            # and push unread/uncached sessions to non-blocking background refresh.
            dir_updates: dict[tuple[str, str], dict[str, Any]] = {}
            bg_calib_targets: list[dict[str, Any]] = []
            probed_threads: dict[tuple[str, str], tuple[list[dict[str, Any]], dict[str, Any]]] = {}
            cache_probe_budget = 0 if mode_norm == "incremental" else 3
            sorted_pending = sorted(
                pending_enrich,
                key=lambda tup: (
                    0 if int(tup[0].get("unreadCount") or 0) > 0 else 1,
                    tup[0].get("timeTs") is None,
                    -(tup[0].get("timeTs") or 0),
                ),
            )
            for idx_p, (entry, nid, eff_vuid, plat_val, _, peer_keys_p, last_msg) in enumerate(sorted_pending):
                acc_id_s = str(entry.get("account_id") or "")
                sid_s = str(entry.get("sessionId") or "")
                if not (acc_id_s and sid_s):
                    continue
                ckey = f"{acc_id_s}:{sid_s}"
                cached_dir = dir_cache.get(ckey)
                if cached_dir:
                    c_ts = cached_dir.get("last_ts")
                    e_ts = entry.get("timeTs")
                    c_msg = str(cached_dir.get("last_msg") or "").strip()
                    c_time = str(cached_dir.get("last_time") or "").strip()
                    c_type = str(cached_dir.get("last_msg_type") or "")
                    if c_msg and c_ts is not None and (e_ts is None or int(c_ts) >= int(e_ts) - 5):
                        if int(c_ts) > int(e_ts or 0) or not last_msg:
                            entry["lastMessage"] = c_msg
                            if c_type:
                                entry["messageType"] = c_type
                            if c_time:
                                entry["lastTime"] = c_time
                            entry["timeTs"] = int(c_ts)
                    if self._direction_cache_matches(cached_dir, str(entry.get("lastMessage") or ""), str(entry.get("lastTime") or ""), entry.get("timeTs")):
                        real_self = bool(cached_dir["last_self_send"])
                        entry["lastSelfSend"] = real_self
                        entry["lastDirection"] = "out" if real_self else "in"
                        entry["lastDirectionVerified"] = True
                        entry["directionSource"] = "verified_thread"
                        continue
                if entry.get("lastDirectionVerified"):
                    continue
                probed = False
                if cache_probe_budget > 0 and eff_vuid:
                    cache_probe_budget -= 1
                    try:
                        _, mres = self._call_mcp_routed(
                            actor=actor,
                            node_id=nid,
                            account_id=acc_id_s,
                            action_type="get_session_messages",
                            tool_name="vcat_get_session_messages",
                            arguments={"sessionId": sid_s, "uid": eff_vuid, "limit": 10, "refresh": False},
                            requires_rate_limit=False,
                            priority=call_priority,
                            ttl_sec=call_ttl,
                            single_flight=True,
                        )
                        if mres.ok:
                            probed_threads[(acc_id_s, sid_s)] = (
                                self._extract_interaction_rows(mres.payload),
                                self._extract_session_meta(mres.payload),
                            )
                            info = self._extract_latest_msg_direction(
                                mres.payload,
                                account_uid=eff_vuid,
                                account_nickname=str(entry.get("account_nickname") or ""),
                                peer_uid=str(entry.get("peerUid") or ""),
                                peer_nickname=str(entry.get("peerNickname") or ""),
                                now_bj=now_bj,
                            )
                            if info:
                                real_self = bool(info["last_self_send"])
                                entry["lastSelfSend"] = real_self
                                entry["lastDirection"] = "out" if real_self else "in"
                                entry["lastDirectionVerified"] = True
                                entry["directionSource"] = "verified_thread"
                                i_msg = str(info.get("last_msg") or "").strip()
                                i_ts = info.get("last_ts")
                                e_ts = entry.get("timeTs")
                                if i_msg and (i_ts is None or e_ts is None or int(i_ts) >= int(e_ts) - 5):
                                    if i_ts is not None and int(i_ts) > int(e_ts or 0):
                                        entry["lastMessage"] = i_msg
                                        if info.get("last_msg_type"):
                                            entry["messageType"] = info["last_msg_type"]
                                        if info.get("last_time"):
                                            entry["lastTime"] = info["last_time"]
                                        entry["timeTs"] = int(i_ts)
                                dir_updates[(acc_id_s, sid_s)] = info
                                probed = True
                    except Exception:
                        pass
                if not probed and eff_vuid and (int(entry.get("unreadCount") or 0) > 0 or idx_p < 3):
                    bg_calib_targets.append({
                        "node_id": nid,
                        "account_id": acc_id_s,
                        "vendor_uid": eff_vuid,
                        "platform": plat_val,
                        "session_id": sid_s,
                        "account_nickname": str(entry.get("account_nickname") or ""),
                        "peer_uid": str(entry.get("peerUid") or ""),
                        "peer_nickname": str(entry.get("peerNickname") or ""),
                        "peer_keys": list(peer_keys_p),
                    })
            if dir_updates:
                self._save_dm_direction_cache(actor.id, dir_updates)
            if bg_calib_targets:
                self._schedule_dm_direction_calibration(actor, bg_calib_targets)

            has_post_hint = bool(needed_post_ids) or any(
                self._extract_first_http_url(lm) or self._strip_shared_post_prefix(lm)[1]
                for _, _, _, _, _, _, lm in pending_enrich
            )
            post_lookup = self._build_interaction_post_lookup(
                actor,
                by_node,
                uid_to_acc,
                needed_post_ids=needed_post_ids,
                fetch_missing_accounts=has_post_hint and mode_norm == "live",
            )
            # Preserve posts captured in previous cached views before newer plain-text replies replaced lastMessage
            prev_cached_posts: dict[tuple[str, str], tuple[dict[str, str], str]] = {}
            for old_item in cached_items:
                if not isinstance(old_item, dict):
                    continue
                o_acc = str(old_item.get("account_id") or "")
                o_sid = str(old_item.get("sessionId") or "")
                if o_acc and o_sid and (old_item.get("postTitle") or old_item.get("postUrl")):
                    prev_cached_posts[(o_acc, o_sid)] = (
                        {
                            "postId": str(old_item.get("postId") or ""),
                            "postTitle": str(old_item.get("postTitle") or ""),
                            "postExcerpt": str(old_item.get("postExcerpt") or ""),
                            "postUrl": str(old_item.get("postUrl") or ""),
                            "postType": str(old_item.get("postType") or ""),
                        },
                        str(old_item.get("postMatchSource") or "session"),
                    )

            dm_enrich_candidates: list[dict[str, str]] = []
            missing_post_targets: list[dict[str, Any]] = []
            for entry, nid_p, eff_vuid, plat_val, direct_post, peer_keys, last_msg in pending_enrich:
                acc_id_e = str(entry.get("account_id") or "")
                sid_e = str(entry.get("sessionId") or "")
                resolved, source = self._resolve_interaction_post(
                    post_lookup,
                    v_uid=eff_vuid,
                    platform=plat_val,
                    direct=direct_post,
                    text_hint=str(entry.get("lastMessage") or last_msg or ""),
                )
                if not resolved and (acc_id_e, sid_e) in probed_threads:
                    p_msgs, p_meta = probed_threads[(acc_id_e, sid_e)]
                    p_rp, p_rs = self._resolve_post_from_dm_thread(
                        actor.id,
                        post_lookup,
                        account_id=acc_id_e,
                        v_uid=eff_vuid,
                        platform=plat_val,
                        session_id=sid_e,
                        session_meta=p_meta,
                        raw_messages=p_msgs,
                        peer_keys=peer_keys,
                        now_bj=now_bj,
                    )
                    if p_rp:
                        resolved, source = p_rp, p_rs
                if not resolved and acc_id_e and sid_e:
                    cached_sess = self._lookup_dm_session_post(actor.id, acc_id_e, sid_e)
                    if cached_sess:
                        resolved = self._rehydrate_post_info(cached_sess, post_lookup, v_uid=eff_vuid, platform=plat_val)
                        source = str(cached_sess.get("postMatchSource") or "session")
                if not resolved and (eff_vuid or acc_id_e) and peer_keys:
                    cached_cmt = self._lookup_comment_peer_post(actor.id, eff_vuid, peer_keys, account_id=acc_id_e)
                    if cached_cmt:
                        resolved = self._rehydrate_post_info(cached_cmt, post_lookup, v_uid=eff_vuid, platform=plat_val)
                        source = "comment"
                if not resolved and (acc_id_e, sid_e) in prev_cached_posts:
                    prev_p, prev_src = prev_cached_posts[(acc_id_e, sid_e)]
                    resolved = self._rehydrate_post_info(prev_p, post_lookup, v_uid=eff_vuid, platform=plat_val)
                    source = prev_src
                if resolved:
                    entry["postId"] = resolved.get("postId", "")
                    entry["postTitle"] = resolved.get("postTitle", "")
                    entry["postExcerpt"] = resolved.get("postExcerpt", "")
                    entry["postUrl"] = resolved.get("postUrl", "")
                    entry["postType"] = resolved.get("postType", "")
                    entry["postMatchSource"] = source
                    if acc_id_e and sid_e:
                        self._remember_dm_session_post(actor.id, acc_id_e, sid_e, resolved, source=source)
                    if resolved.get("postUrl") and (not resolved.get("postExcerpt") or self._is_placeholder_post_title(resolved.get("postTitle", ""))):
                        dm_enrich_candidates.append(resolved)
                elif mode_norm == "live" and acc_id_e and sid_e and eff_vuid and (acc_id_e, sid_e) not in probed_threads:
                    missing_post_targets.append({
                        "node_id": nid_p,
                        "account_id": acc_id_e,
                        "vendor_uid": eff_vuid,
                        "platform": plat_val,
                        "session_id": sid_e,
                        "peer_keys": list(peer_keys),
                    })
            if dm_enrich_candidates:
                self._schedule_post_copy_enrichment(actor.id, dm_enrich_candidates)
            if missing_post_targets:
                self._schedule_dm_post_backfill(actor, missing_post_targets, post_lookup)

        if errors and not in_period and cached_entry is not None:
            return _build_session_response(
                list(cached_entry.get("items") or []),
                fetched_at=str(cached_entry.get("fetched_at") or now_bj.strftime("%Y-%m-%d %H:%M:%S")),
                from_cache=True,
                stale=True,
                cache_age_sec=cache_age,
                diag_list=diag,
                notice_text=errors[0],
            )

        merged_rows = list(in_period)
        if is_incremental_merge and cached_entry is not None:
            fresh_keys = {
                f"{x.get('account_id') or ''}:{x.get('sessionId') or ''}"
                for x in in_period
                if x.get("sessionId")
            }
            for old in (cached_entry.get("items") or []):
                if not isinstance(old, dict):
                    continue
                ok = f"{old.get('account_id') or ''}:{old.get('sessionId') or ''}"
                if ok in fresh_keys:
                    continue
                if self._within_interaction_period(old.get("timeTs"), days_clamped, now_bj=now_bj):
                    merged_rows.append(old)

        if not merged_rows:
            cross_cached = self._find_cross_node_view_cache(
                actor,
                "dm_sessions",
                ordered_accs,
                account_id=account_id,
                days_clamped=days_clamped,
                now_bj=now_bj,
            )
            if cross_cached:
                s_items, s_fetched, s_age = cross_cached
                return _build_session_response(
                    s_items,
                    fetched_at=s_fetched,
                    from_cache=True,
                    stale=True,
                    cache_age_sec=s_age,
                    diag_list=diag,
                    notice_text="当前本机发布端暂未拉取到新私信，已为您展示在其他设备同步的缓存记录；如需本机实时更新，请在本机发布端打开账号互动页同步一次。",
                )

        if not errors or all_fetched:
            annotated_for_snap = self._apply_dm_read_state(actor.id, all_fetched or merged_rows)
            self._save_dm_unread_snapshot(actor.id, annotated_for_snap, account_id=account_id)
        fetched_str = now_bj.strftime("%Y-%m-%d %H:%M:%S")
        eff_unread_sig = probed_unread_sig if probed_unread_sig is not None else self._unread_signature_from_sessions(merged_rows)
        if merged_rows or (not errors and not cached_items):
            self._save_interaction_view_cache(
                actor.id,
                "dm_sessions",
                view_key,
                {
                    "items": merged_rows,
                    "fetched_at": fetched_str,
                    "cached_ts": time.time(),
                    "unread_sig": eff_unread_sig,
                },
            )
        return _build_session_response(
            merged_rows,
            fetched_at=fetched_str,
            from_cache=False,
            stale=False,
            diag_list=diag,
            notice_text=(errors[0] if (not merged_rows and errors) else ""),
        )

    def _probe_account_post_comment_totals(
        self,
        actor: User,
        *,
        node_id: str | None,
        account_id: str,
        vendor_uid: str,
    ) -> tuple[int, int]:
        """Fast A-class (zero 3s throttle) check of whether the account's synced posts report comments > 0."""
        if not vendor_uid:
            return 0, 0
        try:
            _, res = self._call_mcp_routed(
                actor=actor,
                node_id=node_id,
                account_id=account_id,
                action_type="list_posts",
                tool_name="vcat_list_posts",
                arguments={"uids": [vendor_uid], "page": 1, "pageSize": 20},
                requires_rate_limit=False,
                priority=10,
                ttl_sec=10.0,
                single_flight=True,
            )
            if not res.ok or not isinstance(res.payload, dict):
                return 0, 0
            items = res.payload.get("list") or res.payload.get("items") or []
            total_comments = 0
            posts_with_comments = 0
            for item in items:
                if not isinstance(item, dict):
                    continue
                cnt = clean_metric_number(item.get("comment") if item.get("comment") is not None else item.get("comments"))
                if cnt and cnt > 0:
                    total_comments += int(cnt)
                    posts_with_comments += 1
            return total_comments, posts_with_comments
        except Exception:
            return 0, 0

    def fetch_recent_interactions(
        self,
        actor: User,
        *,
        account_id: str,
        scope: str = "both",
        days: int = 90,
        limit: int = 50,
        include_author: bool = False,
    ) -> dict[str, Any]:
        scope_norm = (scope or "both").strip().lower()
        if scope_norm not in ("both", "comments", "messages"):
            raise HTTPException(422, "scope 仅支持 both / comments / messages")
        days_val = int(days or 90)
        if days_val not in (7, 30, 90):
            raise HTTPException(422, "days 仅支持 7 / 30 / 90")
        limit_val = int(limit or 50)
        if limit_val not in (5, 10, 50, 100):
            raise HTTPException(422, "limit 仅支持 5 / 10 / 50 / 100")

        acc, node = self._resolve_accessible_account(actor, account_id, write=False)
        tz_bj = timezone(timedelta(hours=8))
        now_bj = datetime.now(tz_bj)
        end_d = now_bj.date()
        start_d = end_d - timedelta(days=min(days_val, 89))
        date_range = [start_d.isoformat(), end_d.isoformat()]

        comments_res: dict[str, Any] | None = None
        sessions_res: dict[str, Any] | None = None
        if scope_norm in ("both", "comments"):
            comments_res = self.list_comments(
                actor,
                account_id=account_id,
                days=days_val,
                status="all",
                mode="live",
                limit=limit_val,
                include_author=bool(include_author),
                priority_override=20,
            )
        if scope_norm in ("both", "messages"):
            sessions_res = self.list_message_sessions(
                actor,
                account_id=account_id,
                days=days_val,
                unread_only=False,
                mode="live",
                limit=limit_val,
                priority_override=20,
            )

        c_rows = (comments_res or {}).get("list") or []
        s_rows = (sessions_res or {}).get("list") or []
        c_notice = str((comments_res or {}).get("notice") or "").strip()
        s_notice = str((sessions_res or {}).get("notice") or "").strip()
        diagnostic_notice = ""

        want_comments = scope_norm in ("both", "comments")
        want_messages = scope_norm in ("both", "messages")
        comments_empty = want_comments and not c_rows and not c_notice
        messages_empty = want_messages and not s_rows and not s_notice
        if comments_empty or (scope_norm == "messages" and messages_empty):
            post_comment_total, posts_with_comments = self._probe_account_post_comment_totals(
                actor,
                node_id=node.id if node else None,
                account_id=acc.id,
                vendor_uid=acc.vendor_uid or "",
            )
            acc_label = f"{PLATFORM_CN_MAP.get(acc.platform, acc.platform)} · {acc.nickname or acc.vendor_uid}"
            if comments_empty and post_comment_total > 0:
                diagnostic_notice = (
                    f"「{acc_label}」近 {days_val} 天内在本机发布端暂无已同步评论，"
                    f"但检测到近期 {posts_with_comments} 条作品累计有 {post_comment_total} 条评论。"
                    f"因发布端接口仅查询本机已同步数据，请先在本机发布端客户端进入该账号的评论/私信页同步一次后再点击获取。"
                )
            elif (not want_comments or comments_empty) and (not want_messages or messages_empty):
                target_desc = "评论与私信" if scope_norm == "both" else ("评论" if scope_norm == "comments" else "私信")
                diagnostic_notice = (
                    f"「{acc_label}」近 {days_val} 天内在本机发布端暂无已同步的{target_desc}记录；"
                    f"如平台实际有新互动，请先在本机发布端客户端打开该账号的互动页完成一次同步后再试。"
                )

        return {
            "account": {
                "id": acc.id,
                "nickname": acc.nickname or acc.vendor_uid,
                "platform": acc.platform,
                "platform_name": PLATFORM_CN_MAP.get(acc.platform, acc.platform),
            },
            "scope": scope_norm,
            "days": days_val,
            "limit": limit_val,
            "include_author": bool(include_author),
            "date_range": date_range,
            "comments": comments_res,
            "sessions": sessions_res,
            "diagnostic_notice": diagnostic_notice,
            "fetched_at": now_bj.strftime("%Y-%m-%d %H:%M:%S"),
        }

    def _load_dm_direction_cache(self, owner_id: str) -> dict[str, dict[str, Any]]:
        key = f"ops-dm-dir-cache-{owner_id}"
        merged: dict[str, dict[str, Any]] = {}
        try:
            with self.Session() as db:
                row = db.get(Record, key)
                if row and isinstance(row.payload, dict) and isinstance(row.payload.get("items"), dict):
                    for k, v in row.payload["items"].items():
                        if isinstance(v, dict) and isinstance(v.get("last_self_send"), bool):
                            merged[str(k)] = dict(v)
        except Exception:
            pass
        with self._dm_dir_lock:
            for (oid, acc_id, sid), v in self._dm_dir_cache.items():
                if oid == owner_id and isinstance(v, dict):
                    merged[f"{acc_id}:{sid}"] = dict(v)
        return merged

    def _save_dm_direction_cache(self, owner_id: str, updates: dict[tuple[str, str], dict[str, Any]]) -> None:
        if not updates:
            return
        ts = now()
        with self._dm_dir_lock:
            if len(self._dm_dir_cache) > 1000:
                self._dm_dir_cache.clear()
            for (acc_id, sid), val in updates.items():
                self._dm_dir_cache[(owner_id, acc_id, sid)] = {**val, "updated_at": ts}
        key = f"ops-dm-dir-cache-{owner_id}"
        try:
            with self.Session() as db:
                row = db.get(Record, key)
                items = dict((row.payload or {}).get("items") or {}) if (row and isinstance(row.payload, dict)) else {}
                for (acc_id, sid), val in updates.items():
                    items[f"{acc_id}:{sid}"] = {
                        "last_self_send": bool(val.get("last_self_send")),
                        "last_msg": str(val.get("last_msg") or "")[:160],
                        "last_msg_type": str(val.get("last_msg_type") or ""),
                        "last_time": str(val.get("last_time") or ""),
                        "last_ts": val.get("last_ts"),
                        "updated_at": ts,
                    }
                if len(items) > 300:
                    sorted_keys = sorted(items.keys(), key=lambda k: str(items[k].get("updated_at") or ""), reverse=True)[:300]
                    items = {k: items[k] for k in sorted_keys}
                payload = {"items": items, "updated_at": ts}
                if row is None:
                    db.add(Record(id=key, kind="ops_dm_direction_cache", owner_id=owner_id, payload=payload))
                else:
                    row.payload = payload
                    row.updated_at = ts
                db.commit()
        except Exception:
            pass

    @staticmethod
    def _direction_cache_matches(cached: dict[str, Any], last_msg: str, last_time: str, last_ts: int | None) -> bool:
        if not isinstance(cached, dict) or not isinstance(cached.get("last_self_send"), bool):
            return False
        c_msg = str(cached.get("last_msg") or "").strip()
        c_time = str(cached.get("last_time") or "").strip()
        c_ts = cached.get("last_ts")
        if c_ts is not None and last_ts is not None:
            diff = abs(int(c_ts) - int(last_ts))
            if diff <= 10:
                return True
            if diff <= 180 and c_msg and last_msg and c_msg == last_msg.strip():
                return True
        if c_time and last_time and c_time == last_time.strip() and (not c_msg or not last_msg or c_msg == last_msg.strip()):
            return True
        return False

    def _extract_latest_msg_direction(
        self,
        payload: Any,
        *,
        account_uid: str,
        account_nickname: str,
        peer_uid: str,
        peer_nickname: str,
        now_bj: datetime,
    ) -> dict[str, Any] | None:
        raw_rows = self._extract_interaction_rows(payload)
        if not raw_rows:
            return None
        parsed: list[tuple[int, int | None, bool, str, str, str]] = []
        for idx, raw in enumerate(raw_rows):
            if not isinstance(raw, dict):
                continue
            sender_name = self._extract_nested_name(
                raw,
                ("senderName", "sender_name", "fromNickname", "fromName", "nickname", "userName"),
                ("sender", "from", "fromUser", "user"),
            )
            is_self = self._infer_message_direction(
                raw,
                account_uid=account_uid,
                account_nickname=account_nickname,
                peer_uid=peer_uid,
                peer_nickname=peer_nickname,
                sender_name=sender_name,
            )
            txt, msg_type = self._format_interaction_content(
                raw.get("text") or raw.get("content") or raw.get("message") or raw.get("msg") or raw.get("body"),
                raw,
            )
            c_time, c_ts = self._parse_interaction_timestamp(
                raw.get("createTime") or raw.get("create_time") or raw.get("sendTime") or raw.get("send_time") or raw.get("time") or raw.get("timestamp") or raw.get("createdAt"),
                now_bj=now_bj,
            )
            parsed.append((idx, c_ts, bool(is_self), txt, msg_type, c_time))
        if not parsed:
            return None
        if sum(1 for item in parsed if item[1] is not None) >= 2:
            parsed.sort(key=lambda item: (item[1] is None, item[1] or 0, item[0]))
        _, latest_ts, latest_self, latest_txt, latest_type, latest_time = parsed[-1]
        return {
            "last_self_send": latest_self,
            "last_msg": latest_txt,
            "last_msg_type": latest_type,
            "last_time": latest_time,
            "last_ts": latest_ts,
        }

    def _schedule_dm_direction_calibration(
        self,
        actor: User,
        targets: list[dict[str, Any]],
        *,
        force: bool = False,
    ) -> int:
        """Background single-flight worker that calibrates historical DM lastSelfSend via vcat_get_session_messages(refresh=True)."""
        if not targets:
            return 0
        if not force:
            if os.environ.get("ACQ_DISABLE_BG_DM_HEARTBEAT", "").strip() == "1":
                return 0
            if "PYTEST_CURRENT_TEST" in os.environ:
                return 0
        now_mono = time.monotonic()
        due: list[dict[str, Any]] = []
        with self._dm_dir_lock:
            if actor.id in self._dm_dir_calib_inflight:
                return 0
            for t in targets:
                tk = (actor.id, str(t["account_id"]), str(t["session_id"]))
                if not force and now_mono - self._dm_dir_calib_tried.get(tk, 0.0) < 300.0:
                    continue
                due.append(t)
                if len(due) >= 3:
                    break
            if not due:
                return 0
            self._dm_dir_calib_inflight.add(actor.id)
            for t in due:
                self._dm_dir_calib_tried[(actor.id, str(t["account_id"]), str(t["session_id"]))] = now_mono

        actor_snap = User(
            id=actor.id,
            username=actor.username,
            name=actor.name,
            role=actor.role,
            team_id=actor.team_id,
            active=actor.active,
        )

        def _worker() -> None:
            tz_bj = timezone(timedelta(hours=8))
            try:
                for item in due:
                    # Yield immediately if any higher-priority foreground command is pending on this node
                    target_nid = item.get("node_id")
                    if target_nid:
                        try:
                            with self.Session() as chk_db:
                                hi_busy = chk_db.scalar(
                                    select(AgentCommand.id).where(
                                        AgentCommand.node_id == target_nid,
                                        AgentCommand.status.in_(("queued", "leased")),
                                        AgentCommand.priority < 80,
                                    ).limit(1)
                                )
                                if hi_busy is not None:
                                    break
                        except Exception:
                            pass
                    try:
                        _, mres = self._call_mcp_routed(
                            actor=actor_snap,
                            node_id=target_nid,
                            account_id=item["account_id"],
                            action_type="get_session_messages",
                            tool_name="vcat_get_session_messages",
                            arguments={
                                "sessionId": item["session_id"],
                                "uid": item["vendor_uid"],
                                "limit": 10,
                                "refresh": True,
                            },
                            requires_rate_limit=True,
                            priority=90,
                            ttl_sec=15.0,
                            single_flight=True,
                        )
                        if mres.ok:
                            now_bg = datetime.now(tz_bj)
                            info = self._extract_latest_msg_direction(
                                mres.payload,
                                account_uid=str(item.get("vendor_uid") or ""),
                                account_nickname=str(item.get("account_nickname") or ""),
                                peer_uid=str(item.get("peer_uid") or ""),
                                peer_nickname=str(item.get("peer_nickname") or ""),
                                now_bj=now_bg,
                            )
                            bg_post: dict[str, str] | None = None
                            bg_post_source = ""
                            try:
                                bg_vuid = str(item.get("vendor_uid") or "")
                                bg_plat = str(item.get("platform") or "")
                                bg_u2a = {bg_vuid: {"id": item["account_id"], "platform": bg_plat, "vendor_uid": bg_vuid}} if bg_vuid else {}
                                bg_lookup = self._build_interaction_post_lookup(actor_snap, {}, bg_u2a)
                                bg_post, bg_post_source = self._resolve_post_from_dm_thread(
                                    actor_snap.id,
                                    bg_lookup,
                                    account_id=str(item["account_id"]),
                                    v_uid=bg_vuid,
                                    platform=bg_plat,
                                    session_id=str(item["session_id"]),
                                    session_meta=self._extract_session_meta(mres.payload),
                                    raw_messages=self._extract_interaction_rows(mres.payload),
                                    peer_keys=list(item.get("peer_keys") or [k for k in (item.get("peer_uid"), item.get("peer_nickname")) if k]),
                                    now_bj=now_bg,
                                )
                                if bg_post:
                                    self._remember_dm_session_post(
                                        actor_snap.id,
                                        str(item["account_id"]),
                                        str(item["session_id"]),
                                        bg_post,
                                        source=bg_post_source,
                                    )
                            except Exception:
                                bg_post = None
                            if info or bg_post:
                                if info:
                                    self._save_dm_direction_cache(
                                        actor_snap.id,
                                        {(str(item["account_id"]), str(item["session_id"])): info},
                                    )

                                def _patch_bg_latest(view_entry: dict[str, Any], _item=item, _info=info, _bp=bg_post, _bs=bg_post_source) -> bool:
                                    hit = False
                                    for row_item in (view_entry.get("items") or []):
                                        if (
                                            isinstance(row_item, dict)
                                            and str(row_item.get("account_id") or "") == str(_item["account_id"])
                                            and str(row_item.get("sessionId") or "") == str(_item["session_id"])
                                        ):
                                            if _info:
                                                row_item["lastSelfSend"] = bool(_info["last_self_send"])
                                                row_item["lastDirection"] = "out" if _info["last_self_send"] else "in"
                                                row_item["lastDirectionVerified"] = True
                                                row_item["directionSource"] = "verified_thread"
                                                if _info.get("last_msg"):
                                                    i_ts = _info.get("last_ts")
                                                    r_ts = row_item.get("timeTs")
                                                    if i_ts is None or r_ts is None or int(i_ts) >= int(r_ts) - 5:
                                                        row_item["lastMessage"] = _info["last_msg"]
                                                        if _info.get("last_msg_type"):
                                                            row_item["messageType"] = _info["last_msg_type"]
                                                        if _info.get("last_time"):
                                                            row_item["lastTime"] = _info["last_time"]
                                                        if i_ts is not None:
                                                            row_item["timeTs"] = int(i_ts)
                                            if _bp and not (row_item.get("postTitle") and row_item.get("postExcerpt")):
                                                merged_p = self._merge_post_info(row_item, _bp, platform=str(row_item.get("platform") or ""))
                                                row_item["postId"] = merged_p["postId"]
                                                row_item["postTitle"] = merged_p["postTitle"]
                                                row_item["postExcerpt"] = merged_p["postExcerpt"]
                                                row_item["postUrl"] = merged_p["postUrl"]
                                                row_item["postType"] = merged_p["postType"]
                                                if not row_item.get("postMatchSource"):
                                                    row_item["postMatchSource"] = _bs
                                            hit = True
                                    return hit

                                self._mutate_interaction_view_caches(actor_snap.id, "dm_sessions", _patch_bg_latest)
                    except Exception:
                        pass
                    time.sleep(0.35)
            finally:
                with self._dm_dir_lock:
                    self._dm_dir_calib_inflight.discard(actor_snap.id)

        threading.Thread(target=_worker, daemon=True, name=f"dm-dir-{actor.id[:8]}").start()
        return len(due)

    def _load_interaction_read_state(self, owner_id: str) -> dict[str, Any]:
        key = f"ops-interaction-read-{owner_id}"
        try:
            with self.Session() as db:
                row = db.get(Record, key)
                if row and isinstance(row.payload, dict):
                    return {
                        "read_comments": dict(row.payload.get("read_comments") or {}),
                        "comments_read_all_before_ts": row.payload.get("comments_read_all_before_ts"),
                        "read_sessions": dict(row.payload.get("read_sessions") or {}),
                        "seen_sessions": dict(row.payload.get("seen_sessions") or {}),
                    }
        except Exception:
            pass
        return {
            "read_comments": {},
            "comments_read_all_before_ts": None,
            "read_sessions": {},
            "seen_sessions": {},
        }

    def _save_interaction_read_state(self, owner_id: str, state: dict[str, Any]) -> None:
        key = f"ops-interaction-read-{owner_id}"
        ts = now()
        read_comments = dict(state.get("read_comments") or {})
        if len(read_comments) > 800:
            trimmed_c = sorted(read_comments.items(), key=lambda kv: str(kv[1]), reverse=True)[:800]
            read_comments = dict(trimmed_c)
        read_sessions = dict(state.get("read_sessions") or {})
        if len(read_sessions) > 500:
            trimmed_rs = sorted(
                read_sessions.items(),
                key=lambda kv: str((kv[1] or {}).get("read_at") or ""),
                reverse=True,
            )[:500]
            read_sessions = dict(trimmed_rs)
        seen_sessions = dict(state.get("seen_sessions") or {})
        if len(seen_sessions) > 600:
            trimmed_ss = sorted(
                seen_sessions.items(),
                key=lambda kv: int((kv[1] or {}).get("time_ts") or 0),
                reverse=True,
            )[:600]
            seen_sessions = dict(trimmed_ss)
        payload = {
            "read_comments": read_comments,
            "comments_read_all_before_ts": state.get("comments_read_all_before_ts"),
            "read_sessions": read_sessions,
            "seen_sessions": seen_sessions,
            "updated_at": ts,
        }
        try:
            with self.Session() as db:
                row = db.get(Record, key)
                if row is None:
                    db.add(Record(id=key, kind="ops_interaction_read_state", owner_id=owner_id, payload=payload))
                else:
                    row.payload = payload
                    row.updated_at = ts
                db.commit()
        except Exception:
            pass

    @staticmethod
    def _session_fingerprint(session: dict[str, Any]) -> tuple[str, int | None, str]:
        t_ts = session.get("timeTs")
        try:
            ts_int = int(t_ts) if t_ts is not None and str(t_ts).strip() != "" else None
        except (TypeError, ValueError):
            ts_int = None
        last_time = str(session.get("lastTime") or session.get("createTime") or "").strip()
        last_msg = str(session.get("lastMessage") or session.get("text") or session.get("content") or "").strip()[:120]
        fp = f"{ts_int if ts_int is not None else last_time}|{last_msg}"
        return fp, ts_int, last_msg

    def _apply_comment_read_state(self, owner_id: str, comments: list[dict[str, Any]]) -> list[dict[str, Any]]:
        state = self._load_interaction_read_state(owner_id)
        read_comments = state["read_comments"]
        read_all_before = state.get("comments_read_all_before_ts")
        try:
            read_all_ts = int(read_all_before) if read_all_before is not None else None
        except (TypeError, ValueError):
            read_all_ts = None

        out: list[dict[str, Any]] = []
        for raw in comments:
            if not isinstance(raw, dict):
                continue
            cm = dict(raw)
            acc_id = str(cm.get("account_id") or "")
            cid = str(cm.get("commentId") or "")
            ck = f"{acc_id}:{cid}" if cid else ""
            replied = bool(cm.get("replied"))
            cm_ts_raw = cm.get("timeTs")
            try:
                cm_ts = int(cm_ts_raw) if cm_ts_raw is not None else None
            except (TypeError, ValueError):
                cm_ts = None
            is_read = (
                replied
                or (bool(ck) and ck in read_comments)
                or (read_all_ts is not None and cm_ts is not None and cm_ts <= read_all_ts)
            )
            cm["isRead"] = is_read
            cm["isUnread"] = not is_read
            out.append(cm)
        return out

    def _apply_dm_read_state(self, owner_id: str, sessions: list[dict[str, Any]]) -> list[dict[str, Any]]:
        with self._read_state_lock:
            state = self._load_interaction_read_state(owner_id)
            read_sessions = state["read_sessions"]
            seen_sessions = state["seen_sessions"]
            seen_dirty = False
            out: list[dict[str, Any]] = []
            for raw in sessions:
                if not isinstance(raw, dict):
                    continue
                s = dict(raw)
                acc_id = str(s.get("account_id") or "")
                sid = str(s.get("sessionId") or "")
                sk = f"{acc_id}:{sid}" if sid else ""
                plat_unread = max(0, int(s.get("platformUnreadCount") if s.get("platformUnreadCount") is not None else (s.get("unreadCount") or 0)))
                s["platformUnreadCount"] = plat_unread
                fp, s_ts, last_msg = self._session_fingerprint(s)
                is_self_last = bool(s.get("lastSelfSend") is True or s.get("lastDirection") == "out")
                read_rec = read_sessions.get(sk) if sk else None
                already_read = False
                if isinstance(read_rec, dict):
                    read_fp = str(read_rec.get("fp") or "")
                    read_msg_fp = str(read_rec.get("msg_fp") or "")
                    read_msg = str(read_rec.get("last_msg") or "").strip()
                    read_ts_raw = read_rec.get("time_ts")
                    try:
                        read_ts = int(read_ts_raw) if read_ts_raw is not None else None
                    except (TypeError, ValueError):
                        read_ts = None
                    if fp and (fp == read_fp or (read_msg_fp and fp == read_msg_fp)):
                        already_read = True
                    elif (
                        s_ts is not None
                        and read_ts is not None
                        and s_ts <= read_ts
                        and (not last_msg or not read_msg or last_msg == read_msg)
                    ):
                        already_read = True
                    elif is_self_last and (s_ts is None or read_ts is None or s_ts <= read_ts + 120):
                        already_read = True

                eff_unread = 0
                if already_read:
                    eff_unread = 0
                elif plat_unread > 0:
                    eff_unread = plat_unread
                elif sk:
                    prev_seen = seen_sessions.get(sk)
                    if isinstance(prev_seen, dict):
                        prev_fp = str(prev_seen.get("fp") or "")
                        prev_ts_raw = prev_seen.get("time_ts")
                        try:
                            prev_ts = int(prev_ts_raw) if prev_ts_raw is not None else None
                        except (TypeError, ValueError):
                            prev_ts = None
                        if (
                            fp
                            and prev_fp
                            and fp != prev_fp
                            and not is_self_last
                            and (s_ts is None or prev_ts is None or s_ts >= prev_ts)
                        ):
                            eff_unread = 1
                        elif fp and fp != prev_fp and is_self_last:
                            seen_sessions[sk] = {"fp": fp, "time_ts": s_ts}
                            seen_dirty = True
                    else:
                        seen_sessions[sk] = {"fp": fp, "time_ts": s_ts}
                        seen_dirty = True

                s["unreadCount"] = eff_unread
                s["isUnread"] = eff_unread > 0
                s["isRead"] = eff_unread == 0
                out.append(s)
            if seen_dirty:
                state["seen_sessions"] = seen_sessions
                self._save_interaction_read_state(owner_id, state)
            return out

    def _save_comment_unread_snapshot(
        self,
        owner_id: str,
        comments: list[dict[str, Any]],
        *,
        account_id: str | None = None,
    ) -> dict[str, Any]:
        """Persist current unread comment summary so left nav badge stays synced with new/read comments."""
        key = f"ops-comment-snapshot-{owner_id}"
        ts = now()
        fresh_unread = [
            {
                "account_id": str(cm.get("account_id") or ""),
                "account_nickname": str(cm.get("account_nickname") or ""),
                "platform": str(cm.get("platform") or ""),
                "platform_name": str(cm.get("platform_name") or ""),
                "commentId": str(cm.get("commentId") or ""),
                "nickname": str(cm.get("nickname") or cm.get("userName") or "用户"),
                "content": str(cm.get("content") or "")[:160],
                "createTime": str(cm.get("createTime") or ""),
                "timeTs": cm.get("timeTs"),
                "updated_at": ts,
            }
            for cm in comments
            if isinstance(cm, dict) and cm.get("commentId") and cm.get("isUnread") is True and not cm.get("replied")
        ]
        try:
            with self.Session() as db:
                row = db.get(Record, key)
                existing_items = list((row.payload or {}).get("items") or []) if row and isinstance(row.payload, dict) else []
                if account_id:
                    kept = [it for it in existing_items if isinstance(it, dict) and str(it.get("account_id") or "") != account_id]
                    merged = fresh_unread + kept
                else:
                    merged = fresh_unread
                dedup: dict[str, dict[str, Any]] = {}
                for it in merged:
                    ck = f"{it.get('account_id') or ''}:{it.get('commentId') or ''}"
                    if ck and ck not in dedup:
                        dedup[ck] = it
                ordered = sorted(dedup.values(), key=lambda x: (x.get("timeTs") is None, -(int(x.get("timeTs") or 0))))[:50]
                payload = {
                    "items": ordered,
                    "unread_total": len(ordered),
                    "updated_at": ts,
                }
                if row is None:
                    db.add(Record(id=key, kind="ops_comment_unread_snapshot", owner_id=owner_id, payload=payload))
                else:
                    row.payload = payload
                    row.updated_at = ts
                db.commit()
                return payload
        except Exception:
            return {"items": [], "unread_total": 0, "updated_at": ts}

    def _mark_comment_read(self, owner_id: str, account_id: str, comment_id: str) -> None:
        if not comment_id:
            return
        ck = f"{account_id}:{comment_id}"
        ts = now()
        with self._read_state_lock:
            state = self._load_interaction_read_state(owner_id)
            state["read_comments"][ck] = ts
            self._save_interaction_read_state(owner_id, state)

        def _patch_comment(view_entry: dict[str, Any]) -> bool:
            hit = False
            for item in (view_entry.get("items") or []):
                if (
                    isinstance(item, dict)
                    and str(item.get("commentId") or "") == str(comment_id)
                    and (not account_id or not item.get("account_id") or str(item.get("account_id")) == str(account_id))
                ):
                    if not item.get("isRead") or item.get("isUnread"):
                        item["isRead"] = True
                        item["isUnread"] = False
                        hit = True
            return hit

        self._mutate_interaction_view_caches(owner_id, "comments", _patch_comment)
        snap_key = f"ops-comment-snapshot-{owner_id}"
        try:
            with self.Session() as db:
                row = db.get(Record, snap_key)
                if row and isinstance(row.payload, dict):
                    items = [
                        it for it in (row.payload.get("items") or [])
                        if isinstance(it, dict) and not (
                            str(it.get("commentId") or "") == str(comment_id)
                            and (not account_id or str(it.get("account_id") or "") == str(account_id))
                        )
                    ]
                    row.payload = {"items": items, "unread_total": len(items), "updated_at": ts}
                    row.updated_at = ts
                    db.commit()
        except Exception:
            pass

    def _mark_dm_session_read(
        self,
        owner_id: str,
        account_id: str,
        session_id: str,
        *,
        latest_msg: dict[str, Any] | None = None,
        session_hint: dict[str, Any] | None = None,
    ) -> None:
        if not session_id:
            return
        sk = f"{account_id}:{session_id}"
        ts = now()
        matched_session: dict[str, Any] | None = dict(session_hint) if isinstance(session_hint, dict) else None
        if matched_session is None:
            views = self._load_view_cache_bucket(owner_id, "dm_sessions")
            for entry in views.values():
                if not isinstance(entry, dict):
                    continue
                for item in (entry.get("items") or []):
                    if (
                        isinstance(item, dict)
                        and str(item.get("account_id") or "") == str(account_id)
                        and str(item.get("sessionId") or "") == str(session_id)
                    ):
                        matched_session = item
                        break
                if matched_session is not None:
                    break
        if matched_session is None:
            try:
                with self.Session() as db:
                    snap_row = db.get(Record, f"ops-dm-snapshot-{owner_id}")
                    if snap_row and isinstance(snap_row.payload, dict):
                        for item in (snap_row.payload.get("items") or []):
                            if (
                                isinstance(item, dict)
                                and str(item.get("account_id") or "") == str(account_id)
                                and str(item.get("sessionId") or "") == str(session_id)
                            ):
                                matched_session = item
                                break
            except Exception:
                pass

        sess_fp, sess_ts, sess_msg = self._session_fingerprint(matched_session or {})
        msg_fp, msg_ts, msg_txt = self._session_fingerprint(latest_msg or {})
        best_ts = max(
            [v for v in (sess_ts, msg_ts) if v is not None],
            default=int(time.time()),
        )
        best_fp = sess_fp if sess_fp and sess_fp != "|" else msg_fp
        best_msg = sess_msg or msg_txt
        with self._read_state_lock:
            state = self._load_interaction_read_state(owner_id)
            state["read_sessions"][sk] = {
                "fp": best_fp,
                "msg_fp": msg_fp if msg_fp != "|" else "",
                "last_msg": best_msg,
                "time_ts": best_ts,
                "read_at": ts,
            }
            state["seen_sessions"][sk] = {"fp": best_fp, "time_ts": best_ts}
            self._save_interaction_read_state(owner_id, state)

        def _patch_read(view_entry: dict[str, Any]) -> bool:
            hit = False
            for item in (view_entry.get("items") or []):
                if (
                    isinstance(item, dict)
                    and str(item.get("account_id") or "") == str(account_id)
                    and str(item.get("sessionId") or "") == str(session_id)
                ):
                    if int(item.get("unreadCount") or 0) > 0 or item.get("isUnread") or not item.get("isRead"):
                        item["unreadCount"] = 0
                        item["isUnread"] = False
                        item["isRead"] = True
                        hit = True
            return hit

        self._mutate_interaction_view_caches(owner_id, "dm_sessions", _patch_read)
        self._clear_dm_session_unread(owner_id, account_id, session_id)

    def mark_interactions_read(
        self,
        actor: User,
        *,
        kind: str = "all",
        items: list[dict[str, Any]] | None = None,
        mark_all: bool = False,
    ) -> dict[str, Any]:
        kind_norm = str(kind or "all").strip().lower()
        if kind_norm not in ("comment", "dm", "all"):
            raise HTTPException(422, "不支持的互动已读类型")
        owner_id = actor.id
        ts = now()

        if mark_all:
            if kind_norm in ("comment", "all"):
                max_ts = int(time.time())
                comment_views = self._load_view_cache_bucket(owner_id, "comments")
                c_keys: list[str] = []
                for entry in comment_views.values():
                    if not isinstance(entry, dict):
                        continue
                    for cm in (entry.get("items") or []):
                        if not isinstance(cm, dict) or not cm.get("commentId"):
                            continue
                        c_keys.append(f"{cm.get('account_id') or ''}:{cm.get('commentId')}")
                        if cm.get("timeTs") is not None:
                            try:
                                max_ts = max(max_ts, int(cm["timeTs"]))
                            except (TypeError, ValueError):
                                pass
                with self._read_state_lock:
                    state = self._load_interaction_read_state(owner_id)
                    for ck in c_keys:
                        state["read_comments"][ck] = ts
                    prev_wm = state.get("comments_read_all_before_ts")
                    state["comments_read_all_before_ts"] = max(int(prev_wm or 0), max_ts)
                    self._save_interaction_read_state(owner_id, state)

                def _patch_all_comments(view_entry: dict[str, Any]) -> bool:
                    hit = False
                    for item in (view_entry.get("items") or []):
                        if isinstance(item, dict) and (not item.get("isRead") or item.get("isUnread")):
                            item["isRead"] = True
                            item["isUnread"] = False
                            hit = True
                    return hit

                self._mutate_interaction_view_caches(owner_id, "comments", _patch_all_comments)
                try:
                    with self.Session() as db:
                        row = db.get(Record, f"ops-comment-snapshot-{owner_id}")
                        if row is not None:
                            row.payload = {"items": [], "unread_total": 0, "updated_at": ts}
                            row.updated_at = ts
                            db.commit()
                except Exception:
                    pass

            if kind_norm in ("dm", "all"):
                dm_views = self._load_view_cache_bucket(owner_id, "dm_sessions")
                seen_sessions_to_mark: dict[tuple[str, str], dict[str, Any]] = {}
                for entry in dm_views.values():
                    if not isinstance(entry, dict):
                        continue
                    for s in (entry.get("items") or []):
                        if isinstance(s, dict) and s.get("sessionId"):
                            seen_sessions_to_mark[(str(s.get("account_id") or ""), str(s.get("sessionId")))] = s
                try:
                    with self.Session() as db:
                        snap_row = db.get(Record, f"ops-dm-snapshot-{owner_id}")
                        if snap_row and isinstance(snap_row.payload, dict):
                            for s in (snap_row.payload.get("items") or []):
                                if isinstance(s, dict) and s.get("sessionId"):
                                    seen_sessions_to_mark.setdefault(
                                        (str(s.get("account_id") or ""), str(s.get("sessionId"))),
                                        s,
                                    )
                except Exception:
                    pass
                for (aid, sid), sess_obj in seen_sessions_to_mark.items():
                    self._mark_dm_session_read(owner_id, aid, sid, session_hint=sess_obj)
                try:
                    with self.Session() as db:
                        row = db.get(Record, f"ops-dm-snapshot-{owner_id}")
                        if row is not None:
                            row.payload = {"items": [], "unread_total": 0, "unread_sessions": 0, "updated_at": ts}
                            row.updated_at = ts
                            db.commit()
                except Exception:
                    pass
        else:
            for item in (items or []):
                if not isinstance(item, dict):
                    continue
                aid = str(item.get("account_id") or "")
                if kind_norm in ("comment", "all") and item.get("comment_id"):
                    self._mark_comment_read(owner_id, aid, str(item.get("comment_id")))
                if kind_norm in ("dm", "all") and item.get("session_id"):
                    self._mark_dm_session_read(
                        owner_id,
                        aid,
                        str(item.get("session_id")),
                        session_hint={
                            "account_id": aid,
                            "sessionId": str(item.get("session_id")),
                            "lastMessage": item.get("last_message") or "",
                            "lastTime": item.get("last_time") or "",
                            "timeTs": item.get("time_ts"),
                        }
                        if (item.get("last_message") or item.get("last_time") or item.get("time_ts") is not None)
                        else None,
                    )

        with self.Session() as db:
            dm_row = db.get(Record, f"ops-dm-snapshot-{owner_id}")
            cm_row = db.get(Record, f"ops-comment-snapshot-{owner_id}")
            dm_cnt = max(0, int((dm_row.payload or {}).get("unread_total") or 0)) if dm_row and isinstance(dm_row.payload, dict) else 0
            dm_sess = max(0, int((dm_row.payload or {}).get("unread_sessions") or 0)) if dm_row and isinstance(dm_row.payload, dict) else 0
            cm_cnt = max(0, int((cm_row.payload or {}).get("unread_total") or 0)) if cm_row and isinstance(cm_row.payload, dict) else 0
        return {
            "ok": True,
            "unread_dm": dm_cnt,
            "unread_dm_sessions": dm_sess,
            "unread_comments": cm_cnt,
            "unread_total": dm_cnt + cm_cnt,
        }

    def _save_dm_unread_snapshot(
        self,
        owner_id: str,
        sessions: list[dict[str, Any]],
        *,
        account_id: str | None = None,
    ) -> dict[str, Any]:
        """Persist current unread DM summary so notifications bell and left nav badge stay in sync."""
        key = f"ops-dm-snapshot-{owner_id}"
        ts = now()
        fresh_unread = [
            {
                "account_id": str(s.get("account_id") or ""),
                "account_nickname": str(s.get("account_nickname") or ""),
                "platform": str(s.get("platform") or ""),
                "platform_name": str(s.get("platform_name") or ""),
                "sessionId": str(s.get("sessionId") or ""),
                "peerNickname": str(s.get("peerNickname") or s.get("nickname") or "用户"),
                "lastMessage": str(s.get("lastMessage") or "")[:160],
                "unreadCount": max(0, int(s.get("unreadCount") or 0)),
                "lastTime": str(s.get("lastTime") or ""),
                "timeTs": s.get("timeTs"),
                "updated_at": ts,
            }
            for s in sessions
            if isinstance(s, dict) and int(s.get("unreadCount") or 0) > 0
        ]
        try:
            with self.Session() as db:
                row = db.get(Record, key)
                existing_items = list((row.payload or {}).get("items") or []) if row and isinstance(row.payload, dict) else []
                if account_id:
                    kept = [it for it in existing_items if isinstance(it, dict) and str(it.get("account_id") or "") != account_id]
                    merged = fresh_unread + kept
                else:
                    merged = fresh_unread
                merged.sort(key=lambda x: (x.get("timeTs") is None, -(int(x.get("timeTs") or 0))))
                trimmed = merged[:30]
                unread_total = sum(max(0, int(it.get("unreadCount") or 0)) for it in trimmed)
                payload = {
                    "items": trimmed,
                    "unread_total": unread_total,
                    "unread_sessions": len(trimmed),
                    "updated_at": ts,
                }
                if row is None:
                    db.add(Record(id=key, kind="ops_dm_unread_snapshot", owner_id=owner_id, payload=payload))
                else:
                    row.payload = payload
                    row.updated_at = ts
                db.commit()
                return payload
        except Exception:
            return {"items": [], "unread_total": 0, "unread_sessions": 0, "updated_at": ts}

    def _clear_dm_session_unread(self, owner_id: str, account_id: str, session_id: str) -> None:
        key = f"ops-dm-snapshot-{owner_id}"
        try:
            with self.Session() as db:
                row = db.get(Record, key)
                if not row or not isinstance(row.payload, dict):
                    return
                items = [
                    it for it in (row.payload.get("items") or [])
                    if isinstance(it, dict) and not (
                        str(it.get("account_id") or "") == str(account_id)
                        and str(it.get("sessionId") or "") == str(session_id)
                    )
                ]
                ts = now()
                row.payload = {
                    "items": items,
                    "unread_total": sum(max(0, int(it.get("unreadCount") or 0)) for it in items),
                    "unread_sessions": len(items),
                    "updated_at": ts,
                }
                row.updated_at = ts
                db.commit()
        except Exception:
            pass

    def _has_idle_online_node_for_actor(self, actor: User, *, db=None) -> bool:
        def _query(session) -> bool:
            q = select(ExecutorNode).where(
                ExecutorNode.revoked_at.is_(None),
                ExecutorNode.status == "online",
            )
            if actor.role != "admin":
                q = q.where(ExecutorNode.owner_user_id == actor.id)
            nodes = list(session.scalars(q))
            if not nodes:
                return False
            node_ids = [n.id for n in nodes]
            ts_now = now()
            busy_cmd = session.scalar(
                select(AgentCommand.id).where(
                    AgentCommand.node_id.in_(node_ids),
                    (
                        ((AgentCommand.status == "queued") & ((AgentCommand.expires_at.is_(None)) | (AgentCommand.expires_at >= ts_now)))
                        | ((AgentCommand.status == "leased") & ((AgentCommand.lease_until.is_(None)) | (AgentCommand.lease_until >= ts_now)))
                    ),
                ).limit(1)
            )
            return busy_cmd is None

        try:
            if db is not None:
                return _query(db)
            with self.Session() as fresh_db:
                return _query(fresh_db)
        except Exception:
            return False

    def trigger_idle_dm_heartbeat(
        self,
        actor: User,
        *,
        interval_sec: float = 90.0,
        force: bool = False,
        db=None,
    ) -> bool:
        """Non-blocking background DM cache heartbeat: skips when node is busy/offline, single-flight & backoff guarded."""
        if not force:
            if os.environ.get("ACQ_DISABLE_BG_DM_HEARTBEAT", "").strip() == "1":
                return False
            if "PYTEST_CURRENT_TEST" in os.environ:
                return False
        now_mono = time.monotonic()
        with self._dm_hb_lock:
            if actor.id in self._dm_hb_inflight:
                return False
            if not force:
                if now_mono < self._dm_hb_backoff_until.get(actor.id, 0.0):
                    return False
                if now_mono - self._dm_hb_last_run.get(actor.id, 0.0) < interval_sec:
                    return False
            if not self._has_idle_online_node_for_actor(actor, db=db):
                return False
            self._dm_hb_inflight.add(actor.id)
            self._dm_hb_last_run[actor.id] = now_mono

        actor_snapshot = User(
            id=actor.id,
            username=actor.username,
            name=actor.name,
            role=actor.role,
            team_id=actor.team_id,
            active=actor.active,
        )

        def _run() -> None:
            ok = False
            try:
                res = self.list_message_sessions(
                    actor_snapshot,
                    account_id=None,
                    days=0,
                    unread_only=False,
                    mode="incremental",
                )
                ok = not bool(res.get("notice")) or bool(res.get("list"))
                # Also refresh comments incrementally on a slower 5-minute cadence so new comments update the sidebar badge
                now_m = time.monotonic()
                if now_m - self._comment_hb_last_run.get(actor_snapshot.id, 0.0) >= 300.0:
                    self._comment_hb_last_run[actor_snapshot.id] = now_m
                    try:
                        self.list_comments(
                            actor_snapshot,
                            account_id=None,
                            days=30,
                            status="all",
                            mode="incremental",
                        )
                    except Exception:
                        pass
            except Exception:
                ok = False
            finally:
                with self._dm_hb_lock:
                    self._dm_hb_inflight.discard(actor_snapshot.id)
                    if ok:
                        self._dm_hb_fail_streak[actor_snapshot.id] = 0
                        self._dm_hb_backoff_until.pop(actor_snapshot.id, None)
                    else:
                        streak = self._dm_hb_fail_streak.get(actor_snapshot.id, 0) + 1
                        self._dm_hb_fail_streak[actor_snapshot.id] = streak
                        delay = min(300.0, 60.0 * (2 ** min(streak - 1, 3)))
                        self._dm_hb_backoff_until[actor_snapshot.id] = time.monotonic() + delay

        t = threading.Thread(target=_run, daemon=True, name=f"dm-hb-{actor.id[:8]}")
        t.start()
        return True

    def get_dm_heartbeat_status(self, actor: User, *, trigger: bool = False) -> dict[str, Any]:
        triggered = self.trigger_idle_dm_heartbeat(actor, force=True) if trigger else False
        with self.Session() as db:
            row = db.get(Record, f"ops-dm-snapshot-{actor.id}")
            payload = row.payload if row and isinstance(row.payload, dict) else {}
        return {
            "triggered": triggered,
            "unread_total": int(payload.get("unread_total") or 0),
            "unread_sessions": int(payload.get("unread_sessions") or 0),
            "updated_at": payload.get("updated_at") or "",
            "inflight": actor.id in self._dm_hb_inflight,
        }

    def get_session_messages(
        self,
        actor: User,
        session_id: str,
        account_id: str,
        refresh: bool = False,
        *,
        peer_uid: str = "",
        peer_nickname: str = "",
    ) -> dict[str, Any]:
        tz_bj = timezone(timedelta(hours=8))
        now_bj = datetime.now(tz_bj)
        acc, _ = self._resolve_accessible_account(actor, account_id, write=refresh)
        tkey = (actor.id, acc.id, session_id)
        if not refresh:
            with self._dm_thread_cache_lock:
                cached_thread = self._dm_thread_cache.get(tkey)
            if cached_thread and (time.monotonic() - cached_thread[0]) <= self._DM_THREAD_CACHE_TTL_SEC:
                return copy.deepcopy(cached_thread[1])
        _, res = self._execute_mcp(
            actor=actor,
            node_id=None,
            account_id=acc.id,
            action_type="get_session_messages",
            tool_name="vcat_get_session_messages",
            arguments={"sessionId": session_id, "uid": acc.vendor_uid, "limit": 50, "refresh": refresh},
            requires_rate_limit=False,
        )
        if not res.ok:
            raise HTTPException(502, res.error_message or "获取私信聊天记录失败")
        session_meta = self._extract_session_meta(res.payload)
        resolved_peer_uid = str(
            session_meta.get("toUserId")
            or session_meta.get("peerUid")
            or session_meta.get("peer_uid")
            or peer_uid
            or ""
        ).strip()
        resolved_peer_nick = (
            self._extract_nested_name(
                session_meta,
                ("peerNickname", "peer_nickname", "peerName", "nickname", "userName", "name"),
                ("peer", "target", "user"),
            )
            or (peer_nickname or "").strip()
        )
        session_acc_nick = (
            str(session_meta.get("account")).strip()
            if isinstance(session_meta.get("account"), str) and str(session_meta.get("account")).strip()
            else ""
        )
        resolved_acc_nick = (acc.nickname or session_acc_nick or "").strip()
        raw_rows = self._extract_interaction_rows(res.payload)
        formatted: list[tuple[int, dict[str, Any]]] = []
        for idx, raw in enumerate(raw_rows):
            msg_id = str(raw.get("id") or raw.get("msgId") or raw.get("messageId") or raw.get("message_id") or f"msg_{idx}")
            sender_name = self._extract_nested_name(
                raw,
                ("senderName", "sender_name", "fromNickname", "fromName", "nickname", "userName"),
                ("sender", "from", "fromUser", "user"),
            )
            is_self = self._infer_message_direction(
                raw,
                account_uid=str(acc.vendor_uid or ""),
                account_nickname=resolved_acc_nick,
                peer_uid=resolved_peer_uid,
                peer_nickname=resolved_peer_nick,
                sender_name=sender_name,
            )
            if not sender_name:
                sender_name = (resolved_acc_nick or "我") if is_self else (resolved_peer_nick or "对方")
            text_val, msg_type = self._format_interaction_content(
                raw.get("text") or raw.get("content") or raw.get("message") or raw.get("msg") or raw.get("body"),
                raw,
            )
            c_time, c_ts = self._parse_interaction_timestamp(
                raw.get("createTime") or raw.get("create_time") or raw.get("sendTime") or raw.get("send_time") or raw.get("time") or raw.get("timestamp") or raw.get("createdAt"),
                now_bj=now_bj,
            )
            formatted.append((idx, {
                **raw,
                "id": msg_id,
                "senderName": sender_name,
                "direction": "out" if is_self else "in",
                "isSelf": is_self,
                "text": text_val,
                "messageType": msg_type,
                "createTime": c_time,
                "timeTs": c_ts,
            }))
        if sum(1 for _, item in formatted if item["timeTs"] is not None) >= 2:
            formatted.sort(key=lambda pair: (pair[1]["timeTs"] is None, pair[1]["timeTs"] or 0, pair[0]))
        out_list = [item for _, item in formatted]
        plat_val = str(acc.platform or "")
        eff_vuid = str(acc.vendor_uid or "")
        related_post: dict[str, str] | None = None
        related_source = ""
        meta_direct = self._extract_direct_post_info(session_meta, platform=plat_val)
        needed_pids: set[str] = set()
        if meta_direct.get("postId"):
            needed_pids.add(meta_direct["postId"])
        for m in reversed(out_list):
            md = self._extract_direct_post_info(m, platform=plat_val)
            if md.get("postId"):
                needed_pids.add(md["postId"])
        nid = getattr(acc, "executor_node_id", None) or self._owned_operation_node(actor, None)
        by_node_single = {nid: [eff_vuid]} if (nid and eff_vuid) else {}
        uid_to_acc_single = {eff_vuid: {"id": acc.id, "platform": plat_val, "vendor_uid": eff_vuid}} if eff_vuid else {}
        post_lookup = self._build_interaction_post_lookup(
            actor,
            by_node_single,
            uid_to_acc_single,
            needed_post_ids=needed_pids,
            fetch_missing_accounts=bool(eff_vuid and refresh),
        )
        related_post, related_source = self._resolve_post_from_dm_thread(
            actor.id,
            post_lookup,
            account_id=acc.id,
            v_uid=eff_vuid,
            platform=plat_val,
            session_id=session_id,
            session_meta=session_meta,
            raw_messages=out_list,
            peer_keys=[k for k in (resolved_peer_uid, resolved_peer_nick) if k],
            now_bj=now_bj,
        )
        if related_post:
            self._remember_dm_session_post(actor.id, acc.id, session_id, related_post, source=related_source)
            if related_post.get("postUrl") and (not related_post.get("postExcerpt") or self._is_placeholder_post_title(related_post.get("postTitle", ""))):
                self._schedule_post_copy_enrichment(actor.id, [related_post])
            related_post = {**related_post, "postMatchSource": related_source}
        latest_self_send: bool | None = None
        latest_msg_text = ""
        latest_msg_type = ""
        latest_msg_time = ""
        latest_msg_ts: int | None = None
        if out_list:
            latest = out_list[-1]
            latest_self_send = bool(latest.get("isSelf"))
            latest_msg_text = str(latest.get("text") or "")
            latest_msg_type = str(latest.get("messageType") or "")
            latest_msg_time = str(latest.get("createTime") or "")
            latest_msg_ts = latest.get("timeTs")
            self._save_dm_direction_cache(
                actor.id,
                {
                    (acc.id, session_id): {
                        "last_self_send": latest_self_send,
                        "last_msg": latest_msg_text,
                        "last_msg_type": latest_msg_type,
                        "last_time": latest_msg_time,
                        "last_ts": latest_msg_ts,
                    }
                },
            )

            def _patch_dir(view_entry: dict[str, Any]) -> bool:
                hit = False
                for item in (view_entry.get("items") or []):
                    if (
                        isinstance(item, dict)
                        and str(item.get("account_id") or "") == str(acc.id)
                        and str(item.get("sessionId") or "") == str(session_id)
                    ):
                        item["lastSelfSend"] = latest_self_send
                        item["lastDirection"] = "out" if latest_self_send else "in"
                        item["lastDirectionVerified"] = True
                        item["directionSource"] = "verified_thread"
                        if latest_msg_text:
                            item["lastMessage"] = latest_msg_text
                            item["messageType"] = latest_msg_type
                        if latest_msg_time:
                            item["lastTime"] = latest_msg_time
                        if latest_msg_ts is not None:
                            item["timeTs"] = latest_msg_ts
                        item["unreadCount"] = 0
                        if related_post:
                            merged_rp = self._merge_post_info(item, related_post, platform=plat_val)
                            item["postId"] = merged_rp["postId"]
                            item["postTitle"] = merged_rp["postTitle"]
                            item["postExcerpt"] = merged_rp["postExcerpt"]
                            item["postUrl"] = merged_rp["postUrl"]
                            item["postType"] = merged_rp["postType"]
                            if not item.get("postMatchSource"):
                                item["postMatchSource"] = related_source
                        hit = True
                if hit:
                    view_entry["unread_sig"] = self._unread_signature_from_sessions(view_entry.get("items") or [])
                return hit

            self._mutate_interaction_view_caches(actor.id, "dm_sessions", _patch_dir)
        self._mark_dm_session_read(
            actor.id,
            acc.id,
            session_id,
            latest_msg=(out_list[-1] if out_list else None),
        )
        response_payload = {
            "list": out_list,
            "total": len(out_list),
            "sessionId": session_id,
            "account_id": acc.id,
            "account_nickname": resolved_acc_nick or acc.nickname,
            "peerUid": resolved_peer_uid,
            "peerNickname": resolved_peer_nick,
            "lastSelfSend": latest_self_send,
            "lastDirection": ("out" if latest_self_send is True else ("in" if latest_self_send is False else "")),
            "lastDirectionVerified": latest_self_send is not None,
            "latestMessage": latest_msg_text,
            "latestMessageType": latest_msg_type,
            "latestTime": latest_msg_time,
            "latestTimeTs": latest_msg_ts,
            "relatedPost": related_post,
            "fetched_at": now_bj.strftime("%Y-%m-%d %H:%M:%S"),
        }
        with self._dm_thread_cache_lock:
            if len(self._dm_thread_cache) > 120:
                self._dm_thread_cache.clear()
            self._dm_thread_cache[tkey] = (time.monotonic(), copy.deepcopy(response_payload))
        return response_payload

    def draft_interaction_reply(
        self,
        actor: User,
        account_id: str,
        *,
        comment_id: str | None = None,
        session_id: str | None = None,
        requirement: str = "",
    ) -> dict[str, Any]:
        if not comment_id and not session_id:
            raise HTTPException(422, "请指定 comment_id 或 session_id")
        acc, _ = self._resolve_accessible_account(actor, account_id, write=True)
        args: dict[str, Any] = {"uid": acc.vendor_uid}
        if comment_id:
            args["commentId"] = comment_id
        if session_id:
            args["sessionId"] = session_id
        eff_req = (requirement or "").strip()
        if not eff_req and session_id:
            saved_post = self._lookup_dm_session_post(actor.id, acc.id, session_id)
            if saved_post and (saved_post.get("postTitle") or saved_post.get("postExcerpt")):
                ref_title = str(saved_post.get("postTitle") or "").strip()
                ref_excerpt = str(saved_post.get("postExcerpt") or "").strip()[:220]
                if ref_title and ref_excerpt:
                    eff_req = f"参考关联原帖《{ref_title}》文案：{ref_excerpt}"
                elif ref_title:
                    eff_req = f"参考关联原帖《{ref_title}》"
                else:
                    eff_req = f"参考关联原帖文案：{ref_excerpt}"
        if eff_req:
            args["requirement"] = eff_req
        _, res = self._execute_mcp(
            actor=actor,
            node_id=None,
            account_id=acc.id,
            action_type="draft_reply",
            tool_name="vcat_draft_reply",
            arguments=args,
            requires_rate_limit=False,
        )
        if not res.ok:
            raise HTTPException(502, res.error_message or "生成 AI 回复草稿失败")
        return res.payload if isinstance(res.payload, dict) else {"draft": str(res.payload or "")}

    def reply_comment(self, actor: User, comment_id: str, account_id: str, content: str) -> dict[str, Any]:
        with self.Session() as db:
            self._require_interaction_write(db)
        acc, _ = self._resolve_accessible_account(actor, account_id, write=True)
        _, res = self._call_mcp_routed(
            actor=actor,
            node_id=None,
            account_id=acc.id,
            action_type="reply_comment",
            tool_name="vcat_reply_comment",
            arguments={"commentId": comment_id, "content": content.strip(), "uid": acc.vendor_uid},
            requires_rate_limit=True,
            priority=15,
            ttl_sec=45.0,
        )
        if not res.ok:
            raise HTTPException(502, res.error_message or "回复评论失败")

        def _mark_replied(view_entry: dict[str, Any]) -> bool:
            hit = False
            for item in (view_entry.get("items") or []):
                if (
                    isinstance(item, dict)
                    and str(item.get("commentId") or "") == str(comment_id)
                    and (not item.get("account_id") or str(item.get("account_id")) == str(acc.id))
                ):
                    item["replied"] = True
                    hit = True
            return hit

        self._mutate_interaction_view_caches(actor.id, "comments", _mark_replied)
        self._mark_comment_read(actor.id, acc.id, comment_id)
        return res.payload if isinstance(res.payload, dict) else {"ok": True}

    def like_comment(self, actor: User, comment_id: str, account_id: str, cancel: bool = False) -> dict[str, Any]:
        with self.Session() as db:
            self._require_interaction_write(db)
        acc, _ = self._resolve_accessible_account(actor, account_id, write=True)
        _, res = self._call_mcp_routed(
            actor=actor,
            node_id=None,
            account_id=acc.id,
            action_type="like_comment",
            tool_name="vcat_like_comment",
            arguments={"commentId": comment_id, "uid": acc.vendor_uid, "cancel": cancel},
            requires_rate_limit=True,
            priority=15,
            ttl_sec=45.0,
        )
        if not res.ok:
            raise HTTPException(502, res.error_message or "评论点赞失败")

        def _patch_like(view_entry: dict[str, Any]) -> bool:
            hit = False
            for item in (view_entry.get("items") or []):
                if (
                    isinstance(item, dict)
                    and str(item.get("commentId") or "") == str(comment_id)
                    and (not item.get("account_id") or str(item.get("account_id")) == str(acc.id))
                ):
                    cur = int(item.get("likeCount") or 0)
                    item["likeCount"] = max(0, cur - 1) if cancel else (cur + 1)
                    hit = True
            return hit

        self._mutate_interaction_view_caches(actor.id, "comments", _patch_like)
        return res.payload if isinstance(res.payload, dict) else {"ok": True}

    def top_comment(self, actor: User, comment_id: str, account_id: str) -> dict[str, Any]:
        with self.Session() as db:
            self._require_interaction_write(db)
        acc, _ = self._resolve_accessible_account(actor, account_id, write=True)
        _, res = self._call_mcp_routed(
            actor=actor,
            node_id=None,
            account_id=acc.id,
            action_type="top_comment",
            tool_name="vcat_set_top_comment",
            arguments={"commentId": comment_id, "uid": acc.vendor_uid},
            requires_rate_limit=True,
            priority=15,
            ttl_sec=45.0,
        )
        if not res.ok:
            raise HTTPException(502, res.error_message or "评论置顶失败")
        return res.payload if isinstance(res.payload, dict) else {"ok": True}

    def send_session_message(self, actor: User, session_id: str, account_id: str, text: str) -> dict[str, Any]:
        with self.Session() as db:
            self._require_interaction_write(db)
        acc, _ = self._resolve_accessible_account(actor, account_id, write=True)
        _, res = self._call_mcp_routed(
            actor=actor,
            node_id=None,
            account_id=acc.id,
            action_type="send_message",
            tool_name="vcat_send_message",
            arguments={"sessionId": session_id, "text": text.strip(), "uid": acc.vendor_uid},
            requires_rate_limit=True,
            priority=15,
            ttl_sec=45.0,
        )
        if not res.ok:
            raise HTTPException(502, res.error_message or "发送私信失败")
        now_bj = datetime.now(timezone(timedelta(hours=8)))
        sent_time = now_bj.strftime("%Y-%m-%d %H:%M")
        sent_ts = int(now_bj.timestamp())
        self._mark_dm_session_read(
            actor.id,
            acc.id,
            session_id,
            session_hint={
                "account_id": acc.id,
                "sessionId": session_id,
                "lastMessage": text.strip(),
                "lastTime": sent_time,
                "timeTs": sent_ts,
            },
        )
        self._save_dm_direction_cache(
            actor.id,
            {
                (acc.id, session_id): {
                    "last_self_send": True,
                    "last_msg": text.strip(),
                    "last_time": sent_time,
                    "last_ts": sent_ts,
                }
            },
        )

        def _patch_sent(view_entry: dict[str, Any]) -> bool:
            hit = False
            for item in (view_entry.get("items") or []):
                if (
                    isinstance(item, dict)
                    and str(item.get("account_id") or "") == str(acc.id)
                    and str(item.get("sessionId") or "") == str(session_id)
                ):
                    item["lastMessage"] = text.strip()
                    item["lastSelfSend"] = True
                    item["lastDirection"] = "out"
                    item["lastDirectionVerified"] = True
                    item["directionSource"] = "verified_thread"
                    item["unreadCount"] = 0
                    item["lastTime"] = sent_time
                    item["timeTs"] = sent_ts
                    hit = True
            if hit:
                view_entry["unread_sig"] = self._unread_signature_from_sessions(view_entry.get("items") or [])
            return hit

        self._mutate_interaction_view_caches(actor.id, "dm_sessions", _patch_sent)
        with self._dm_thread_cache_lock:
            self._dm_thread_cache.pop((actor.id, acc.id, session_id), None)
        return res.payload if isinstance(res.payload, dict) else {"ok": True}

    def list_monitors(self, actor: User, node_id: str | None = None) -> dict[str, Any]:
        if actor.role != "admin":
            node_id = self._owned_operation_node(actor, node_id)
            if not node_id:
                return {"list": [], "total": 0}
        _, res = self._execute_mcp(
            actor=actor,
            node_id=node_id,
            account_id=None,
            action_type="list_monitors",
            tool_name="vcat_list_monitor_tasks",
            arguments={"page": 1, "pageSize": 30},
            requires_rate_limit=False,
        )
        if not res.ok:
            raise HTTPException(502, res.error_message or "查询监控任务失败")
        return res.payload if isinstance(res.payload, dict) else {"list": []}

    def toggle_monitor(self, actor: User, monitor_id: int, enabled: bool, node_id: str | None = None) -> dict[str, Any]:
        if actor.role not in ("admin", "leader"):
            raise HTTPException(403, "仅管理员或团队长可启停监控任务")
        if actor.role != "admin":
            node_id = self._owned_operation_node(actor, node_id)
            if not node_id:
                raise HTTPException(409, "请先配对并启动本机执行端（Agent）")
        _, res = self._execute_mcp(
            actor=actor,
            node_id=node_id,
            account_id=None,
            action_type="toggle_monitor",
            tool_name="vcat_set_monitor_status",
            arguments={"id": monitor_id, "enabled": enabled},
            requires_rate_limit=False,
        )
        if not res.ok:
            raise HTTPException(502, res.error_message or "切换监控任务状态失败")
        return res.payload if isinstance(res.payload, dict) else {"ok": True}

    def run_monitor(self, actor: User, monitor_id: int, confirm: bool = False, node_id: str | None = None) -> dict[str, Any]:
        if actor.role not in ("admin", "leader"):
            raise HTTPException(403, "仅管理员或团队长可手动执行监控任务")
        if not confirm:
            raise HTTPException(422, "手动执行监控任务必须二次确认 confirm=true")
        if actor.role != "admin":
            node_id = self._owned_operation_node(actor, node_id)
            if not node_id:
                raise HTTPException(409, "请先配对并启动本机执行端（Agent）")
        _, res = self._execute_mcp(
            actor=actor,
            node_id=node_id,
            account_id=None,
            action_type="run_monitor",
            tool_name="vcat_run_monitor_task",
            arguments={"id": monitor_id},
            requires_rate_limit=True,
        )
        if not res.ok:
            raise HTTPException(502, res.error_message or "执行监控任务失败")
        return res.payload if isinstance(res.payload, dict) else {"ok": True}

    def get_flow_report(
        self,
        actor: User,
        account_id: str | None = None,
        platform: str | None = None,
        node_id: str | None = None,
    ) -> dict[str, Any]:
        args: dict[str, Any] = {"page": 1, "pageSize": 20}
        target_node = node_id
        if account_id:
            acc, _ = self._resolve_accessible_account(actor, account_id)
            args["uid"] = acc.vendor_uid
        if platform:
            args["platform"] = platform
        if actor.role != "admin" and not account_id:
            target_node = self._owned_operation_node(actor, target_node)
            if not target_node:
                return {"list": [], "total": 0}
        _, res = self._execute_mcp(
            actor=actor,
            node_id=target_node,
            account_id=account_id,
            action_type="flow_report",
            tool_name="vcat_get_flow_report",
            arguments=args,
            requires_rate_limit=False,
        )
        if not res.ok:
            raise HTTPException(502, res.error_message or "读取流速监控报告失败")
        payload = res.payload if isinstance(res.payload, dict) else {"list": []}
        cleaned = []
        for item in payload.get("list") or []:
            if isinstance(item, dict):
                row = dict(item)
                for k in ("view", "views", "delta", "increment", "like", "likes", "comment", "comments"):
                    if k in row:
                        row[k] = clean_metric_number(row[k])
                cleaned.append(row)
        return {**payload, "list": cleaned}

    def list_punish_feeds(self, actor: User, account_id: str | None = None) -> dict[str, Any]:
        accs = [a for a in self.list_accounts(actor) if a.get("can_operate_node")]
        if account_id:
            accs = [a for a in accs if a["id"] == account_id]
        if not accs:
            return {"list": [], "total": 0}
        uid_to_acc = {a["vendor_uid"]: a["id"] for a in accs}
        fallback_nid = self._owned_operation_node(actor, None)
        by_node: dict[str, list[str]] = {}
        for a in accs:
            nid = a.get("effective_node_id") or fallback_nid
            if nid:
                by_node.setdefault(nid, []).append(a["vendor_uid"])
        if not by_node:
            return {"list": [], "total": 0}
        items: list[dict[str, Any]] = []
        for nid, uids in by_node.items():
            args: dict[str, Any] = {"page": 1, "pageSize": 30}
            if len(uids) == 1:
                args["uid"] = uids[0]
            _, res = self._execute_mcp(
                actor=actor,
                node_id=nid,
                account_id=account_id,
                action_type="list_punish_feeds",
                tool_name="vcat_list_punish_feeds",
                arguments=args,
                requires_rate_limit=False,
            )
            if res.ok and isinstance(res.payload, dict):
                for raw in res.payload.get("list") or []:
                    if isinstance(raw, dict):
                        v_uid = str(raw.get("uid") or raw.get("accountUid") or "")
                        if v_uid in uids:
                            items.append({**raw, "account_id": uid_to_acc[v_uid]})
                        elif not v_uid and len(uids) == 1:
                            items.append({**raw, "account_id": uid_to_acc[uids[0]]})
        if not account_id:
            self._save_punish_snapshot(actor.id, items)
        return {"list": items, "total": len(items)}

    def _save_punish_snapshot(self, owner_id: str, items: list[dict[str, Any]]) -> None:
        key = f"ops-punish-snapshot-{owner_id}"
        ts = now()
        trimmed = [
            {
                "account_id": item.get("account_id"),
                "exportId": item.get("exportId"),
                "title": item.get("title"),
                "nickname": item.get("nickname"),
                "reason": item.get("reason") or item.get("abnormalReason"),
                "createTime": item.get("createTime"),
                "updated_at": ts,
            }
            for item in items[:30]
            if isinstance(item, dict)
        ]
        try:
            with self.Session() as db:
                row = db.get(Record, key)
                payload = {"items": trimmed, "updated_at": ts}
                if row is None:
                    db.add(Record(id=key, kind="ops_punish_snapshot", owner_id=owner_id, payload=payload))
                else:
                    row.payload = payload
                    row.updated_at = ts
                db.commit()
        except Exception:
            pass

    def hide_punish_post(self, actor: User, account_id: str, export_id: str, confirm: bool = False) -> dict[str, Any]:
        if not confirm:
            raise HTTPException(422, "隐藏异常作品必须二次确认 confirm=true")
        acc, _ = self._resolve_accessible_account(actor, account_id, write=True)
        _, res = self._execute_mcp(
            actor=actor,
            node_id=None,
            account_id=acc.id,
            action_type="hide_punish_post",
            tool_name="vcat_hide_punish_post",
            arguments={"uid": acc.vendor_uid, "exportId": export_id},
            requires_rate_limit=True,
        )
        if not res.ok:
            raise HTTPException(502, res.error_message or "隐藏异常作品失败")
        try:
            with self.Session() as db:
                row = db.get(Record, f"ops-punish-snapshot-{actor.id}")
                if row and isinstance(row.payload, dict):
                    remaining = [
                        it for it in (row.payload.get("items") or [])
                        if str(it.get("exportId") or "") != str(export_id)
                    ]
                    row.payload = {**row.payload, "items": remaining, "updated_at": now()}
                    row.updated_at = now()
                    db.commit()
        except Exception:
            pass
        return res.payload if isinstance(res.payload, dict) else {"ok": True}

    def get_post_trend(
        self,
        actor: User,
        account_id: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> dict[str, Any]:
        args: dict[str, Any] = {}
        node_id = None
        if account_id:
            acc, _ = self._resolve_accessible_account(actor, account_id)
            args["uid"] = acc.vendor_uid
        if start_date:
            args["startDate"] = start_date
        if end_date:
            args["endDate"] = end_date
        if actor.role != "admin" and not account_id:
            return {"daily": []}
        _, res = self._execute_mcp(
            actor=actor,
            node_id=node_id,
            account_id=account_id,
            action_type="post_trend",
            tool_name="vcat_get_post_trend",
            arguments=args,
            requires_rate_limit=False,
        )
        if not res.ok:
            raise HTTPException(502, res.error_message or "读取作品趋势失败")
        payload = res.payload if isinstance(res.payload, dict) else {}
        daily = []
        for row in payload.get("daily") or payload.get("list") or []:
            if isinstance(row, dict):
                r = dict(row)
                for k in ("view", "views", "like", "likes", "comment", "comments", "forward", "forwards", "favorite", "favorites", "fansAdd"):
                    if k in r:
                        r[k] = clean_metric_number(r[k])
                daily.append(r)
        return {**payload, "daily": daily}

    def get_post_daily(
        self,
        actor: User,
        post_id: str,
        start_date: str | None = None,
        end_date: str | None = None,
        days: int | None = None,
    ) -> dict[str, Any]:
        with self.Session() as db:
            p = db.get(PublishedPost, post_id)
            if not p:
                raise HTTPException(404, "作品不存在")
            acc = db.get(PlatformAccount, p.account_id) if p.account_id else None
            nodes = {n.id: n for n in db.scalars(select(ExecutorNode))}
            node = self._resolve_display_node(acc, nodes, actor=actor) if acc else None
            if not self._can_access_post(db, actor, p, acc, node):
                raise HTTPException(403, "无权查看该作品分日数据")
            tz_bj = timezone(timedelta(hours=8))
            today_bj = datetime.now(tz_bj).date()
            pub_dt = _parse_post_time_utc(p.post_time_utc, p.created_at)
            pub_date = pub_dt.astimezone(tz_bj).date() if pub_dt else None
            eff_start = (start_date or "").strip() or None
            eff_end = (end_date or "").strip() or None
            if not eff_start and not eff_end:
                if days is not None:
                    d_val = int(days)
                    if d_val <= 0 and pub_date:
                        if (today_bj - pub_date).days <= 89:
                            eff_start = pub_date.isoformat()
                            eff_end = today_bj.isoformat()
                        else:
                            eff_start = pub_date.isoformat()
                            eff_end = (pub_date + timedelta(days=89)).isoformat()
                    else:
                        span = max(0, min(d_val if d_val > 0 else 89, 89))
                        eff_end = today_bj.isoformat()
                        eff_start = (today_bj - timedelta(days=span)).isoformat()
                elif pub_date:
                    if (today_bj - pub_date).days <= 89:
                        eff_start = min(pub_date, today_bj - timedelta(days=29)).isoformat()
                        if (today_bj - date.fromisoformat(eff_start)).days > 89:
                            eff_start = (today_bj - timedelta(days=89)).isoformat()
                        eff_end = today_bj.isoformat()
                    else:
                        eff_start = pub_date.isoformat()
                        eff_end = (pub_date + timedelta(days=89)).isoformat()
            args: dict[str, Any] = {"postId": p.vendor_post_id, "uid": p.vendor_uid}
            if eff_start:
                args["startDate"] = eff_start
            if eff_end:
                args["endDate"] = eff_end
            account_id = p.account_id
            node_id = node.id if node else None
        _, res = self._call_mcp_routed(
            actor=actor,
            node_id=node_id,
            account_id=account_id,
            action_type="post_daily",
            tool_name="vcat_get_post_daily",
            arguments=args,
            requires_rate_limit=False,
            priority=10,
            ttl_sec=15.0,
            single_flight=True,
        )
        if not res.ok:
            raise HTTPException(502, res.error_message or "读取作品分日数据失败")
        payload = res.payload if isinstance(res.payload, dict) else {"list": []}
        rows = []
        totals = {"view": 0, "like": 0, "comment": 0, "forward": 0, "favorite": 0, "fansAdd": 0}
        for item in payload.get("list") or payload.get("daily") or []:
            if isinstance(item, dict):
                r = dict(item)
                for k in ("view", "views", "like", "likes", "comment", "comments", "forward", "forwards", "favorite", "favorites", "fansAdd"):
                    if k in r:
                        r[k] = clean_metric_number(r[k])
                totals["view"] += int(r.get("view") or r.get("views") or 0)
                totals["like"] += int(r.get("like") or r.get("likes") or 0)
                totals["comment"] += int(r.get("comment") or r.get("comments") or 0)
                totals["forward"] += int(r.get("forward") or r.get("forwards") or 0)
                totals["favorite"] += int(r.get("favorite") or r.get("favorites") or 0)
                totals["fansAdd"] += int(r.get("fansAdd") or 0)
                rows.append(r)
        return {
            **payload,
            "list": rows,
            "totals": totals,
            "dateRange": payload.get("dateRange") or ([eff_start, eff_end] if eff_start and eff_end else None),
        }

    @staticmethod
    def _normalize_post_url_key(url_val: str | None) -> str:
        raw = str(url_val or "").strip()
        if not raw:
            return ""
        try:
            parsed = urlparse(raw)
            host = (parsed.netloc or "").lower()
            path = (parsed.path or "").rstrip("/")
            if host and path:
                return f"{host}{path}"
        except Exception:
            pass
        return raw.split("?", 1)[0].rstrip("/").lower()

    def get_post_detail(
        self,
        actor: User,
        post_id: str,
        *,
        refresh: bool = True,
    ) -> dict[str, Any]:
        with self.Session() as db:
            p = db.get(PublishedPost, post_id)
            if not p:
                raise HTTPException(404, "作品不存在")
            acc = db.get(PlatformAccount, p.account_id) if p.account_id else None
            nodes = {n.id: n for n in db.scalars(select(ExecutorNode))}
            node = self._resolve_display_node(acc, nodes, actor=actor) if acc else None
            if not self._can_access_post(db, actor, p, acc, node):
                raise HTTPException(403, "无权查看该作品详情")
            snap = db.scalar(
                select(MetricSnapshot)
                .where(MetricSnapshot.subject_type == "post", MetricSnapshot.subject_id == p.id)
                .order_by(MetricSnapshot.observed_date.desc())
            )
            acc_owner = (acc.owner_user_id or acc.bound_by) if acc else None
            can_operate_node = bool(
                actor.role == "admin"
                or (acc_owner and acc_owner == actor.id)
                or (node and node.owner_user_id == actor.id)
            )
            allow_write = bool(self._settings(db).get("executor", {}).get("allow_interaction_write", False))
            matched_target_id = p.target_id
            if not matched_target_id and p.vendor_post_id:
                attempt_q = select(PublishAttempt).where(PublishAttempt.platform_post_id == str(p.vendor_post_id)).order_by(PublishAttempt.created_at.desc())
                for cand_att in db.scalars(attempt_q):
                    cand_target = db.get(PublishTarget, cand_att.target_id)
                    if cand_target and (not p.account_id or cand_target.account_id == p.account_id):
                        matched_target_id = cand_target.id
                        break
            target_obj = db.get(PublishTarget, matched_target_id) if matched_target_id else None
            target_attempts = (
                list(
                    db.scalars(
                        select(PublishAttempt)
                        .where(PublishAttempt.target_id == target_obj.id)
                        .order_by(PublishAttempt.attempt_no.desc(), PublishAttempt.created_at.desc())
                    )
                )
                if target_obj
                else []
            )
            post_info: dict[str, Any] = {
                "id": p.id,
                "platform": p.platform,
                "platform_name": PLATFORM_CN_MAP.get(p.platform, p.platform),
                "account_id": p.account_id,
                "account_nickname": (acc.nickname if acc else None) or p.vendor_uid,
                "vendor_uid": p.vendor_uid,
                "vendor_post_id": p.vendor_post_id,
                "ip_id": p.ip_id,
                "draft_id": p.draft_id,
                "target_id": matched_target_id,
                "title": p.title or "",
                "desc": p.desc or "",
                "cover_url": p.cover_url or "",
                "url": p.url or "",
                "visibility": p.visibility,
                "publish_status": p.publish_status,
                "status_text": "已发布" if p.publish_status == "published" else str(p.publish_status or ""),
                "post_type": "",
                "post_time": p.post_time_utc,
                "last_synced_at": p.last_synced_at,
                "updated_at": p.updated_at,
                "show": None,
                "views": snap.views if snap else None,
                "likes": snap.likes if snap else None,
                "comments": snap.comments if snap else None,
                "forwards": snap.forwards if snap else None,
                "favorites": snap.favorites if snap else None,
                "fans_add": snap.fans_add if snap else None,
                "full_view_rate": snap.full_view_rate if snap else None,
                "avg_view_sec": snap.avg_view_sec if snap else None,
                "punish_reason": None,
                "can_operate_node": can_operate_node,
            }
            node_id = node.id if node else None
            account_id = p.account_id
            vendor_post_id = p.vendor_post_id
            vendor_uid = p.vendor_uid

        remote_notice = ""
        if refresh and vendor_post_id and vendor_uid:
            try:
                _, res = self._call_mcp_routed(
                    actor=actor,
                    node_id=node_id,
                    account_id=account_id,
                    action_type="get_post",
                    tool_name="vcat_get_post",
                    arguments={"postId": vendor_post_id, "uid": vendor_uid},
                    requires_rate_limit=False,
                    priority=10,
                    ttl_sec=15.0,
                    single_flight=True,
                )
                if res.ok and isinstance(res.payload, dict):
                    rp = res.payload
                    if rp.get("title"):
                        post_info["title"] = str(rp["title"])
                    if rp.get("desc") is not None:
                        post_info["desc"] = str(rp.get("desc") or "")
                    if rp.get("cover"):
                        post_info["cover_url"] = str(rp["cover"])
                    if rp.get("url"):
                        post_info["url"] = str(rp["url"])
                    if rp.get("postType"):
                        post_info["post_type"] = str(rp["postType"])
                    if rp.get("statusText"):
                        post_info["status_text"] = str(rp["statusText"])
                    if rp.get("publishStatus"):
                        post_info["publish_status"] = str(rp["publishStatus"])
                    if rp.get("postTime"):
                        post_info["post_time"] = str(rp["postTime"])
                    if rp.get("updatedAt"):
                        post_info["updated_at"] = str(rp["updatedAt"])
                    if rp.get("punishReason") or rp.get("punish_reason"):
                        post_info["punish_reason"] = str(rp.get("punishReason") or rp.get("punish_reason"))
                    for r_key, target_key in (
                        ("show", "show"),
                        ("view", "views"),
                        ("like", "likes"),
                        ("comment", "comments"),
                        ("forward", "forwards"),
                        ("favorite", "favorites"),
                        ("fansAdd", "fans_add"),
                        ("fullView", "full_view_rate"),
                        ("viewTime", "avg_view_sec"),
                    ):
                        if r_key in rp and rp.get(r_key) is not None:
                            cleaned = clean_metric_number(rp.get(r_key))
                            if cleaned is not None:
                                post_info[target_key] = cleaned
                    # Opportunistically backfill missing metadata on PublishedPost
                    try:
                        with self.Session() as db:
                            db_post = db.get(PublishedPost, post_id)
                            if db_post:
                                changed = False
                                if post_info["cover_url"] and not db_post.cover_url:
                                    db_post.cover_url = post_info["cover_url"]
                                    changed = True
                                if post_info["desc"] and not db_post.desc:
                                    db_post.desc = post_info["desc"]
                                    changed = True
                                if post_info["url"] and not db_post.url:
                                    db_post.url = post_info["url"]
                                    changed = True
                                if changed:
                                    db_post.updated_at = now()
                                    db.commit()
                    except Exception:
                        pass
                elif not res.ok:
                    remote_notice = self._clean_vcat_sync_error(res.error_message, "实时刷新作品详情失败，已展示本地同步快照")
            except HTTPException as exc:
                remote_notice = str(exc.detail or "实时刷新作品详情失败，已展示本地同步快照")
            except Exception:
                remote_notice = "实时刷新作品详情失败，已展示本地同步快照"

        if target_obj:
            timeline = self.get_target_timeline(actor, target_obj.id)
            attempts_out = [
                {
                    "id": a.id,
                    "attempt_no": a.attempt_no,
                    "state": a.state,
                    "node_id": a.node_id,
                    "node_name": a.node_name_snapshot or "",
                    "vendor_local_id": a.vendor_local_id,
                    "vendor_draft_id": a.vendor_draft_id,
                    "vendor_batch_name": a.vendor_batch_name,
                    "platform_post_id": a.platform_post_id,
                    "evidence_url": a.evidence_url,
                    "remote_status": a.remote_status,
                    "verification_status": a.verification_status,
                    "verification_detail": a.verification_detail,
                    "error_class": a.error_class,
                    "error_message": a.error_message,
                    "created_at": a.created_at,
                    "updated_at": a.updated_at,
                    "last_verified_at": a.last_verified_at,
                }
                for a in target_attempts
            ]
            publish_task: dict[str, Any] = {
                "source": "managed_task",
                "target_id": target_obj.id,
                "schedule_id": target_obj.schedule_id,
                "draft_id": target_obj.draft_id,
                "content_type": target_obj.content_type,
                "execution_mode": target_obj.execution_mode,
                "schedule_mode": target_obj.schedule_mode,
                "status": target_obj.status,
                "planned_at_utc": target_obj.planned_at_utc,
                "draft_pushed_at_utc": target_obj.draft_pushed_at_utc,
                "published_at_utc": target_obj.published_at_utc,
                "item": timeline.get("item"),
                "content": timeline.get("content"),
                "attempts": attempts_out,
                "events": timeline.get("events") or [],
            }
        else:
            timeline = self.get_post_timeline(actor, post_id)
            publish_task = {
                "source": "synced_external",
                "target_id": None,
                "schedule_id": None,
                "draft_id": post_info.get("draft_id"),
                "content_type": post_info.get("post_type") or "",
                "execution_mode": None,
                "schedule_mode": None,
                "status": post_info.get("publish_status"),
                "planned_at_utc": None,
                "draft_pushed_at_utc": None,
                "published_at_utc": post_info.get("post_time"),
                "item": timeline.get("item"),
                "content": timeline.get("content"),
                "attempts": [],
                "events": timeline.get("events") or [],
            }

        return {
            "post": post_info,
            "publish_task": publish_task,
            "allow_interaction_write": allow_write,
            "notice": remote_notice,
        }

    def list_post_comments(
        self,
        actor: User,
        post_id: str,
        *,
        days: int = 90,
        limit: int = 50,
        include_author: bool = True,
    ) -> dict[str, Any]:
        days_clamped = max(0, min(int(days or 0), 365))
        limit_clamped = max(1, min(int(limit or 50), 100))
        tz_bj = timezone(timedelta(hours=8))
        now_bj = datetime.now(tz_bj)
        with self.Session() as db:
            p = db.get(PublishedPost, post_id)
            if not p:
                raise HTTPException(404, "作品不存在")
            acc = db.get(PlatformAccount, p.account_id) if p.account_id else None
            nodes = {n.id: n for n in db.scalars(select(ExecutorNode))}
            node = self._resolve_display_node(acc, nodes, actor=actor) if acc else None
            if not self._can_access_post(db, actor, p, acc, node):
                raise HTTPException(403, "无权查看该作品评论")
            snap = db.scalar(
                select(MetricSnapshot)
                .where(MetricSnapshot.subject_type == "post", MetricSnapshot.subject_id == p.id)
                .order_by(MetricSnapshot.observed_date.desc())
            )
            allow_write = bool(self._settings(db).get("executor", {}).get("allow_interaction_write", False))
            post_comment_count = snap.comments if snap else None
            vendor_uid = str(p.vendor_uid or (acc.vendor_uid if acc else "") or "").strip()
            vendor_post_id = str(p.vendor_post_id or "").strip()
            post_title = str(p.title or "").strip()
            post_url_key = self._normalize_post_url_key(p.url)
            pub_dt = _parse_post_time_utc(p.post_time_utc, p.created_at)
            pub_date = pub_dt.astimezone(tz_bj).date() if pub_dt else None
            node_id = node.id if node else None
            account_id = p.account_id
            platform_code = p.platform
            acc_nickname = (acc.nickname if acc else None) or vendor_uid

        if not node_id or not vendor_uid:
            return {
                "post_id": post_id,
                "list": [],
                "total": 0,
                "post_comment_count": post_comment_count,
                "days": days_clamped,
                "limit": limit_clamped,
                "include_author": bool(include_author),
                "date_range": None,
                "allow_interaction_write": allow_write,
                "fetched_at": now_bj.strftime("%Y-%m-%d %H:%M:%S"),
                "notice": "该作品未绑定可用的本机执行节点或平台账号，暂无法拉取评论内容。",
                "diagnostic_notice": "",
            }

        # Build 1 window for 7/30/90 days, or up to 4 rolling 89-day windows back to pub_date for days=0
        today_bj = now_bj.date()
        windows: list[tuple[str, str]] = []
        if days_clamped == 0:
            cursor_end = today_bj
            min_floor = pub_date if pub_date else (today_bj - timedelta(days=359))
            for _ in range(4):
                w_start = max(min_floor, cursor_end - timedelta(days=89))
                windows.append((w_start.isoformat(), cursor_end.isoformat()))
                if w_start <= min_floor:
                    break
                cursor_end = w_start - timedelta(days=1)
        else:
            span = 0 if days_clamped == 1 else min(days_clamped, 89)
            w_start = today_bj - timedelta(days=span)
            windows.append((w_start.isoformat(), today_bj.isoformat()))

        matched: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        total_account_comments = 0
        errors: list[str] = []
        queried_start = windows[-1][0]
        queried_end = windows[0][1]

        def _matches_this_post(raw_item: dict[str, Any], direct_post: dict[str, str]) -> bool:
            raw_pid = str(direct_post.get("postId") or "").strip()
            if vendor_post_id and raw_pid:
                return raw_pid == vendor_post_id
            raw_url_key = self._normalize_post_url_key(direct_post.get("postUrl"))
            if post_url_key and raw_url_key:
                return raw_url_key == post_url_key
            raw_title = str(direct_post.get("postTitle") or "").strip()
            if post_title and raw_title:
                return raw_title == post_title
            return False

        for w_start, w_end in windows:
            queried_start = w_start
            rows, err, _scoped, _meta = self._query_vcat_interaction_list(
                actor=actor,
                node_id=node_id,
                account_id=account_id,
                uids=[vendor_uid],
                platform_code=platform_code,
                action_type="list_comments",
                tool_name="vcat_list_comments",
                days=days_clamped,
                now_bj=now_bj,
                priority=25,
                ttl_sec=25.0,
                single_flight=True,
                page_size=min(100, max(limit_clamped, 50)),
                include_author=bool(include_author),
                start_date=w_start,
                end_date=w_end,
            )
            if err:
                errors.append(err)
                break
            total_account_comments += len(rows)
            for raw in rows:
                if not isinstance(raw, dict):
                    continue
                direct_post = self._extract_direct_post_info(raw, platform=platform_code)
                if not _matches_this_post(raw, direct_post):
                    continue
                cid = str(raw.get("commentId") or raw.get("comment_id") or raw.get("cid") or raw.get("id") or "")
                dedup_k = f"{account_id or ''}:{cid}" if cid else ""
                if dedup_k and dedup_k in seen_ids:
                    continue
                if dedup_k:
                    seen_ids.add(dedup_k)
                content_txt, msg_type = self._format_interaction_content(
                    raw.get("content") or raw.get("text") or raw.get("comment") or raw.get("commentText") or raw.get("comment_content") or raw.get("body"),
                    raw,
                )
                commenter_nick = self._extract_nested_name(
                    raw,
                    ("nickname", "nickName", "userName", "user_name", "commenterName", "fromNickname", "fromUserName", "authorName"),
                    ("user", "commenter", "from", "fromUser", "author"),
                )
                replied_flag = None
                for rk in ("replied", "isReplied", "is_replied", "hasAuthorReply", "has_author_reply"):
                    if raw.get(rk) is not None:
                        replied_flag = raw.get(rk)
                        break
                if replied_flag is None:
                    r_stat = str(raw.get("replyStatus") or raw.get("status") or "").strip().lower()
                    replied_flag = r_stat in ("1", "replied", "done", "true") or int(raw.get("replyCount") or raw.get("reply_count") or 0) > 0
                c_time, c_ts = self._parse_interaction_timestamp(
                    raw.get("createTime") or raw.get("create_time") or raw.get("commentTime") or raw.get("comment_time") or raw.get("time") or raw.get("createdAt") or raw.get("timestamp"),
                    now_bj=now_bj,
                )
                try:
                    like_raw = raw.get("likeCount")
                    if like_raw is None:
                        for lk in ("like_count", "likes", "like", "diggCount"):
                            if raw.get(lk) is not None:
                                like_raw = raw[lk]
                                break
                    like_count = int(like_raw or 0)
                except (TypeError, ValueError):
                    like_count = 0
                is_author_flag = bool(
                    self._parse_bool_flag(raw.get("isAuthor"))
                    or self._parse_bool_flag(raw.get("is_author"))
                    or self._parse_bool_flag(raw.get("fromAuthor"))
                    or self._parse_bool_flag(raw.get("selfComment"))
                )
                matched.append(
                    {
                        **raw,
                        "commentId": cid or raw.get("commentId"),
                        "content": content_txt,
                        "messageType": msg_type,
                        "nickname": commenter_nick,
                        "replied": bool(replied_flag),
                        "isAuthor": is_author_flag,
                        "likeCount": like_count,
                        "createTime": c_time,
                        "timeTs": c_ts,
                        "postId": vendor_post_id,
                        "postTitle": post_title,
                        "account_id": account_id,
                        "account_nickname": acc_nickname,
                        "platform": platform_code,
                        "platform_name": PLATFORM_CN_MAP.get(platform_code, platform_code),
                    }
                )
            if len(matched) >= limit_clamped:
                break

        matched.sort(key=lambda x: (x.get("timeTs") is None, -(x.get("timeTs") or 0)))
        matched = matched[:limit_clamped]
        diagnostic_notice = ""
        if not matched and not errors:
            if post_comment_count and int(post_comment_count) > 0:
                diagnostic_notice = (
                    f"平台指标显示该作品共有 {int(post_comment_count)} 条评论，但本机发布端评论库在 {queried_start} ~ {queried_end} 暂未同步到具体评论内容。"
                    f"因发布端接口仅查询本机已同步的评论，请先在本机发布端客户端进入该账号的评论页完成一次同步后，再点击「重新拉取评论」。"
                )
            elif total_account_comments > 0:
                diagnostic_notice = f"在 {queried_start} ~ {queried_end} 内未找到归属本作品的评论（同账号其他作品有评论）。"
            else:
                diagnostic_notice = f"在 {queried_start} ~ {queried_end} 内该作品暂无评论记录。"

        return {
            "post_id": post_id,
            "list": matched,
            "total": len(matched),
            "post_comment_count": post_comment_count,
            "days": days_clamped,
            "limit": limit_clamped,
            "include_author": bool(include_author),
            "date_range": [queried_start, queried_end],
            "allow_interaction_write": allow_write,
            "fetched_at": now_bj.strftime("%Y-%m-%d %H:%M:%S"),
            "notice": errors[0] if errors else "",
            "diagnostic_notice": diagnostic_notice,
        }

    def update_post_visibility(
        self,
        actor: User,
        post_id: str,
        *,
        visible: int,
        confirm: bool = False,
    ) -> dict[str, Any]:
        if not confirm:
            raise HTTPException(422, "修改作品可见性必须二次确认 confirm=true")
        with self.Session() as db:
            p = db.get(PublishedPost, post_id)
            if not p:
                raise HTTPException(404, "作品不存在")
            acc = db.get(PlatformAccount, p.account_id) if p.account_id else None
            nodes = {n.id: n for n in db.scalars(select(ExecutorNode))}
            node = self._resolve_display_node(acc, nodes, actor=actor) if acc else None
            if not self._can_access_post(db, actor, p, acc, node, write=True):
                raise HTTPException(403, "无权修改该作品可见性")
            vendor_post_id = p.vendor_post_id
            vendor_uid = p.vendor_uid
            account_id = p.account_id
        _, res = self._execute_mcp(
            actor=actor,
            node_id=None,
            account_id=account_id,
            action_type="update_post_visibility",
            tool_name="vcat_create_update_visible_single_task",
            arguments={"postIds": [vendor_post_id], "uid": vendor_uid, "visible": int(visible)},
            requires_rate_limit=True,
        )
        if not res.ok:
            raise HTTPException(502, res.error_message or "修改作品可见性失败")
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            p = db.get(PublishedPost, post_id)
            if p:
                p.visibility = "仅自己可见" if int(visible) == 1 else ("公开" if int(visible) == 0 else str(visible))
                p.updated_at = now()
            db.commit()
        return res.payload if isinstance(res.payload, dict) else {"ok": True, "visibility": visible}

    def set_account_remark(self, actor: User, account_id: str, remark: str) -> dict[str, Any]:
        acc, _ = self._resolve_accessible_account(actor, account_id, write=True)
        _, res = self._execute_mcp(
            actor=actor,
            node_id=None,
            account_id=acc.id,
            action_type="set_account_remark",
            tool_name="vcat_set_account_remark",
            arguments={"uid": acc.vendor_uid, "remark": remark},
            requires_rate_limit=True,
        )
        if not res.ok:
            raise HTTPException(502, res.error_message or "设置账号备注失败")
        return res.payload if isinstance(res.payload, dict) else {"ok": True}

    def list_duplicate_accounts(self, actor: User, node_id: str | None = None) -> dict[str, Any]:
        if actor.role != "admin":
            raise HTTPException(403, "仅管理员可检查重复账号")
        if actor.role != "admin":
            node_id = self._owned_operation_node(actor, node_id)
            if not node_id:
                return {"list": [], "total": 0}
        _, res = self._execute_mcp(
            actor=actor,
            node_id=node_id,
            account_id=None,
            action_type="list_duplicate_accounts",
            tool_name="vcat_list_duplicate_accounts",
            arguments={},
            requires_rate_limit=False,
        )
        if not res.ok:
            raise HTTPException(502, res.error_message or "检查重复账号失败")
        return res.payload if isinstance(res.payload, dict) else {"groups": []}

    def dedupe_accounts(self, actor: User, *, confirm: bool = False, uids: list[str] | None = None, node_id: str | None = None) -> dict[str, Any]:
        if actor.role != "admin":
            raise HTTPException(403, "仅管理员可执行账号去重")
        if not confirm:
            raise HTTPException(422, "执行账号去重必须二次确认 confirm=true")
        args: dict[str, Any] = {"confirm": True}
        if uids:
            args["uids"] = uids
        _, res = self._execute_mcp(
            actor=actor,
            node_id=node_id,
            account_id=None,
            action_type="dedupe_accounts",
            tool_name="vcat_dedupe_accounts",
            arguments=args,
            requires_rate_limit=True,
        )
        if not res.ok:
            raise HTTPException(502, res.error_message or "账号去重失败")
        return res.payload if isinstance(res.payload, dict) else {"ok": True}

    # ---------- Publish Calendar & Lifecycle Timeline ----------

    @staticmethod
    def _to_bj_parts(utc_iso: str | None) -> tuple[str | None, str | None, str | None]:
        dt = _parse_iso(utc_iso)
        if not dt:
            return None, None, None
        bj = dt.astimezone(SHANGHAI_TZ)
        return bj.date().isoformat(), bj.strftime("%H:%M"), bj.strftime("%Y-%m-%d %H:%M")

    def _build_target_calendar_item(
        self,
        db,
        actor: User,
        t: PublishTarget,
        attempts: list[PublishAttempt],
        acc: PlatformAccount | None,
        sched: Record | None,
        matched_post: PublishedPost | None,
        post_snap: MetricSnapshot | None,
    ) -> dict[str, Any]:
        latest_att = attempts[0] if attempts else None
        draft_att = next((a for a in attempts if a.vendor_draft_id), None)
        snap = t.approved_snapshot_json or {}
        planned_date_bj, planned_time_bj, planned_at_bj = self._to_bj_parts(t.planned_at_utc)
        _, _, prepublish_at_bj = self._to_bj_parts(t.prepublish_at_utc)
        _, _, draft_pushed_at_bj = self._to_bj_parts(t.draft_pushed_at_utc)
        _, _, published_at_bj = self._to_bj_parts(t.published_at_utc)
        cal_status = _calendar_status_for(t, latest_att)
        can_write = self._can_access_target(db, actor, t, write=True)
        vcat_draft_id = t.vcat_draft_id or (draft_att.vendor_draft_id if draft_att else None) or (latest_att.vendor_draft_id if latest_att else None)
        latest_state = latest_att.state if latest_att else t.status
        can_reschedule = bool(
            can_write
            and live_record(sched, "schedules")
            and latest_state in ("QUEUED", "DRAFT_PUSHED")
        )
        can_retry_draft = bool(
            can_write
            and live_record(sched, "schedules")
            and t.last_error_stage == "draft"
            and latest_state in ("REJECTED", "RETRYABLE_FAILED", "WAITING_CLIENT_ONLINE", "MISSED")
            and not vcat_draft_id
        )
        metrics = None
        if post_snap:
            metrics = {
                "views": post_snap.views,
                "likes": post_snap.likes,
                "comments": post_snap.comments,
                "forwards": post_snap.forwards,
                "favorites": post_snap.favorites,
            }
        content_type = t.content_type or snap.get("content_type") or ("wechat_draft" if t.platform == "GongZhongHao" else "video")
        images = snap.get("images") or []
        return {
            "id": f"target:{t.id}",
            "item_kind": "scheduled_target",
            "source_label": "排期发布",
            "target_id": t.id,
            "schedule_id": t.schedule_id,
            "attempt_id": latest_att.id if latest_att else None,
            "post_id": matched_post.id if matched_post else None,
            "draft_id": t.draft_id,
            "ip_id": t.ip_id,
            "title": snap.get("title") or (sched.payload.get("title") if sched else None) or "未命名发布任务",
            "platform": t.platform,
            "platform_name": PLATFORM_CN_MAP.get(t.platform, t.platform),
            "content_type": content_type,
            "video_storage_mode": snap.get("video_storage_mode") or ("local_path" if snap.get("video_local_path") else "server"),
            "image_count": len(images) if isinstance(images, list) else 0,
            "tags": snap.get("tags") or [],
            "account_id": t.account_id,
            "account_nickname": acc.nickname if acc else "",
            "schedule_mode": t.schedule_mode or "auto_publish",
            "execution_mode": t.execution_mode,
            "schedule_owner": t.schedule_owner,
            "calendar_status": cal_status,
            "raw_state": latest_state,
            "planned_at_utc": t.planned_at_utc,
            "planned_date_bj": planned_date_bj,
            "planned_time_bj": planned_time_bj,
            "planned_at_bj": planned_at_bj,
            "prepublish_lead_minutes": t.prepublish_lead_minutes if t.prepublish_lead_minutes is not None else 120,
            "prepublish_at_utc": t.prepublish_at_utc,
            "prepublish_at_bj": prepublish_at_bj,
            "draft_pushed_at_utc": t.draft_pushed_at_utc,
            "draft_pushed_at_bj": draft_pushed_at_bj,
            "published_at_utc": t.published_at_utc,
            "published_at_bj": published_at_bj,
            "vcat_draft_id": vcat_draft_id,
            "published_post_url": (matched_post.url if matched_post and matched_post.url else None) or (latest_att.evidence_url if latest_att else None),
            "error_message": latest_att.error_message if latest_att else None,
            "last_error_stage": t.last_error_stage,
            "verification_detail": latest_att.verification_detail if latest_att else None,
            "metrics": metrics,
            "can_reschedule": can_reschedule,
            "can_retry_draft": can_retry_draft,
            "created_at": t.created_at,
        }

    def _build_imported_post_calendar_item(
        self,
        p: PublishedPost,
        acc: PlatformAccount | None,
        post_snap: MetricSnapshot | None,
        post_dt_utc: datetime,
    ) -> dict[str, Any]:
        post_utc_iso = post_dt_utc.astimezone(timezone.utc).isoformat()
        bj = post_dt_utc.astimezone(SHANGHAI_TZ)
        date_bj = bj.date().isoformat()
        time_bj = bj.strftime("%H:%M")
        at_bj = bj.strftime("%Y-%m-%d %H:%M")
        st_low = (p.publish_status or "").lower()
        cal_status = "failed" if any(k in st_low for k in ("fail", "reject", "error", "违规", "失败")) else "published"
        metrics = None
        if post_snap:
            metrics = {
                "views": post_snap.views,
                "likes": post_snap.likes,
                "comments": post_snap.comments,
                "forwards": post_snap.forwards,
                "favorites": post_snap.favorites,
            }
        return {
            "id": f"post:{p.id}",
            "item_kind": "imported_post",
            "source_label": "发布端导入",
            "target_id": None,
            "schedule_id": None,
            "attempt_id": None,
            "post_id": p.id,
            "draft_id": p.draft_id,
            "ip_id": p.ip_id or (acc.ip_id if acc else None),
            "title": p.title or p.vendor_post_id or "导入作品",
            "platform": p.platform,
            "platform_name": PLATFORM_CN_MAP.get(p.platform, p.platform),
            "content_type": "video",
            "video_storage_mode": None,
            "image_count": 0,
            "tags": [],
            "account_id": p.account_id,
            "account_nickname": acc.nickname if acc else p.vendor_uid,
            "schedule_mode": "imported",
            "execution_mode": "imported",
            "schedule_owner": "platform",
            "calendar_status": cal_status,
            "raw_state": p.publish_status or "published",
            "planned_at_utc": post_utc_iso,
            "planned_date_bj": date_bj,
            "planned_time_bj": time_bj,
            "planned_at_bj": at_bj,
            "prepublish_lead_minutes": None,
            "prepublish_at_utc": None,
            "prepublish_at_bj": None,
            "draft_pushed_at_utc": None,
            "draft_pushed_at_bj": None,
            "published_at_utc": post_utc_iso,
            "published_at_bj": at_bj,
            "vcat_draft_id": None,
            "published_post_url": p.url,
            "error_message": None,
            "last_error_stage": None,
            "verification_detail": f"从本机发布端同步导入作品（{p.publish_status or 'published'}）",
            "metrics": metrics,
            "can_reschedule": False,
            "can_retry_draft": False,
            "created_at": p.created_at,
        }

    def get_calendar_filters(self, actor: User, ip_id: str = "") -> dict[str, Any]:
        with self.Session() as db:
            if ip_id:
                require_ip(db, actor, ip_id)
            all_accounts = list(db.scalars(select(PlatformAccount).where(PlatformAccount.active == True).order_by(PlatformAccount.created_at.desc())))
            nodes = {n.id: n for n in db.scalars(select(ExecutorNode))}
            visible_accounts = []
            for acc in all_accounts:
                if ip_id and acc.ip_id != ip_id:
                    continue
                node = self._resolve_display_node(acc, nodes, actor=actor)
                if not self._can_access_account(db, actor, acc, node):
                    continue
                visible_accounts.append({
                    "id": acc.id,
                    "nickname": acc.nickname,
                    "vendor_uid": acc.vendor_uid,
                    "platform": acc.platform,
                    "platform_name": PLATFORM_CN_MAP.get(acc.platform, acc.platform),
                    "ip_id": acc.ip_id,
                    "node_id": acc.node_id,
                    "account_status": acc.account_status or "active",
                    "login_status": _clean_legacy_login_status(acc.login_status),
                })
            return {
                "accounts": visible_accounts,
            }

    def list_calendar_items(
        self,
        actor: User,
        *,
        start_date: str,
        end_date: str,
        ip_id: str = "",
        account_id: str = "",
        status: str = "",
    ) -> dict[str, Any]:
        try:
            start_d = datetime.strptime(start_date, "%Y-%m-%d").date()
            end_d = datetime.strptime(end_date, "%Y-%m-%d").date()
        except ValueError:
            raise HTTPException(422, "日期范围格式须为 YYYY-MM-DD") from None
        if end_d < start_d or (end_d - start_d).days > 93:
            raise HTTPException(422, "日历查询范围须为合法区间且不超过 93 天")

        with self.Session() as db:
            if ip_id:
                require_ip(db, actor, ip_id)
            accounts = {a.id: a for a in db.scalars(select(PlatformAccount))}
            nodes = {n.id: n for n in db.scalars(select(ExecutorNode))}
            schedules = {s.id: s for s in db.scalars(select(Record).where(Record.kind == "schedules"))}
            attempts_by_target: dict[str, list[PublishAttempt]] = {}
            for att in db.scalars(select(PublishAttempt).order_by(PublishAttempt.attempt_no.desc(), PublishAttempt.updated_at.desc())):
                attempts_by_target.setdefault(att.target_id, []).append(att)

            posts = list(db.scalars(select(PublishedPost)))
            post_snaps: dict[str, MetricSnapshot] = {}
            for s in db.scalars(
                select(MetricSnapshot)
                .where(MetricSnapshot.subject_type == "post")
                .order_by(MetricSnapshot.observed_date.asc())
            ):
                post_snaps[s.subject_id] = s

            posts_by_target: dict[str, PublishedPost] = {}
            posts_by_vendor: dict[tuple[str, str], PublishedPost] = {}
            posts_by_url: dict[str, PublishedPost] = {}
            for p in posts:
                if p.target_id:
                    posts_by_target[p.target_id] = p
                if p.account_id and p.vendor_post_id:
                    posts_by_vendor[(p.account_id, p.vendor_post_id)] = p
                if p.url:
                    posts_by_url[p.url] = p

            matched_post_ids: set[str] = set()
            all_items: list[dict[str, Any]] = []

            for t in db.scalars(select(PublishTarget).order_by(PublishTarget.planned_at_utc.asc())):
                atts = attempts_by_target.get(t.id, [])
                latest_att = atts[0] if atts else None
                matched_post = posts_by_target.get(t.id)
                if not matched_post and latest_att and latest_att.platform_post_id and t.account_id:
                    matched_post = posts_by_vendor.get((t.account_id, str(latest_att.platform_post_id)))
                if not matched_post and latest_att and latest_att.evidence_url:
                    matched_post = posts_by_url.get(latest_att.evidence_url)
                if matched_post:
                    matched_post_ids.add(matched_post.id)

                if t.status == "CANCELLED" or (latest_att and latest_att.state == "CANCELLED"):
                    continue
                sched = schedules.get(t.schedule_id)
                if not live_record(sched, "schedules"):
                    continue
                if not self._can_access_target(db, actor, t):
                    continue
                if ip_id and t.ip_id != ip_id:
                    continue
                if account_id and t.account_id != account_id:
                    continue
                acc = accounts.get(t.account_id)
                date_bj, _, _ = self._to_bj_parts(t.planned_at_utc)
                if not date_bj or date_bj < start_date or date_bj > end_date:
                    continue
                post_snap = post_snaps.get(matched_post.id) if matched_post else None
                all_items.append(
                    self._build_target_calendar_item(db, actor, t, atts, acc, sched, matched_post, post_snap)
                )

            for p in posts:
                if p.id in matched_post_ids:
                    continue
                acc = accounts.get(p.account_id) if p.account_id else None
                node = self._resolve_display_node(acc, nodes, actor=actor) if acc else None
                if not self._can_access_post(db, actor, p, acc, node):
                    continue
                eff_ip_id = p.ip_id or (acc.ip_id if acc else None)
                if ip_id and eff_ip_id != ip_id:
                    continue
                if account_id and p.account_id != account_id:
                    continue
                dt_utc = _parse_post_time_utc(p.post_time_utc, p.created_at)
                if dt_utc is None:
                    continue
                date_bj = dt_utc.astimezone(SHANGHAI_TZ).date().isoformat()
                if date_bj < start_date or date_bj > end_date:
                    continue
                all_items.append(
                    self._build_imported_post_calendar_item(p, acc, post_snaps.get(p.id), dt_utc)
                )

            summary = {"pending": 0, "draft_ready": 0, "published": 0, "failed": 0, "total": len(all_items)}
            for it in all_items:
                st = it["calendar_status"]
                if st in summary:
                    summary[st] += 1

            allowed_statuses = {s.strip() for s in status.split(",") if s.strip()} if status else set()
            valid_statuses = {"pending", "draft_ready", "published", "failed"}
            if allowed_statuses and not allowed_statuses <= valid_statuses:
                raise HTTPException(422, "无效的任务状态筛选参数")
            filtered = [it for it in all_items if not allowed_statuses or it["calendar_status"] in allowed_statuses]
            filtered.sort(key=lambda it: (it.get("planned_at_utc") or "", it.get("created_at") or ""))
            return {
                "start_date": start_date,
                "end_date": end_date,
                "summary": summary,
                "items": filtered,
            }

    def reschedule_target(
        self,
        actor: User,
        target_id: str,
        *,
        planned_at: str | None = None,
        planned_at_bj: str | None = None,
        source: str = "manual_input",
    ) -> dict[str, Any]:
        if source not in ("drag_drop", "manual_input"):
            raise HTTPException(422, "改期来源仅支持 drag_drop 或 manual_input")
        new_dt_utc: datetime | None = None
        if planned_at:
            dt = _parse_iso(planned_at)
            if dt and ("+" in planned_at or "Z" in planned_at or "-" in planned_at[10:]):
                new_dt_utc = dt.astimezone(timezone.utc)
        if new_dt_utc is None and planned_at_bj:
            cleaned = planned_at_bj.strip().replace("T", " ")
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
                try:
                    new_dt_utc = datetime.strptime(cleaned, fmt).replace(tzinfo=SHANGHAI_TZ).astimezone(timezone.utc)
                    break
                except ValueError:
                    continue
        if new_dt_utc is None:
            raise HTTPException(422, "请提供有效的新发布时间")
        if new_dt_utc <= datetime.now(timezone.utc) + timedelta(seconds=30):
            raise HTTPException(422, "新的发布时间必须晚于当前时间")

        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            target = db.get(PublishTarget, target_id)
            if not target:
                raise HTTPException(404, "发布目标不存在")
            if not self._can_access_target(db, actor, target, write=True):
                raise HTTPException(403, "没有此发布任务的操作权限")
            self._require_live_publish_schedule(db, target)
            acc = db.get(PlatformAccount, target.account_id)
            if not acc:
                raise HTTPException(404, "关联平台账号不存在")
            node = db.get(ExecutorNode, acc.node_id)
            if not self._can_access_account(db, actor, acc, node, write=True):
                raise HTTPException(403, "没有此账号的操作权限")
            self._enforce_local_node_owner(actor, acc, node)
            self._ensure_account_usable_for_publish(db, acc)

            attempts = list(
                db.scalars(
                    select(PublishAttempt)
                    .where(PublishAttempt.target_id == target.id)
                    .order_by(PublishAttempt.attempt_no.desc(), PublishAttempt.updated_at.desc())
                )
            )
            latest_att = attempts[0] if attempts else None
            if not latest_att or latest_att.state not in ("QUEUED", "DRAFT_PUSHED"):
                raise HTTPException(409, f"当前状态 {latest_att.state if latest_att else target.status} 不允许直接改期")

            new_utc_iso = new_dt_utc.isoformat()
            self._check_daily_limit(db, acc.id, new_utc_iso, exclude_attempt_id=latest_att.id)
            old_utc_iso = target.planned_at_utc
            ts = now()
            target.planned_at_utc = new_utc_iso
            target.updated_at = ts

            draft_preserved = False
            if latest_att.state == "QUEUED":
                mode = target.schedule_mode or ("immediate_draft" if target.execution_mode == "draft" else "auto_publish")
                if mode == "auto_publish" and target.schedule_owner == "server":
                    lead = int(target.prepublish_lead_minutes if target.prepublish_lead_minutes is not None else 120)
                    target.prepublish_at_utc = (new_dt_utc - timedelta(minutes=lead)).isoformat()
                elif mode == "scheduled_draft":
                    target.prepublish_at_utc = new_utc_iso
            else:
                draft_preserved = True

            sched = db.get(Record, target.schedule_id)
            if sched and sched.kind == "schedules":
                sched.payload = {
                    **sched.payload,
                    "planned_at": new_utc_iso,
                    "prepublish_at_utc": target.prepublish_at_utc,
                }
                sched.updated_at = ts

            _record_publish_event(
                db,
                target=target,
                attempt_id=latest_att.id,
                event_type="RESCHEDULED",
                status_after=_calendar_status_for(target, latest_att),
                actor=actor.username or actor.id,
                from_planned_at_utc=old_utc_iso,
                to_planned_at_utc=new_utc_iso,
                detail={
                    "source": source,
                    "draft_preserved": draft_preserved,
                    "prepublish_at_utc": target.prepublish_at_utc,
                },
            )
            db.commit()
            return self._build_target_calendar_item(db, actor, target, attempts, acc, sched, None, None)

    def retry_draft_target(self, actor: User, target_id: str) -> dict[str, Any]:
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            target = db.get(PublishTarget, target_id)
            if not target:
                raise HTTPException(404, "发布目标不存在")
            if not self._can_access_target(db, actor, target, write=True):
                raise HTTPException(403, "没有此发布任务的操作权限")
            self._require_live_publish_schedule(db, target)
            acc = db.get(PlatformAccount, target.account_id)
            if not acc:
                raise HTTPException(404, "关联平台账号不存在")
            node = db.get(ExecutorNode, acc.node_id)
            if not self._can_access_account(db, actor, acc, node, write=True):
                raise HTTPException(403, "没有此账号的操作权限")
            self._enforce_local_node_owner(actor, acc, node)
            self._ensure_account_usable_for_publish(db, acc)
            attempts = list(
                db.scalars(
                    select(PublishAttempt)
                    .where(PublishAttempt.target_id == target.id)
                    .order_by(PublishAttempt.attempt_no.desc(), PublishAttempt.updated_at.desc())
                )
            )
            latest = attempts[0] if attempts else None
            if not latest:
                raise HTTPException(404, "未找到执行记录")
            if latest.state not in ("REJECTED", "RETRYABLE_FAILED", "WAITING_CLIENT_ONLINE", "MISSED"):
                raise HTTPException(409, f"当前状态 {latest.state} 不允许手动重试推草稿")
            if target.vcat_draft_id or latest.vendor_draft_id:
                raise HTTPException(409, "草稿已推送成功，请勿重复推送草稿")

            ts = now()
            target.draft_retry_count = 0
            target.next_draft_retry_at_utc = None
            target.last_error_stage = None
            target.status = "QUEUED"
            target.updated_at = ts

            if latest.state in ("RETRYABLE_FAILED", "WAITING_CLIENT_ONLINE"):
                latest.attempt_no += 1
                latest.state = "QUEUED"
                latest.error_class = None
                latest.error_message = None
                latest.verification_status = "pending"
                latest.verification_detail = None
                latest.updated_at = ts
                run_att_id = latest.id
            else:
                new_no = max((a.attempt_no for a in attempts), default=1) + 1
                exec_node = self._resolve_execution_node_for_target(db, acc, target, actor=actor)
                new_att = PublishAttempt(
                    id=uid(),
                    target_id=target.id,
                    attempt_no=new_no,
                    idempotency_key=f"retry-draft:{target.id}:{new_no}:{uid()[:8]}",
                    state="QUEUED",
                    node_id=exec_node.id if exec_node else acc.node_id,
                    node_name_snapshot=exec_node.name if exec_node else None,
                    verification_status="pending",
                )
                db.add(new_att)
                run_att_id = new_att.id

            _record_publish_event(
                db,
                target=target,
                attempt_id=run_att_id,
                event_type="RETRY_TRIGGERED",
                status_after="pending",
                actor=actor.username or actor.id,
                detail={"stage": "draft"},
            )
            db.commit()

        return self.execute_prepublish_draft(run_att_id, actor=actor)

    def get_target_timeline(self, actor: User, target_id: str) -> dict[str, Any]:
        with self.Session() as db:
            target = db.get(PublishTarget, target_id)
            if not target:
                raise HTTPException(404, "发布任务不存在")
            if not self._can_access_target(db, actor, target):
                raise HTTPException(403, "无权查看该发布时间流程")
            acc = db.get(PlatformAccount, target.account_id)
            sched = db.get(Record, target.schedule_id)
            draft = db.get(Record, target.draft_id)
            attempts = list(
                db.scalars(
                    select(PublishAttempt)
                    .where(PublishAttempt.target_id == target.id)
                    .order_by(PublishAttempt.attempt_no.desc(), PublishAttempt.updated_at.desc())
                )
            )
            matched_post = db.scalar(select(PublishedPost).where(PublishedPost.target_id == target.id))
            if not matched_post and attempts and attempts[0].platform_post_id:
                matched_post = db.scalar(
                    select(PublishedPost).where(
                        PublishedPost.account_id == target.account_id,
                        PublishedPost.vendor_post_id == str(attempts[0].platform_post_id),
                    )
                )
            post_snap = None
            if matched_post:
                post_snap = db.scalar(
                    select(MetricSnapshot)
                    .where(MetricSnapshot.subject_type == "post", MetricSnapshot.subject_id == matched_post.id)
                    .order_by(MetricSnapshot.observed_date.desc())
                )
            item = self._build_target_calendar_item(db, actor, target, attempts, acc, sched, matched_post, post_snap)
            raw_events = list(
                db.scalars(
                    select(PublishEvent)
                    .where(PublishEvent.target_id == target.id)
                    .order_by(PublishEvent.created_at.asc())
                )
            )
            events: list[dict[str, Any]] = []
            if raw_events:
                for ev in raw_events:
                    _, _, ev_bj = self._to_bj_parts(ev.created_at)
                    _, _, from_bj = self._to_bj_parts(ev.from_planned_at_utc)
                    _, _, to_bj = self._to_bj_parts(ev.to_planned_at_utc)
                    events.append({
                        "id": ev.id,
                        "event_type": ev.event_type,
                        "status_after": ev.status_after,
                        "actor": ev.actor,
                        "created_at": ev.created_at,
                        "created_at_bj": ev_bj,
                        "from_planned_at_bj": from_bj,
                        "to_planned_at_bj": to_bj,
                        "detail": ev.detail_json or {},
                    })
            else:
                _, _, created_bj = self._to_bj_parts(target.created_at)
                events.append({
                    "id": f"synth-create-{target.id}",
                    "event_type": "CREATED",
                    "status_after": "pending",
                    "actor": target.created_by or "system",
                    "created_at": target.created_at,
                    "created_at_bj": created_bj,
                    "from_planned_at_bj": None,
                    "to_planned_at_bj": item.get("planned_at_bj"),
                    "detail": {"synthesized": True},
                })
                if target.draft_pushed_at_utc or any(a.vendor_draft_id for a in attempts):
                    ts = target.draft_pushed_at_utc or next((a.last_verified_at or a.updated_at for a in attempts if a.vendor_draft_id), target.updated_at)
                    _, _, ts_bj = self._to_bj_parts(ts)
                    events.append({
                        "id": f"synth-draft-{target.id}",
                        "event_type": "DRAFT_SUCCEEDED",
                        "status_after": "draft_ready",
                        "actor": "system:publish-service",
                        "created_at": ts,
                        "created_at_bj": ts_bj,
                        "from_planned_at_bj": None,
                        "to_planned_at_bj": None,
                        "detail": {"vcat_draft_id": item.get("vcat_draft_id"), "synthesized": True},
                    })
                latest = attempts[0] if attempts else None
                if latest and latest.state == "PUBLISHED":
                    ts = target.published_at_utc or latest.last_verified_at or latest.updated_at
                    _, _, ts_bj = self._to_bj_parts(ts)
                    events.append({
                        "id": f"synth-pub-{target.id}",
                        "event_type": "PUBLISH_SUCCEEDED",
                        "status_after": "published",
                        "actor": "system:publish-service",
                        "created_at": ts,
                        "created_at_bj": ts_bj,
                        "from_planned_at_bj": None,
                        "to_planned_at_bj": None,
                        "detail": {"evidence_url": item.get("published_post_url"), "synthesized": True},
                    })
                elif latest and latest.state in ("REJECTED", "MISSED", "RETRYABLE_FAILED", "UNKNOWN"):
                    _, _, ts_bj = self._to_bj_parts(latest.updated_at)
                    events.append({
                        "id": f"synth-fail-{target.id}",
                        "event_type": "PUBLISH_FAILED" if target.last_error_stage != "draft" else "DRAFT_FAILED",
                        "status_after": "failed",
                        "actor": "system:publish-service",
                        "created_at": latest.updated_at,
                        "created_at_bj": ts_bj,
                        "from_planned_at_bj": None,
                        "to_planned_at_bj": None,
                        "detail": {"error_message": latest.error_message, "synthesized": True},
                    })

            snap = target.approved_snapshot_json or {}
            return {
                "item": item,
                "content": {
                    "draft_id": target.draft_id,
                    "draft_live": live_record(draft, "drafts"),
                    "content_type": target.content_type or snap.get("content_type") or "video",
                    "title": snap.get("title") or (draft.payload.get("title") if live_record(draft, "drafts") else "") or "",
                    "desc": snap.get("desc") or "",
                    "video_asset_id": snap.get("video_asset_id"),
                    "video_filename": snap.get("video_filename"),
                    "video_storage_mode": snap.get("video_storage_mode"),
                    "video_local_path": snap.get("video_local_path"),
                    "cover_asset_id": snap.get("cover_asset_id"),
                    "cover_filename": snap.get("cover_filename"),
                    "cover2_asset_id": snap.get("cover2_asset_id"),
                    "cover2_filename": snap.get("cover2_filename"),
                    "images": snap.get("images") or [],
                    "tags": snap.get("tags") or [],
                    "comment": snap.get("comment"),
                },
                "events": events,
            }

    def get_post_timeline(self, actor: User, post_id: str) -> dict[str, Any]:
        with self.Session() as db:
            p = db.get(PublishedPost, post_id)
            if not p:
                raise HTTPException(404, "导入作品不存在")
            acc = db.get(PlatformAccount, p.account_id) if p.account_id else None
            nodes = {n.id: n for n in db.scalars(select(ExecutorNode))}
            node = self._resolve_display_node(acc, nodes, actor=actor) if acc else None
            if not self._can_access_post(db, actor, p, acc, node):
                raise HTTPException(403, "无权查看该作品时间流程")
            if p.target_id:
                return self.get_target_timeline(actor, p.target_id)
            post_snap = db.scalar(
                select(MetricSnapshot)
                .where(MetricSnapshot.subject_type == "post", MetricSnapshot.subject_id == p.id)
                .order_by(MetricSnapshot.observed_date.desc())
            )
            dt_utc = _parse_post_time_utc(p.post_time_utc, p.created_at) or datetime.now(timezone.utc)
            item = self._build_imported_post_calendar_item(p, acc, post_snap, dt_utc)
            _, _, pub_bj = self._to_bj_parts(dt_utc.isoformat())
            _, _, sync_bj = self._to_bj_parts(p.last_synced_at or p.created_at)
            events = [
                {
                    "id": f"post-pub-{p.id}",
                    "event_type": "IMPORTED_POST_PUBLISHED",
                    "status_after": item["calendar_status"],
                    "actor": "platform",
                    "created_at": dt_utc.isoformat(),
                    "created_at_bj": pub_bj,
                    "from_planned_at_bj": None,
                    "to_planned_at_bj": None,
                    "detail": {"url": p.url, "publish_status": p.publish_status},
                },
                {
                    "id": f"post-sync-{p.id}",
                    "event_type": "IMPORTED_POST_SYNCED",
                    "status_after": item["calendar_status"],
                    "actor": "system:sync",
                    "created_at": p.last_synced_at or p.created_at,
                    "created_at_bj": sync_bj,
                    "from_planned_at_bj": None,
                    "to_planned_at_bj": None,
                    "detail": {"vendor_post_id": p.vendor_post_id},
                },
            ]
            return {
                "item": item,
                "content": {
                    "draft_id": p.draft_id,
                    "draft_live": False,
                    "title": p.title or p.vendor_post_id or "",
                    "desc": p.desc or "",
                    "cover_url": p.cover_url,
                    "url": p.url,
                    "vendor_post_id": p.vendor_post_id,
                    "metrics": item.get("metrics"),
                },
                "events": events,
            }

    # ---------- Global Account Health, Pre-flight Precheck & Optional Idle Probe ----------

    def account_health_summary(self, actor: User) -> dict[str, Any]:
        """Return compact account login/availability health map for global frontend polling."""
        accounts = self.list_accounts(actor, include_removed=False)
        compact: list[dict[str, Any]] = []
        expired_operable = 0
        expired_readonly = 0
        node_offline_count = 0
        latest_ts = ""
        for a in accounts:
            avail = str(a.get("availability_status") or "ready")
            is_wx = a.get("platform") == "GongZhongHao"
            wx_api_err = bool(
                is_wx and (not a.get("wechat_configured") or str(a.get("login_status") or "") == "API异常")
            )
            can_op = bool(a.get("can_operate_node"))
            if avail == "platform_expired":
                if can_op:
                    expired_operable += 1
                else:
                    expired_readonly += 1
            elif avail == "node_offline" and can_op:
                node_offline_count += 1
            ts_cand = str(a.get("login_checked_at") or a.get("updated_at") or "")
            if ts_cand > latest_ts:
                latest_ts = ts_cand
            compact.append(
                {
                    "id": a["id"],
                    "nickname": a.get("nickname") or "",
                    "platform": a.get("platform") or "",
                    "platform_name": a.get("platform_name") or a.get("platform") or "",
                    "login_status": a.get("login_status") or "",
                    "availability_status": avail,
                    "availability_reason": a.get("availability_reason") or "",
                    "can_operate_node": can_op,
                    "can_manage": bool(a.get("can_manage")),
                    "owner_name": a.get("owner_name") or "",
                    "node_name": a.get("node_name") or "",
                    "node_status": a.get("node_status") or "offline",
                    "wechat_api_error": wx_api_err,
                    "wechat_configured": bool(a.get("wechat_configured")) if is_wx else None,
                    "last_login_sub_type": a.get("last_login_sub_type"),
                    "login_checked_at": a.get("login_checked_at"),
                    "login_expired_at": a.get("login_expired_at"),
                    "login_status_source": a.get("login_status_source") or "",
                }
            )
        return {
            "revision": latest_ts or now(),
            "expired_operable_count": expired_operable,
            "expired_readonly_count": expired_readonly,
            "node_offline_count": node_offline_count,
            "accounts": compact,
        }

    def precheck_upcoming_targets(self, *, now_dt: datetime | None = None) -> int:
        """Check upcoming scheduled targets within lead window and record deduped login-expired alerts."""
        current_dt = now_dt or datetime.now(timezone.utc)
        current_utc = current_dt.isoformat()
        created_alerts = 0
        webhook_messages: list[tuple[str, str]] = []
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            settings = db.get(Record, "system-settings")
            ex = (settings.payload.get("executor") or {}) if settings and isinstance(settings.payload, dict) else {}
            wecom = (settings.payload.get("wecom") or {}) if settings and isinstance(settings.payload, dict) else {}
            wecom_enabled = bool(wecom.get("enabled") and wecom.get("webhook_url_encrypted"))
            default_lead = max(15, int(ex.get("prepublish_lead_minutes") or 120))
            horizon = (current_dt + timedelta(minutes=max(default_lead, 180))).isoformat()
            targets = list(
                db.scalars(
                    select(PublishTarget).where(
                        PublishTarget.status.in_(("QUEUED", "DRAFT_PUSHED")),
                        PublishTarget.platform != "GongZhongHao",
                        PublishTarget.planned_at_utc >= current_utc,
                        PublishTarget.planned_at_utc <= horizon,
                    )
                )
            )
            if not targets:
                db.commit()
                return 0
            nodes = {n.id: n for n in db.scalars(select(ExecutorNode))}
            relay_bus = getattr(self.app.state, "relay_bus", None)
            for t in targets:
                lead_mins = max(15, int(t.prepublish_lead_minutes or default_lead))
                lead_horizon = (current_dt + timedelta(minutes=lead_mins)).isoformat()
                if t.planned_at_utc > lead_horizon:
                    continue
                acc = db.get(PlatformAccount, t.account_id)
                if not acc or not acc.active or (acc.account_status or "active") != "active":
                    continue
                node = self._resolve_display_node(acc, nodes)
                active_poll = bool(relay_bus and node and relay_bus.is_long_polling(node.id))
                avail, _ = _account_availability(acc, node, active_poll=active_poll)
                if avail != "platform_expired":
                    continue
                exp_marker = str(acc.login_expired_at or acc.updated_at or "")[:19]
                alert_id = f"account-login-precheck-{t.id}"
                existing = db.get(Record, alert_id)
                if existing and isinstance(existing.payload, dict) and existing.payload.get("expired_marker") == exp_marker:
                    continue
                snap = t.approved_snapshot_json if isinstance(t.approved_snapshot_json, dict) else {}
                title = str(snap.get("title") or "待发布稿件")[:40]
                planned_bj = _to_shanghai_schedule(t.planned_at_utc)
                plat_cn = acc.platform_name or PLATFORM_CN_MAP.get(acc.platform, acc.platform)
                msg = (
                    f"账号「{acc.nickname}」（{plat_cn}）当前未登录，但存在计划于 {planned_bj} 发布的排期「{title}」，"
                    "请尽快点击名称旁「登录」角标扫码重登。"
                )
                payload = {
                    "account_id": acc.id,
                    "account_nickname": acc.nickname,
                    "platform": acc.platform,
                    "platform_name": plat_cn,
                    "target_id": t.id,
                    "schedule_id": t.schedule_id,
                    "planned_at_utc": t.planned_at_utc,
                    "planned_at_bj": planned_bj,
                    "title": title,
                    "message": msg,
                    "expired_marker": exp_marker,
                }
                owner_id = acc.owner_user_id or t.created_by
                if existing:
                    existing.payload = payload
                    existing.owner_id = owner_id
                    existing.ip_id = t.ip_id
                    existing.updated_at = current_utc
                else:
                    db.add(
                        Record(
                            id=alert_id,
                            kind="account_login_alert",
                            ip_id=t.ip_id,
                            owner_id=owner_id,
                            payload=payload,
                            created_at=current_utc,
                            updated_at=current_utc,
                        )
                    )
                created_alerts += 1
                if wecom_enabled:
                    webhook_messages.append((str(wecom.get("webhook_url_encrypted") or ""), msg))
            db.commit()

        if webhook_messages:
            for enc_url, msg in webhook_messages[:3]:
                try:
                    url = self.app.state.secrets.decrypt(enc_url)
                    if url:
                        httpx.post(url, json={"msgtype": "text", "text": {"content": f"[获客空间] {msg}"}}, timeout=5.0)
                except Exception:
                    pass
        return created_alerts

    def probe_idle_accounts(self, *, now_dt: datetime | None = None) -> int:
        """Optionally run low-frequency idle stats refresh to detect silent platform cookie expiry."""
        current_dt = now_dt or datetime.now(timezone.utc)
        current_utc = current_dt.isoformat()
        with self.Session() as db:
            settings = db.get(Record, "system-settings")
            ex = (settings.payload.get("executor") or {}) if settings and isinstance(settings.payload, dict) else {}
            if not ex.get("account_active_probe_enabled"):
                return 0
            interval_min = max(30, min(1440, int(ex.get("account_active_probe_interval_minutes") or 60)))
            cutoff = (current_dt - timedelta(minutes=interval_min)).isoformat()
            nodes = {n.id: n for n in db.scalars(select(ExecutorNode))}
            relay_bus = getattr(self.app.state, "relay_bus", None)
            busy_nodes = set(
                db.scalars(
                    select(AgentCommand.node_id).where(AgentCommand.status.in_(("queued", "leased")))
                )
            )
            raw_candidates_by_node: dict[str, list[tuple[str, str, str, str]]] = {}
            for acc in db.scalars(
                select(PlatformAccount).where(
                    PlatformAccount.active.is_(True),
                    PlatformAccount.account_status == "active",
                    PlatformAccount.platform != "GongZhongHao",
                )
            ):
                if acc.last_active_probe_at and acc.last_active_probe_at >= cutoff:
                    continue
                if _is_login_expired(acc.login_status):
                    continue
                node = self._resolve_display_node(acc, nodes)
                if not node or node.id in busy_nodes:
                    continue
                active_poll = bool(relay_bus and relay_bus.is_long_polling(node.id))
                if _effective_node_status(node, active_poll=active_poll) != "online":
                    continue
                raw_candidates_by_node.setdefault(node.id, []).append(
                    (acc.last_active_probe_at or "", acc.id, acc.vendor_uid, acc.platform or "")
                )

        candidates_by_node: dict[str, list[tuple[str, str, str]]] = {}
        for nid, items in raw_candidates_by_node.items():
            items.sort(key=lambda x: (x[0], x[1]))
            candidates_by_node[nid] = [(acc_id, vuid, plat) for _, acc_id, vuid, plat in items[:3]]

        probed = 0
        for nid, triplets in list(candidates_by_node.items())[:2]:
            if not triplets:
                continue
            probed_triplets: list[tuple[str, str, str]] = []
            explicit_expired_ids: set[str] = set()
            for acc_id, vuid, plat in triplets:
                try:
                    _, res = self._execute_mcp(
                        actor=None,
                        node_id=nid,
                        account_id=acc_id,
                        action_type="idle_account_probe",
                        tool_name="vcat_refresh_account_stats",
                        arguments={"uids": [vuid]},
                        requires_rate_limit=True,
                        sync_wait_sec=15.0,
                        timeout_sec=30,
                        lane="background",
                        priority=10,
                    )
                except Exception:
                    continue
                if res.status in ("NODE_OFFLINE", "TIMEOUT", "UNKNOWN"):
                    if res.status in ("NODE_OFFLINE", "TIMEOUT"):
                        break
                    continue
                with self.Session() as db:
                    db.connection().exec_driver_sql("BEGIN IMMEDIATE")
                    row = db.get(PlatformAccount, acc_id)
                    if row and row.active:
                        if not res.ok and _is_login_expired_error(res.error_message, res.payload, status=res.status):
                            _apply_account_login_status(row, "登录失效", source="active_probe", checked_at=current_utc)
                            explicit_expired_ids.add(acc_id)
                        else:
                            row.login_checked_at = current_utc
                        row.last_active_probe_at = current_utc
                    db.commit()
                probed_triplets.append((acc_id, vuid, plat))
                probed += 1

            if not probed_triplets:
                continue
            # Immediately sync local vcat_list_accounts snapshot on this node so silent
            # loginStatus flips inside vcat.db (even when vcat_refresh_account_stats returns ok=True)
            # are reflected right away without waiting for the next heartbeat cycle.
            try:
                snap_by_uid_plat: dict[tuple[str, str], dict[str, Any]] = {}
                snap_by_uid: dict[str, dict[str, Any]] = {}
                page = 1
                while page <= 10:
                    _, list_res = self._execute_mcp(
                        actor=None,
                        node_id=nid,
                        account_id=None,
                        action_type="idle_account_probe_sync",
                        tool_name="vcat_list_accounts",
                        arguments={"page": page, "pageSize": 100},
                        requires_rate_limit=False,
                        sync_wait_sec=10.0,
                        timeout_sec=15,
                        lane="instant_read",
                        priority=50,
                    )
                    if not list_res.ok or not isinstance(list_res.payload, dict):
                        break
                    batch = list_res.payload.get("list") or list_res.payload.get("accounts") or []
                    if not isinstance(batch, list):
                        break
                    for raw in batch:
                        if not isinstance(raw, dict):
                            continue
                        r_uid = str(raw.get("uid") or "").strip()
                        if not r_uid:
                            continue
                        r_plat = str(raw.get("platform") or "").strip()
                        if r_plat:
                            snap_by_uid_plat[(r_uid, r_plat)] = raw
                        snap_by_uid.setdefault(r_uid, raw)
                    total_remote = list_res.payload.get("total")
                    if len(batch) < 100 or (total_remote is not None and len(snap_by_uid) >= int(total_remote)):
                        break
                    page += 1
                if snap_by_uid:
                    with self.Session() as db:
                        db.connection().exec_driver_sql("BEGIN IMMEDIATE")
                        for acc_id, vuid, plat in probed_triplets:
                            snap = snap_by_uid_plat.get((vuid, plat)) or snap_by_uid.get(vuid)
                            if not snap:
                                continue
                            raw_status = str(snap.get("loginStatus") or snap.get("login_status") or "").strip()
                            if not raw_status:
                                continue
                            if acc_id in explicit_expired_ids and not _is_login_expired(raw_status):
                                continue
                            row = db.get(PlatformAccount, acc_id)
                            if row and row.active:
                                _apply_account_login_status(row, raw_status, source="active_probe", checked_at=current_utc)
                                row.last_active_probe_at = current_utc
                        db.commit()
            except Exception:
                pass
        return probed

