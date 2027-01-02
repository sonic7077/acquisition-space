"""Unified MCP command contract and single-mode local companion agent transport router."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import math
import re
import threading
import time
from typing import Any, Literal, Protocol
import urllib.parse

from sqlalchemy import select

from ..db import AgentCommand, ExecutorNode, now, uid

CURRENT_LOCAL_NODE_ID: ContextVar[str | None] = ContextVar("current_local_node_id", default=None)


def get_current_local_node_id() -> str | None:
    val = CURRENT_LOCAL_NODE_ID.get()
    if not val:
        return None
    cleaned = str(val).strip()
    return cleaned or None

ALLOWED_TOOLS = {
    "internal_self_upgrade",
    "internal_self_uninstall",
    # Local workshop plugin & atomic skill runner tools (Stage 1 hybrid mode)
    "plugin_inspect",
    "plugin_install",
    "plugin_uninstall",
    "plugin_prune_cache",
    "local_asset_probe",
    "skill_plan_run",
    "skill_plan_cancel",
    "skill_plan_pause",
    # Read-only tools
    "vcat_list_accounts",
    "vcat_get_overview",
    "vcat_get_account_stats",
    "vcat_get_publish_options",
    "vcat_search_positions",
    "vcat_search_dramas",
    "vcat_list_publish_tasks",
    "vcat_get_publish_task_stat",
    "vcat_list_drafts",
    "vcat_list_posts",
    "vcat_get_post",
    "vcat_get_post_daily",
    "vcat_get_post_stat",
    "vcat_get_post_trend",
    "vcat_get_post_sync",
    "vcat_list_post_sync_records",
    "vcat_list_monitor_tasks",
    "vcat_get_flow_report",
    "vcat_get_comment_summary",
    "vcat_list_comments",
    "vcat_get_unread_messages",
    "vcat_list_message_sessions",
    "vcat_get_session_messages",
    "vcat_list_groups",
    "vcat_list_tags",
    "vcat_list_login_links",
    "vcat_list_duplicate_accounts",
    "vcat_list_verify_results",
    "vcat_get_verify_result",
    "vcat_list_punish_feeds",
    "vcat_get_verify_auto_setting",
    "vcat_list_verify_logs",
    "vcat_get_verify_links",
    "vcat_draft_reply",
    # Controlled write tools
    "vcat_create_login_link",
    "vcat_delete_login_link",
    "vcat_remove_account",
    "vcat_set_account_remark",
    "vcat_dedupe_accounts",
    "vcat_verify_account",
    "vcat_verify_accounts",
    "vcat_refresh_account_stats",
    "vcat_start_post_sync",
    "vcat_create_draft",
    "vcat_create_publish_task",
    "vcat_publish_draft",
    "vcat_cancel_publish_task",
    "vcat_set_publish_priority",
    "vcat_reply_comment",
    "vcat_like_comment",
    "vcat_set_top_comment",
    "vcat_send_message",
    "vcat_set_monitor_status",
    "vcat_run_monitor_task",
    "vcat_hide_punish_post",
    "vcat_create_update_visible_single_task",
}

VALID_COMMAND_LANES: tuple[str, ...] = ("instant_read", "throttled", "heavy_publish", "skill_fast", "skill_slow", "skill_exec")

# Empirical vcat 3.1.0 classification:
# Class A (instant_read): 3-16ms true concurrent local queries on 127.0.0.1:3199/mcp, zero 3s server throttle.
INSTANT_READ_TOOLS = frozenset({
    "internal_self_upgrade",
    "internal_self_uninstall",
    "plugin_inspect",
    "local_asset_probe",
    "skill_plan_cancel",
    "skill_plan_pause",
    "vcat_list_accounts",
    "vcat_list_publish_tasks",
    "vcat_get_publish_task_stat",
    "vcat_list_drafts",
    "vcat_list_posts",
    "vcat_get_post",
    "vcat_get_post_daily",
    "vcat_get_post_stat",
    "vcat_get_post_trend",
    "vcat_get_post_sync",
    "vcat_list_post_sync_records",
    "vcat_list_verify_results",
    "vcat_get_verify_result",
    "vcat_list_punish_feeds",
    "vcat_get_verify_auto_setting",
    "vcat_list_verify_logs",
    "vcat_list_groups",
    "vcat_list_tags",
    "vcat_list_duplicate_accounts",
    "vcat_get_publish_options",
})

# Heavy media/long-running tasks: isolated into heavy_publish lane so asset downloads never block reads/writes.
HEAVY_PUBLISH_TOOLS = frozenset({
    "vcat_create_publish_task",
    "vcat_create_draft",
    "vcat_publish_draft",
    "vcat_start_post_sync",
    "vcat_verify_account",
    "vcat_verify_accounts",
})

# High-priority interactive writes that preempt queued background syncs and scheduled publishes.
INTERACTIVE_WRITE_TOOLS = frozenset({
    "vcat_reply_comment",
    "vcat_like_comment",
    "vcat_set_top_comment",
    "vcat_send_message",
    "vcat_create_login_link",
    "vcat_delete_login_link",
    "vcat_get_verify_links",
})


# Local workshop heavy rendering & plugin download tools: isolated in dedicated skill_exec lane
# so local media rendering never blocks Xiaovmao MCP heartbeats, reads, or publishing.
SKILL_EXEC_TOOLS = frozenset({
    "plugin_install",
    "plugin_uninstall",
    "plugin_prune_cache",
    "skill_plan_run",
})


def classify_command_routing(
    tool_name: str,
    *,
    media_refs: list[Any] | None = None,
    lane: str | None = None,
    priority: int | None = None,
    ttl_sec: float | None = None,
    requires_rate_limit: bool | None = None,
) -> tuple[str, int, float | None, bool]:
    """Return (lane, priority, ttl_sec, requires_rate_limit) for a command."""
    has_media = bool(media_refs)
    if tool_name in SKILL_EXEC_TOOLS:
        def_prio = 25 if tool_name.startswith("plugin_") else 60
        def_lane, def_ttl, def_rl = "skill_exec", None, False
    elif has_media or tool_name in HEAVY_PUBLISH_TOOLS:
        def_lane, def_prio, def_ttl, def_rl = "heavy_publish", 50, None, True
    elif tool_name in INSTANT_READ_TOOLS:
        def_lane, def_prio, def_ttl, def_rl = "instant_read", 10, 25.0, False
    elif tool_name in INTERACTIVE_WRITE_TOOLS:
        def_lane, def_prio, def_ttl, def_rl = "throttled", 15, 45.0, True
    else:
        def_lane, def_prio, def_ttl, def_rl = "throttled", 30, 25.0, True

    eff_lane = lane if lane in VALID_COMMAND_LANES else def_lane
    eff_prio = int(priority) if priority is not None else def_prio
    if ttl_sec is not None:
        eff_ttl = float(ttl_sec) if float(ttl_sec) > 0 else None
    else:
        eff_ttl = def_ttl
    if requires_rate_limit is not None:
        eff_rl = bool(requires_rate_limit)
    else:
        eff_rl = def_rl
    if eff_lane in ("instant_read", "skill_exec", "skill_fast", "skill_slow"):
        eff_rl = False
    return eff_lane, eff_prio, eff_ttl, eff_rl


def reap_stale_agent_commands(db, *, node_id: str | None = None) -> tuple[int, int]:
    """Expire queued commands past expires_at and settle leased commands past lease_until.

    Returns (expired_queued_count, reaped_leased_count). Caller commits transaction.
    """
    ts = now()
    q_queued = select(AgentCommand).where(
        AgentCommand.status == "queued",
        AgentCommand.expires_at.is_not(None),
        AgentCommand.expires_at < ts,
    )
    q_leased = select(AgentCommand).where(
        AgentCommand.status == "leased",
        AgentCommand.lease_until.is_not(None),
        AgentCommand.lease_until < ts,
    )
    if node_id:
        q_queued = q_queued.where(AgentCommand.node_id == node_id)
        q_leased = q_leased.where(AgentCommand.node_id == node_id)

    expired_cnt = 0
    for row in db.scalars(q_queued):
        row.status = "expired"
        row.finished_at = ts
        row.updated_at = ts
        if not row.result_json:
            row.result_json = {
                "ok": False,
                "status": "EXPIRED",
                "error_message": "指令超过有效等待时间，已自动过期清理",
            }
        expired_cnt += 1

    reaped_cnt = 0
    for row in db.scalars(q_leased):
        row.status = "unknown"
        row.finished_at = ts
        row.updated_at = ts
        if not row.result_json:
            row.result_json = {
                "ok": False,
                "status": "UNKNOWN",
                "error_message": "执行租约已超时未收到回执，已自动收口",
            }
        reaped_cnt += 1

    return expired_cnt, reaped_cnt

SENSITIVE_KEY_RE = re.compile(r"(token|cookie|secret|password|auth|sharecode|encrypted_url)", re.I)


def clean_metric_number(value: Any, *, as_float: bool = False) -> int | float | None:
    """Convert Xiaovmao sentinel values like -1 or empty strings into None."""
    if value is None or isinstance(value, bool) or value == "":
        return None
    try:
        num = float(value) if as_float else int(float(value))
    except (ValueError, TypeError):
        return None
    if num < 0:
        return None
    return num


def redact_url(value: str) -> str:
    parsed = urllib.parse.urlsplit(value)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return value
    parts = [p for p in parsed.path.split("/") if p]
    if ("eternal-login" in parts or "verify-helper" in parts) and parts:
        parts[-1] = "<REDACTED>"
    path = ("/" + "/".join(parts)) if parts else parsed.path
    pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    query = "&".join(f"{k}=<REDACTED>" for k, _ in pairs)
    frag = "<REDACTED>" if parsed.fragment else ""
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, path, query, frag))


def sanitize_summary(obj: Any, key_hint: str = "") -> Any:
    if isinstance(obj, dict):
        return {k: sanitize_summary(v, str(k)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [sanitize_summary(item, key_hint) for item in obj]
    if isinstance(obj, str):
        if "vcat_mcp_" in obj or SENSITIVE_KEY_RE.search(key_hint):
            return "<REDACTED>"
        if obj.startswith(("http://", "https://")):
            return redact_url(obj)
        return re.sub(r"https?://[^\s\"'<>]+", lambda m: redact_url(m.group(0)), obj)
    return obj


def compute_media_lease_seconds(media_refs: list[Any] | None = None, *, extra_bytes: int = 0) -> int:
    """Compute initial lease duration in seconds: 5 min base, +2 min per 100 MB, capped at 25 min."""
    total_bytes = max(0, int(extra_bytes or 0))
    for item in media_refs or []:
        if isinstance(item, MediaRef):
            total_bytes += max(0, int(item.bytes or 0))
        elif isinstance(item, dict):
            try:
                total_bytes += max(0, int(item.get("bytes") or 0))
            except (TypeError, ValueError):
                pass
    if total_bytes <= 0:
        return 300
    extra_chunks = math.ceil(total_bytes / (100 * 1024 * 1024))
    return min(1500, 300 + extra_chunks * 120)


def sign_local_ticket(secret_hash: str, *, user_id: str, node_id: str, ttl_sec: int = 120) -> tuple[str, str]:
    """Sign a short-lived HMAC ticket verifiable locally by the paired agent using sha256(node_secret)."""
    exp_ts = int(time.time()) + max(30, min(int(ttl_sec), 600))
    payload = f"{user_id}.{node_id}.{exp_ts}"
    sig = hmac.new(secret_hash.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    expires_at = datetime.fromtimestamp(exp_ts, tz=timezone.utc).isoformat()
    return f"{user_id}.{node_id}.{exp_ts}.{sig}", expires_at


@dataclass(frozen=True)
class MediaRef:
    asset_id: str
    sha256: str
    filename: str
    bytes: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "asset_id": self.asset_id,
            "sha256": self.sha256,
            "filename": self.filename,
            "bytes": int(self.bytes or 0),
        }


@dataclass(frozen=True)
class VcatActionCommand:
    action_id: str
    node_id: str
    tool_name: str
    arguments: dict[str, Any]
    media_refs: list[MediaRef] = field(default_factory=list)
    timeout_sec: int = 60
    requires_rate_limit: bool = True
    async_only: bool = False
    lane: str | None = None
    priority: int | None = None
    ttl_sec: float | None = None


@dataclass(frozen=True)
class VcatActionResult:
    action_id: str
    ok: bool
    status: Literal["SUCCEEDED", "FAILED", "UNKNOWN", "NODE_OFFLINE", "TIMEOUT", "QUEUED", "IN_PROGRESS"]
    payload: Any = None
    error_message: str | None = None
    error_class: str | None = None
    executed_at: str = field(default_factory=now)


class McpExecutionTransport(Protocol):
    def execute(self, cmd: VcatActionCommand) -> VcatActionResult: ...


class RelayEventBus:
    """In-memory per-node and per-command wakeup bus for HTTP long-polling."""

    _RESULT_TTL_SEC = 120.0

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cmd_conds: dict[str, threading.Condition] = {}
        self._cmd_versions: dict[str, int] = {}
        self._async_cmd_waiters: dict[str, set[tuple[asyncio.AbstractEventLoop, asyncio.Event, tuple[str, ...] | None]]] = {}
        self._active_pollers: dict[str, int] = {}
        self._res_conds: dict[str, threading.Condition] = {}
        self._ready_results: dict[str, float] = {}

    def _prune_ready_results_locked(self, now_mono: float) -> None:
        if not self._ready_results:
            return
        expired = [aid for aid, exp in self._ready_results.items() if exp <= now_mono]
        for aid in expired:
            self._ready_results.pop(aid, None)
            self._res_conds.pop(aid, None)

    def _cmd_cond(self, node_id: str) -> threading.Condition:
        with self._lock:
            cond = self._cmd_conds.get(node_id)
            if cond is None:
                cond = threading.Condition(self._lock)
                self._cmd_conds[node_id] = cond
            return cond

    def current_command_version(self, node_id: str) -> int:
        with self._lock:
            return self._cmd_versions.get(node_id, 0)

    def notify_command(self, node_id: str, lane: str | None = None) -> None:
        with self._lock:
            self._cmd_versions[node_id] = self._cmd_versions.get(node_id, 0) + 1
            cond = self._cmd_conds.get(node_id)
            if cond is not None:
                cond.notify_all()
            raw_waiters = list(self._async_cmd_waiters.get(node_id) or ())
        for loop, event, waiter_lanes in raw_waiters:
            if lane and waiter_lanes is not None and lane not in waiter_lanes:
                if not (waiter_lanes == ("skill_exec",) and lane in ("skill_fast", "skill_slow")):
                    continue
            try:
                loop.call_soon_threadsafe(event.set)
            except RuntimeError:
                pass

    def subscribe_command(
        self,
        node_id: str,
        loop: asyncio.AbstractEventLoop,
        event: asyncio.Event,
        lanes: tuple[str, ...] | None = None,
    ) -> None:
        with self._lock:
            self._async_cmd_waiters.setdefault(node_id, set()).add((loop, event, lanes))

    def unsubscribe_command(
        self,
        node_id: str,
        loop: asyncio.AbstractEventLoop,
        event: asyncio.Event,
        lanes: tuple[str, ...] | None = None,
    ) -> None:
        with self._lock:
            waiters = self._async_cmd_waiters.get(node_id)
            if waiters is not None:
                waiters.discard((loop, event, lanes))
                if not waiters:
                    self._async_cmd_waiters.pop(node_id, None)

    def wait_for_command(self, node_id: str, since_version: int, timeout_sec: float) -> bool:
        if timeout_sec <= 0:
            return self.current_command_version(node_id) > since_version
        cond = self._cmd_cond(node_id)
        with cond:
            if self._cmd_versions.get(node_id, 0) > since_version:
                return True
            cond.wait(timeout=timeout_sec)
            return self._cmd_versions.get(node_id, 0) > since_version

    @contextmanager
    def track_poller(self, node_id: str):
        with self._lock:
            self._active_pollers[node_id] = self._active_pollers.get(node_id, 0) + 1
        try:
            yield
        finally:
            with self._lock:
                cur = self._active_pollers.get(node_id, 0) - 1
                if cur <= 0:
                    self._active_pollers.pop(node_id, None)
                    if not self._async_cmd_waiters.get(node_id):
                        self._cmd_conds.pop(node_id, None)
                        self._cmd_versions.pop(node_id, None)
                else:
                    self._active_pollers[node_id] = cur

    def is_long_polling(self, node_id: str) -> bool:
        with self._lock:
            return self._active_pollers.get(node_id, 0) > 0

    def notify_result(self, action_id: str) -> bool:
        now_mono = time.monotonic()
        with self._lock:
            self._prune_ready_results_locked(now_mono)
            self._ready_results[action_id] = now_mono + self._RESULT_TTL_SEC
            cond = self._res_conds.get(action_id)
            if cond is not None:
                cond.notify_all()
                return True
            return False

    def wait_for_result(self, action_id: str, timeout_sec: float) -> bool:
        now_mono = time.monotonic()
        with self._lock:
            self._prune_ready_results_locked(now_mono)
            if action_id in self._ready_results:
                self._ready_results.pop(action_id, None)
                self._res_conds.pop(action_id, None)
                return True
            if timeout_sec <= 0:
                return False
            cond = self._res_conds.get(action_id)
            if cond is None:
                cond = threading.Condition(self._lock)
                self._res_conds[action_id] = cond
            cond.wait(timeout=timeout_sec)
            self._prune_ready_results_locked(time.monotonic())
            ready = action_id in self._ready_results
            if ready:
                self._ready_results.pop(action_id, None)
                self._res_conds.pop(action_id, None)
            return ready

    def clear_result_waiter(self, action_id: str) -> None:
        with self._lock:
            self._ready_results.pop(action_id, None)
            self._res_conds.pop(action_id, None)


class AgentRelayMcpTransport:
    """Persist outbound command for the operator's local companion agent."""

    def __init__(
        self,
        Session,
        node_id: str,
        wait_timeout_sec: float = 20.0,
        relay_bus: RelayEventBus | None = None,
    ) -> None:
        self.Session = Session
        self.node_id = node_id
        self.wait_timeout_sec = wait_timeout_sec
        self.relay_bus = relay_bus

    def _is_node_online(self, node: ExecutorNode | None, *, require_mcp: bool = True) -> bool:
        if not node or node.status == "revoked":
            return False
        if require_mcp and node.status == "mcp_error":
            return False
        if self.relay_bus and self.relay_bus.is_long_polling(node.id):
            return True
        allowed_statuses = ("online",) if require_mcp else ("online", "mcp_error")
        if node.status not in allowed_statuses or not node.last_heartbeat_at:
            return False
        cutoff = (datetime.now(timezone.utc) - timedelta(seconds=90)).isoformat()
        return node.last_heartbeat_at >= cutoff

    def execute(self, cmd: VcatActionCommand) -> VcatActionResult:
        if cmd.tool_name not in ALLOWED_TOOLS:
            return VcatActionResult(cmd.action_id, False, "FAILED", error_message=f"不允许调用未授权工具: {cmd.tool_name}")

        require_mcp = not cmd.tool_name.startswith("internal_")
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            node = db.get(ExecutorNode, self.node_id)
            if not self._is_node_online(node, require_mcp=require_mcp):
                db.commit()
                if require_mcp and node and node.status == "mcp_error":
                    caps = node.capabilities_json if isinstance(node.capabilities_json, dict) else {}
                    mcp_err = str(caps.get("mcp_error") or "").strip()
                    err_msg = (
                        f"本机执行端在线，但发布端未就绪：{mcp_err}"
                        if mcp_err
                        else "本机执行端在线，但发布端服务未开启或令牌异常，请执行本机检查与一键修复"
                    )
                else:
                    err_msg = (
                        "本机执行端不在线或发布端未就绪，请先确认本机 Agent 正在运行"
                        if require_mcp
                        else "本机执行端当前离线，请确认本机 Agent 正在运行"
                    )
                return VcatActionResult(
                    action_id=cmd.action_id,
                    ok=False,
                    status="NODE_OFFLINE",
                    error_message=err_msg,
                )
            eff_lane, eff_priority, eff_ttl, eff_rl = classify_command_routing(
                cmd.tool_name,
                media_refs=cmd.media_refs,
                lane=cmd.lane,
                priority=cmd.priority,
                ttl_sec=cmd.ttl_sec,
                requires_rate_limit=cmd.requires_rate_limit,
            )
            expires_at_iso = (
                (datetime.now(timezone.utc) + timedelta(seconds=eff_ttl)).isoformat()
                if (eff_ttl is not None and not cmd.async_only)
                else None
            )
            existing = db.scalar(select(AgentCommand).where(AgentCommand.action_id == cmd.action_id))
            if not existing:
                existing = AgentCommand(
                    id=uid(),
                    action_id=cmd.action_id,
                    node_id=self.node_id,
                    tool_name=cmd.tool_name,
                    arguments_json=cmd.arguments,
                    media_refs_json=[m.to_dict() for m in cmd.media_refs],
                    lane=eff_lane,
                    priority=eff_priority,
                    expires_at=expires_at_iso,
                    requires_rate_limit=eff_rl,
                    status="queued",
                )
                db.add(existing)
            db.commit()

        if self.relay_bus:
            self.relay_bus.notify_command(self.node_id, lane=eff_lane)

        if cmd.async_only:
            return VcatActionResult(action_id=cmd.action_id, ok=True, status="QUEUED")

        deadline = time.monotonic() + min(float(cmd.timeout_sec), self.wait_timeout_sec)
        try:
            while time.monotonic() < deadline:
                with self.Session() as db:
                    row = db.scalar(select(AgentCommand).where(AgentCommand.action_id == cmd.action_id))
                    if row and row.status in ("succeeded", "failed", "unknown", "expired"):
                        res = row.result_json or {}
                        if row.status == "expired":
                            return VcatActionResult(
                                action_id=cmd.action_id,
                                ok=False,
                                status="TIMEOUT",
                                error_message=res.get("error_message") or "等待本机执行端超时，指令已自动过期",
                                executed_at=row.finished_at or now(),
                            )
                        status_map = {"succeeded": "SUCCEEDED", "failed": "FAILED", "unknown": "UNKNOWN"}
                        return VcatActionResult(
                            action_id=cmd.action_id,
                            ok=bool(res.get("ok", row.status == "succeeded")),
                            status=status_map.get(row.status, "UNKNOWN"),
                            payload=res.get("payload"),
                            error_message=res.get("error_message"),
                            error_class=res.get("error_class"),
                            executed_at=row.finished_at or now(),
                        )
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                if self.relay_bus:
                    self.relay_bus.wait_for_result(cmd.action_id, timeout_sec=min(0.5, remaining))
                else:
                    time.sleep(min(0.15, remaining))
        finally:
            if self.relay_bus:
                self.relay_bus.clear_result_waiter(cmd.action_id)

        # Check whether the agent has actively leased the command with a live lease (e.g. downloading large video)
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            row = db.scalar(select(AgentCommand).where(AgentCommand.action_id == cmd.action_id))
            if row and row.status in ("succeeded", "failed", "unknown"):
                res = row.result_json or {}
                status_map = {"succeeded": "SUCCEEDED", "failed": "FAILED", "unknown": "UNKNOWN"}
                db.commit()
                return VcatActionResult(
                    action_id=cmd.action_id,
                    ok=bool(res.get("ok", row.status == "succeeded")),
                    status=status_map.get(row.status, "UNKNOWN"),
                    payload=res.get("payload"),
                    error_message=res.get("error_message"),
                    error_class=res.get("error_class"),
                    executed_at=row.finished_at or now(),
                )
            if row and row.status == "leased" and row.lease_until and row.lease_until > now():
                progress = row.progress_json if isinstance(row.progress_json, dict) else {}
                detail = str(progress.get("detail") or "执行端正在准备媒体并提交至本机发布端，请耐心等待...")
                db.commit()
                return VcatActionResult(
                    action_id=cmd.action_id,
                    ok=False,
                    status="IN_PROGRESS",
                    payload=progress,
                    error_message=detail,
                )
            if row and row.status == "queued" and eff_lane != "heavy_publish":
                ts_exp = now()
                row.status = "expired"
                row.finished_at = ts_exp
                row.updated_at = ts_exp
                row.result_json = {
                    "ok": False,
                    "status": "EXPIRED",
                    "error_message": "同步等待超时，未领用指令已自动过期取消",
                }
            db.commit()

        return VcatActionResult(
            action_id=cmd.action_id,
            ok=False,
            status="TIMEOUT",
            error_message="等待本机执行端回执超时，请稍后刷新或核对任务状态",
        )


class TransportRouter:
    """Resolve user-owned local companion agent nodes (1:N) with strict local-machine routing."""

    def __init__(self, app) -> None:
        self.app = app

    def is_node_ready(self, node: ExecutorNode | None) -> bool:
        if not node or node.status in ("revoked", "mcp_error"):
            return False
        bus: RelayEventBus | None = getattr(self.app.state, "relay_bus", None)
        if bus and bus.is_long_polling(node.id):
            return True
        if node.status != "online" or not node.last_heartbeat_at:
            return False
        cutoff = (datetime.now(timezone.utc) - timedelta(seconds=180)).isoformat()
        return node.last_heartbeat_at >= cutoff

    def _is_node_ready(self, node: ExecutorNode | None) -> bool:
        return self.is_node_ready(node)

    def pick_best_owner_node(
        self,
        db,
        owner_user_id: str | None,
        *,
        preferred_node_id: str | None = None,
        require_ready: bool = False,
    ) -> ExecutorNode | None:
        if not owner_user_id:
            return None
        candidates = list(
            db.scalars(
                select(ExecutorNode)
                .where(
                    ExecutorNode.transport_mode == "agent_relay",
                    ExecutorNode.owner_user_id == owner_user_id,
                    ExecutorNode.status != "revoked",
                )
                .order_by(
                    ExecutorNode.is_default.desc(),
                    ExecutorNode.last_heartbeat_at.desc(),
                    ExecutorNode.created_at.desc(),
                )
            )
        )
        if not candidates:
            return None
        by_id = {n.id: n for n in candidates}
        # 1. Preferred ready node (e.g. local_path owner_node_id or last synced node)
        if preferred_node_id and preferred_node_id in by_id and self.is_node_ready(by_id[preferred_node_id]):
            return by_id[preferred_node_id]
        # 2. Default ready node
        for n in candidates:
            if getattr(n, "is_default", False) and self.is_node_ready(n):
                return n
        # 3. Most recently active ready node
        for n in candidates:
            if self.is_node_ready(n):
                return n
        if require_ready:
            return None
        # 4. Fallback to offline preferred / default / most recent node
        if preferred_node_id and preferred_node_id in by_id:
            return by_id[preferred_node_id]
        for n in candidates:
            if getattr(n, "is_default", False):
                return n
        return candidates[0]

    def resolve_node(
        self,
        db,
        *,
        node_id: str | None = None,
        actor=None,
        owner_user_id: str | None = None,
        preferred_node_id: str | None = None,
    ) -> ExecutorNode:
        # 1. Explicit node_id requested (node management, explicit sync/local-ticket, or local_path constraint)
        if node_id:
            node = db.get(ExecutorNode, node_id)
            if not node or node.transport_mode != "agent_relay":
                raise ValueError("本机执行节点不存在，请先配对本机 Agent")
            if node.status == "revoked":
                raise ValueError("执行节点已吊销，请重新配对本机 Agent")
            if actor is not None and actor.role != "admin" and node.owner_user_id != actor.id:
                raise PermissionError("只能操作绑定到本人账号的本机执行节点")
            return node

        # 2. Interactive request carrying X-Local-Node-Id: strictly enforce current computer's node
        local_nid = get_current_local_node_id()
        if local_nid and actor is not None:
            local_node = db.get(ExecutorNode, local_nid)
            if not local_node or local_node.transport_mode != "agent_relay" or local_node.status == "revoked":
                raise ValueError("当前电脑的本机执行端已解绑或未配对，请在本机重新配对后再执行操作")
            if actor.role != "admin" and local_node.owner_user_id != actor.id:
                raise PermissionError("当前电脑运行的是其他账号配对的执行端，请解绑后用本人账号重新配对")
            return local_node

        # 3. Interactive request without X-Local-Node-Id (e.g. non-loopback / API / test): use actor's best node
        if actor is not None:
            own = self.pick_best_owner_node(db, actor.id, preferred_node_id=preferred_node_id)
            if own:
                return own
            if actor.role == "admin":
                if owner_user_id and owner_user_id != actor.id:
                    owner_node = self.pick_best_owner_node(db, owner_user_id, preferred_node_id=preferred_node_id)
                    if owner_node:
                        return owner_node
                candidates = list(
                    db.scalars(
                        select(ExecutorNode)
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
                )
                if preferred_node_id:
                    for cand in candidates:
                        if cand.id == preferred_node_id and self.is_node_ready(cand):
                            return cand
                for cand in candidates:
                    if self.is_node_ready(cand):
                        return cand
                if candidates:
                    return candidates[0]
        elif owner_user_id:
            # 4. Background / scheduler execution (actor=None): resolve target owner's best node,
            # falling back to the account's last synced active node if reassigned without own node.
            owner_node = self.pick_best_owner_node(db, owner_user_id, preferred_node_id=preferred_node_id)
            if owner_node:
                return owner_node
            if preferred_node_id:
                ref = db.get(ExecutorNode, preferred_node_id)
                if ref and ref.transport_mode == "agent_relay" and ref.status != "revoked":
                    return ref

        raise ValueError("当前账号暂无可用本机执行端，请先在本机部署并配对执行端后再执行操作")

    def transport_for(self, db, node: ExecutorNode, *, sync_wait_sec: float = 20.0) -> McpExecutionTransport:
        return AgentRelayMcpTransport(
            self.app.state.Session,
            node.id,
            wait_timeout_sec=sync_wait_sec,
            relay_bus=getattr(self.app.state, "relay_bus", None),
        )
