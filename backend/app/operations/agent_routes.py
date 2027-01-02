"""Internal agent relay endpoints for user-owned local companion agents (1:N multi-node)."""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import hashlib
import logging
import mimetypes
import os
from pathlib import Path
import re
import secrets
import threading
import time
from typing import Any

logger = logging.getLogger(__name__)
_FINALIZE_EXECUTOR = ThreadPoolExecutor(max_workers=4, thread_name_prefix="agent-finalize")
TIMELINE_BUNDLE_COS_MIN_BYTES = 2 * 1024 * 1024
_TIMELINE_COS_CACHE_LOCK = threading.Lock()
_TIMELINE_COS_UPLOADED_KEYS: dict[str, int] = {}
_TIMELINE_COS_KEY_LOCKS: dict[str, threading.Lock] = {}

from fastapi import Depends, Header, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse, Response, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from ..db import AgentCommand, AgentPairCode, ExecutorNode, PlatformAccount, PublishAttempt, Record, now, uid
from ..local_workshop.demo_storage import get_workshop_cos_client, workshop_cos_prefix
from ..local_workshop.packs import PACK_DOWNLOAD_SEMAPHORE, load_pack_catalog, parse_range_header, resolve_pack_artifact
from .agent_installer import CURRENT_AGENT_VERSION, get_current_agent_package_meta, read_current_agent_script
from .node_dedup import (
    collect_duplicate_nodes_for,
    find_legacy_offline_match,
    merge_duplicate_nodes_into,
    node_priority_key,
    normalize_arch,
    normalize_hostname,
    normalize_machine_id,
    normalize_os_platform,
    reconcile_all_duplicate_nodes,
)
from .service import _apply_account_login_status
from .transport import (
    VALID_COMMAND_LANES,
    RelayEventBus,
    compute_media_lease_seconds,
    reap_stale_agent_commands,
    sanitize_summary,
)


class AgentRegisterInput(BaseModel):
    pair_code: str = Field(min_length=1, max_length=200)
    node_name: str = Field(default="本机执行端", max_length=80)
    vcat_version: str = Field(default="3.1.0", max_length=40)
    agent_version: str | None = Field(default=None, max_length=40)
    supports_self_upgrade: bool | None = Field(default=None)
    supports_self_uninstall: bool | None = Field(default=None)
    install_kind: str | None = Field(default=None, max_length=32)
    local_port: int | None = Field(default=None, ge=1024, le=65535)
    machine_id: str | None = Field(default=None, max_length=128)
    replace_node_id: str | None = Field(default=None, max_length=120)
    hostname: str | None = Field(default=None, max_length=120)
    os_platform: str | None = Field(default=None, max_length=32)
    arch: str | None = Field(default=None, max_length=32)


class AgentHeartbeatInput(BaseModel):
    mcp_ready: bool = True
    vcat_version: str = Field(default="3.1.0", max_length=40)
    capabilities: dict[str, Any] = Field(default_factory=dict)
    node_name: str | None = Field(default=None, max_length=80)
    local_port: int | None = Field(default=None, ge=1024, le=65535)
    accounts_snapshot: list[dict[str, Any]] | None = None
    machine_id: str | None = Field(default=None, max_length=128)


_normalize_machine_id = normalize_machine_id


class AgentProgressInput(BaseModel):
    stage: str | None = Field(default=None, max_length=60)
    phase: str | None = Field(default=None, max_length=60)
    percent: int | None = Field(default=None, ge=0, le=100)
    detail: str | None = Field(default=None, max_length=500)
    message: str | None = Field(default=None, max_length=500)
    downloaded_bytes: int | None = Field(default=None, ge=0)
    total_bytes: int | None = Field(default=None, ge=0)
    extend_lease_sec: int | None = Field(default=None, ge=60, le=1500)
    eta_seconds: int | None = Field(default=None, ge=0, le=86400)


class AgentResultInput(BaseModel):
    ok: bool
    status: str = Field(default="SUCCEEDED")
    payload: Any = None
    error_message: str | None = None
    error_class: str | None = None


class AgentLaunchReportInput(BaseModel):
    launch_id: str = Field(min_length=1, max_length=120)
    launch_token: str = Field(min_length=1, max_length=200)
    status: str = Field(min_length=1, max_length=32)
    error_code: str | None = Field(default=None, max_length=64)
    message: str | None = Field(default=None, max_length=600)
    requested_port: int | None = Field(default=None, ge=1024, le=65535)
    active_port: int | None = Field(default=None, ge=1024, le=65535)
    suggested_port: int | None = Field(default=None, ge=1024, le=65535)
    node_id: str | None = Field(default=None, max_length=120)
    node_name: str | None = Field(default=None, max_length=120)
    occupier: dict[str, Any] | None = None


def _parse_attempt_id_from_action(action_id: str) -> str | None:
    if not action_id.startswith("attempt-"):
        return None
    rest = action_id[len("attempt-"):]
    parts = rest.split("-")
    if len(parts) >= 2 and parts[-1].isdigit():
        return "-".join(parts[:-1])
    return rest or None


def register_agent_routes(app):
    if not hasattr(app.state, "relay_bus"):
        app.state.relay_bus = RelayEventBus()
    relay_bus: RelayEventBus = app.state.relay_bus
    try:
        reconcile_all_duplicate_nodes(app.state.Session, relay_bus=relay_bus)
    except Exception:
        logger.warning("Startup duplicate ExecutorNode reconciliation skipped due to error", exc_info=True)

    def agent_auth(authorization: str | None = Header(default=None)):
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(401, "缺少执行节点凭据")
        raw_secret = authorization[7:].strip()
        secret_hash = hashlib.sha256(raw_secret.encode()).hexdigest()
        with app.state.Session() as db:
            node = db.scalar(select(ExecutorNode).where(ExecutorNode.secret_hash == secret_hash))
            if not node or node.status == "revoked" or not node.secret_hash:
                raise HTTPException(401, "执行节点凭据无效或已吊销")
            return node

    def _parse_lanes_param(lanes: str | None) -> tuple[str, ...] | None:
        if not lanes:
            return None
        parsed = tuple(
            item.strip()
            for item in lanes.split(",")
            if item.strip() in VALID_COMMAND_LANES
        )
        return parsed or None

    def _try_lease_command(node_id: str, lanes: tuple[str, ...] | None = None) -> dict[str, Any] | None:
        with app.state.Session() as db:
            current_node = db.get(ExecutorNode, node_id)
            if not current_node or current_node.status == "revoked" or not current_node.secret_hash:
                raise HTTPException(401, "执行节点凭据无效或已吊销")
            q_check = select(AgentCommand.id).where(
                AgentCommand.node_id == node_id,
                AgentCommand.status == "queued",
            )
            if lanes is not None:
                if "throttled" in lanes:
                    q_check = q_check.where((AgentCommand.lane.in_(lanes)) | (AgentCommand.lane.is_(None)))
                elif lanes == ("skill_exec",):
                    q_check = q_check.where(AgentCommand.lane.in_(("skill_exec", "skill_fast", "skill_slow")))
                else:
                    q_check = q_check.where(AgentCommand.lane.in_(lanes))
            has_queued = db.scalar(q_check.limit(1))
            if not has_queued:
                return None

        with app.state.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            current_node = db.get(ExecutorNode, node_id)
            if not current_node or current_node.status == "revoked" or not current_node.secret_hash:
                db.commit()
                raise HTTPException(401, "执行节点凭据无效或已吊销")
            reap_stale_agent_commands(db, node_id=node_id)
            q_next = select(AgentCommand).where(
                AgentCommand.node_id == node_id,
                AgentCommand.status == "queued",
            )
            if lanes is not None:
                if "throttled" in lanes:
                    q_next = q_next.where((AgentCommand.lane.in_(lanes)) | (AgentCommand.lane.is_(None)))
                elif lanes == ("skill_exec",):
                    q_next = q_next.where(AgentCommand.lane.in_(("skill_exec", "skill_fast", "skill_slow")))
                else:
                    q_next = q_next.where(AgentCommand.lane.in_(lanes))
            row = db.scalar(
                q_next.order_by(AgentCommand.priority.asc(), AgentCommand.created_at.asc())
            )
            if not row:
                db.commit()
                return None
            eff_lane = (row.lane or "throttled").strip() or "throttled"
            if eff_lane == "instant_read":
                lease_sec = 90
            elif eff_lane in ("skill_exec", "skill_fast", "skill_slow"):
                lease_sec = 600
            elif eff_lane == "throttled" and not (row.media_refs_json or []):
                lease_sec = 120
            else:
                lease_sec = compute_media_lease_seconds(row.media_refs_json or [])
            row.status = "leased"
            row.lease_until = (datetime.now(timezone.utc) + timedelta(seconds=lease_sec)).isoformat()
            row.updated_at = now()
            cmd_payload = {
                "action_id": row.action_id,
                "tool_name": row.tool_name,
                "arguments": row.arguments_json,
                "media_refs": row.media_refs_json,
                "lane": eff_lane,
                "priority": int(row.priority if row.priority is not None else 50),
                "expires_at": row.expires_at,
                "requires_rate_limit": bool(row.requires_rate_limit if row.requires_rate_limit is not None else True),
            }
            db.commit()
            return cmd_payload

    @app.post("/internal/agents/register")
    def register_agent(data: AgentRegisterInput):
        code_hash = hashlib.sha256(data.pair_code.strip().encode()).hexdigest()
        clean_machine_id = _normalize_machine_id(data.machine_id)
        clean_replace_id = (data.replace_node_id or "").strip() or None
        clean_hostname = normalize_hostname(data.hostname)
        clean_os_platform = normalize_os_platform(data.os_platform)
        clean_arch = normalize_arch(data.arch)
        revoked_ids: list[str] = []
        notify_ids: list[str] = []
        merged_ids: list[str] = []
        with app.state.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            pair = db.scalar(select(AgentPairCode).where(AgentPairCode.code_hash == code_hash))
            if not pair or pair.used_at is not None or pair.expires_at < now():
                raise HTTPException(401, "配对码无效、已使用或已过期")

            owner_id = pair.owner_user_id or pair.created_by
            node_scope = (getattr(pair, "node_scope", None) or "client_local").strip() or "client_local"
            ts = now()

            # 1. Explicit replace_node_id (rebind_pair / protocol_repair): reuse in-place when owned by same user
            #    and not conflicting with a different known physical machine.
            reused_node: ExecutorNode | None = None
            if clean_replace_id and owner_id:
                cand = db.get(ExecutorNode, clean_replace_id)
                if (
                    cand is not None
                    and cand.transport_mode == "agent_relay"
                    and cand.node_scope == node_scope
                    and cand.owner_user_id == owner_id
                    and (not cand.machine_id or not clean_machine_id or cand.machine_id == clean_machine_id)
                ):
                    reused_node = cand

            # 2. Idempotent reuse by (owner_user_id, machine_id): same user re-pairing on the same physical machine
            #    rotates credentials in-place instead of inserting duplicate ExecutorNode records.
            if reused_node is None and owner_id and clean_machine_id:
                same_machine_rows = list(
                    db.scalars(
                        select(ExecutorNode).where(
                            ExecutorNode.owner_user_id == owner_id,
                            ExecutorNode.node_scope == node_scope,
                            ExecutorNode.transport_mode == "agent_relay",
                            ExecutorNode.machine_id == clean_machine_id,
                        )
                    )
                )
                if same_machine_rows:
                    same_machine_rows.sort(
                        key=lambda row: node_priority_key(row, relay_bus=relay_bus),
                        reverse=True,
                    )
                    reused_node = same_machine_rows[0]

            # 3. Legacy fallback reuse: offline/revoked legacy row (machine_id IS NULL) owned by same user
            #    matching exact distinctive hardware signature (hostname + os_platform + arch).
            if reused_node is None and owner_id and clean_hostname and clean_os_platform and clean_arch:
                reused_node = find_legacy_offline_match(
                    db,
                    owner_user_id=owner_id,
                    node_scope=node_scope,
                    hostname=clean_hostname,
                    os_platform=clean_os_platform,
                    arch=clean_arch,
                    relay_bus=relay_bus,
                )

            # User ↔ ExecutorNode is 1:N across distinct machines: keep other machines active.
            # If the user has no other active default client_local node yet, mark this node as default.
            has_default = False
            if owner_id and node_scope == "client_local":
                default_stmt = select(ExecutorNode.id).where(
                    ExecutorNode.owner_user_id == owner_id,
                    ExecutorNode.node_scope == "client_local",
                    ExecutorNode.status != "revoked",
                    ExecutorNode.is_default.is_(True),
                )
                if reused_node is not None:
                    default_stmt = default_stmt.where(ExecutorNode.id != reused_node.id)
                existing_default = db.scalar(default_stmt.limit(1))
                has_default = existing_default is not None

            raw_secret = "vcat_node_" + secrets.token_urlsafe(32)
            new_secret_hash = hashlib.sha256(raw_secret.encode()).hexdigest()
            caps: dict[str, Any] = {}
            if data.local_port:
                caps["local_port"] = int(data.local_port)
            if data.agent_version:
                caps["agent_version"] = data.agent_version.strip()
            if data.supports_self_upgrade is not None:
                caps["supports_self_upgrade"] = bool(data.supports_self_upgrade)
            if data.supports_self_uninstall is not None:
                caps["supports_self_uninstall"] = bool(data.supports_self_uninstall)
            if data.install_kind:
                caps["install_kind"] = data.install_kind.strip()[:32]
            if clean_machine_id:
                caps["machine_id"] = clean_machine_id
            if clean_hostname:
                caps["hostname"] = clean_hostname
            if clean_os_platform:
                caps["os_platform"] = clean_os_platform
            if clean_arch:
                caps["arch"] = clean_arch

            if reused_node is not None:
                incoming_name = (data.node_name or "").strip()
                if incoming_name and (not reused_node.name or incoming_name != "本机执行端"):
                    reused_node.name = incoming_name[:80]
                elif not reused_node.name:
                    reused_node.name = (pair.label or "本机执行端").strip()[:80]
                if clean_machine_id:
                    reused_node.machine_id = clean_machine_id
                reused_node.secret_hash = new_secret_hash
                reused_node.status = "online"
                reused_node.revoked_at = None
                reused_node.vcat_version = data.vcat_version
                merged_caps = dict(reused_node.capabilities_json or {})
                merged_caps.update(caps)
                reused_node.capabilities_json = merged_caps
                if owner_id and node_scope == "client_local" and not has_default:
                    reused_node.is_default = True
                reused_node.last_heartbeat_at = ts
                reused_node.updated_at = ts
                node = reused_node
                notify_ids.append(node.id)
            else:
                node = ExecutorNode(
                    id=uid(),
                    name=(data.node_name or pair.label or "本机执行端").strip()[:80],
                    node_scope=node_scope,
                    owner_user_id=owner_id,
                    machine_id=clean_machine_id,
                    transport_mode="agent_relay",
                    secret_hash=new_secret_hash,
                    status="online",
                    vcat_version=data.vcat_version,
                    capabilities_json=caps,
                    is_default=(bool(owner_id) and node_scope == "client_local" and not has_default),
                    last_heartbeat_at=ts,
                )
                db.add(node)
                db.flush()

            # Sweep any remaining same-machine duplicate rows (extra same machine_id or offline legacy rows).
            extra_dups = collect_duplicate_nodes_for(db, keep=node, relay_bus=relay_bus)
            if extra_dups:
                merged_ids = merge_duplicate_nodes_into(db, node, extra_dups, reason="agent_register", ts=ts)
            pair.used_at = ts
            db.commit()
            pkg_meta = get_current_agent_package_meta()
            result = {
                "node_id": node.id,
                "node_name": node.name,
                "node_scope": node.node_scope,
                "owner_user_id": node.owner_user_id,
                "machine_id": node.machine_id,
                "node_secret": raw_secret,
                "is_default": bool(node.is_default),
                "reused": bool(reused_node is not None),
                "merged_old_nodes": len(merged_ids),
                "revoked_old_nodes": len(revoked_ids),
                "expected_agent_version": pkg_meta["version"],
                "package_sha256": pkg_meta["sha256"],
            }
        for rid in [*revoked_ids, *notify_ids, *merged_ids]:
            relay_bus.notify_command(rid)
        return result

    @app.post("/internal/agents/heartbeat")
    def heartbeat(data: AgentHeartbeatInput, node: ExecutorNode = Depends(agent_auth)):
        with app.state.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            row = db.get(ExecutorNode, node.id)
            if not row or row.status == "revoked" or not row.secret_hash:
                db.commit()
                raise HTTPException(401, "执行节点凭据无效或已吊销")
            row.status = "online" if data.mcp_ready else "mcp_error"
            if data.node_name is not None:
                clean_name = data.node_name.strip()
                if clean_name:
                    row.name = clean_name
            row.vcat_version = data.vcat_version
            row.last_heartbeat_at = now()
            incoming_caps = data.capabilities if isinstance(data.capabilities, dict) else {}
            incoming_machine_id = _normalize_machine_id(data.machine_id or incoming_caps.get("machine_id"))
            if incoming_machine_id:
                row.machine_id = incoming_machine_id
            merged_caps = dict(row.capabilities_json or {})
            if incoming_caps:
                merged_caps.update(incoming_caps)
                # Keep remote self-management capability flags authoritative per heartbeat
                # so legacy agents without these fields never inherit stale True flags.
                merged_caps["supports_self_upgrade"] = bool(incoming_caps.get("supports_self_upgrade", False))
                merged_caps["supports_self_uninstall"] = bool(incoming_caps.get("supports_self_uninstall", False))
                if "agent_version" not in incoming_caps:
                    merged_caps.pop("agent_version", None)
            if incoming_machine_id:
                merged_caps["machine_id"] = incoming_machine_id
            elif row.machine_id:
                merged_caps["machine_id"] = row.machine_id
            merged_caps["mcp_ready"] = bool(data.mcp_ready)
            if data.mcp_ready:
                merged_caps["mcp_error"] = None
            if data.local_port:
                merged_caps["local_port"] = int(data.local_port)
            row.capabilities_json = merged_caps
            ts = now()
            row.updated_at = ts
            merged_ids: list[str] = []
            if row.owner_user_id and row.node_scope == "client_local" and row.machine_id:
                extra_dups = collect_duplicate_nodes_for(db, keep=row, relay_bus=relay_bus)
                if extra_dups:
                    merged_ids = merge_duplicate_nodes_into(db, row, extra_dups, reason="agent_heartbeat", ts=ts)
            synced_accounts = 0
            status_changed = 0
            if data.mcp_ready and isinstance(data.accounts_snapshot, list) and data.accounts_snapshot:
                snap_by_uid_plat: dict[tuple[str, str], dict[str, Any]] = {}
                snap_by_uid: dict[str, dict[str, Any]] = {}
                for item in data.accounts_snapshot[:500]:
                    if not isinstance(item, dict):
                        continue
                    v_uid = str(item.get("uid") or "").strip()
                    if not v_uid:
                        continue
                    plat = str(item.get("platform") or "").strip()
                    if plat:
                        snap_by_uid_plat[(v_uid, plat)] = item
                    snap_by_uid.setdefault(v_uid, item)
                if snap_by_uid:
                    owner_id = row.owner_user_id
                    if owner_id:
                        stmt = select(PlatformAccount).where(
                            PlatformAccount.active.is_(True),
                            PlatformAccount.platform != "GongZhongHao",
                            PlatformAccount.vendor_uid.in_(list(snap_by_uid.keys())),
                            (PlatformAccount.owner_user_id == owner_id) | (PlatformAccount.node_id == row.id),
                        )
                    else:
                        stmt = select(PlatformAccount).where(
                            PlatformAccount.active.is_(True),
                            PlatformAccount.platform != "GongZhongHao",
                            PlatformAccount.vendor_uid.in_(list(snap_by_uid.keys())),
                            PlatformAccount.node_id == row.id,
                        )
                    for acc in db.scalars(stmt):
                        snap = snap_by_uid_plat.get((acc.vendor_uid, acc.platform or "")) or snap_by_uid.get(acc.vendor_uid)
                        if not snap:
                            continue
                        new_nick = str(snap.get("nickname") or "").strip()
                        if new_nick and new_nick != acc.nickname:
                            acc.nickname = new_nick
                        raw_status = str(snap.get("login_status") or snap.get("loginStatus") or "").strip()
                        if raw_status:
                            if _apply_account_login_status(acc, raw_status, source="agent_heartbeat", checked_at=ts):
                                status_changed += 1
                        else:
                            acc.login_checked_at = ts
                        synced_accounts += 1
            db.commit()
            pkg_meta = get_current_agent_package_meta()
            from ..local_workshop.tool_landscape import get_runtime_policy

            rt_policy = get_runtime_policy(db)
            agent_policy_ver = str(incoming_caps.get("runtime_policy_version") or "").strip()
            res_body = {
                "ok": True,
                "node_id": row.id,
                "node_name": row.name,
                "owner_user_id": row.owner_user_id,
                "status": row.status,
                "machine_id": row.machine_id,
                "merged_old_nodes": len(merged_ids),
                "accounts_synced": synced_accounts,
                "accounts_changed": status_changed,
                "expected_agent_version": pkg_meta["version"],
                "package_sha256": pkg_meta["sha256"],
                "runtime_policy_version": rt_policy["policy_version"],
            }
            if agent_policy_ver != rt_policy["policy_version"]:
                res_body["runtime_policy"] = rt_policy
        for rid in merged_ids:
            relay_bus.notify_command(rid)
        return res_body

    def _mark_long_poll(node_id: str) -> None:
        with app.state.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            row = db.get(ExecutorNode, node_id)
            if not row or row.status == "revoked" or not row.secret_hash:
                db.commit()
                raise HTTPException(401, "执行节点凭据无效或已吊销")
            row.last_heartbeat_at = now()
            caps = dict(row.capabilities_json or {})
            if row.status == "offline":
                row.status = "online" if caps.get("mcp_ready", True) else "mcp_error"
            caps["channel"] = "long_poll"
            row.capabilities_json = caps
            row.updated_at = now()
            db.commit()

    @app.post("/internal/agents/poll")
    async def poll_command(wait: float = 0.0, lanes: str | None = None, node: ExecutorNode = Depends(agent_auth)):
        wait_sec = max(0.0, min(float(wait), 30.0))
        parsed_lanes = _parse_lanes_param(lanes)
        cmd_payload = await asyncio.to_thread(_try_lease_command, node.id, parsed_lanes)
        if cmd_payload is not None or wait_sec <= 0.0:
            return {"command": cmd_payload}

        await asyncio.to_thread(_mark_long_poll, node.id)

        deadline = time.monotonic() + wait_sec
        loop = asyncio.get_running_loop()
        wake_event = asyncio.Event()
        with relay_bus.track_poller(node.id):
            relay_bus.subscribe_command(node.id, loop, wake_event, lanes=parsed_lanes)
            try:
                while True:
                    wake_event.clear()
                    cmd_payload = await asyncio.to_thread(_try_lease_command, node.id, parsed_lanes)
                    if cmd_payload is not None:
                        return {"command": cmd_payload}
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return {"command": None}
                    try:
                        await asyncio.wait_for(wake_event.wait(), timeout=min(remaining, 1.0))
                    except asyncio.TimeoutError:
                        pass
            finally:
                relay_bus.unsubscribe_command(node.id, loop, wake_event, lanes=parsed_lanes)

    @app.post("/internal/agents/commands/{action_id}/progress")
    def report_progress(action_id: str, data: AgentProgressInput, node: ExecutorNode = Depends(agent_auth)):
        ts = now()
        extend_sec = max(180, min(int(data.extend_lease_sec or 300), 1500))
        extended_lease = (datetime.now(timezone.utc) + timedelta(seconds=extend_sec)).isoformat()
        stage = (data.stage or data.phase or "running").strip() or "running"
        raw_detail = data.detail if data.detail is not None else (data.message or "")
        pct = data.percent
        if pct is None and data.downloaded_bytes is not None and data.total_bytes and data.total_bytes > 0:
            pct = max(0, min(100, int(round(data.downloaded_bytes * 100 / data.total_bytes))))
        with app.state.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            row = db.scalar(select(AgentCommand).where(AgentCommand.action_id == action_id, AgentCommand.node_id == node.id))
            if not row:
                raise HTTPException(404, "指令不存在")
            if row.status in ("succeeded", "failed", "unknown"):
                db.commit()
                return {"ok": True, "status": row.status}
            if row.status == "queued":
                row.status = "leased"
            if not row.lease_until or row.lease_until < extended_lease:
                row.lease_until = extended_lease
            progress_info = {
                "stage": stage,
                "percent": pct,
                "detail": sanitize_summary(raw_detail) if raw_detail else "",
                "downloaded_bytes": data.downloaded_bytes,
                "total_bytes": data.total_bytes,
                "eta_seconds": data.eta_seconds,
                "updated_at": ts,
            }
            row.progress_json = progress_info
            row.updated_at = ts

            node_row = db.get(ExecutorNode, node.id)
            if node_row and node_row.status != "revoked":
                node_row.last_heartbeat_at = ts
                node_row.updated_at = ts

            att_id = _parse_attempt_id_from_action(action_id)
            if att_id:
                att = db.get(PublishAttempt, att_id)
                if att and att.state == "SUBMITTING":
                    if not att.lease_until or att.lease_until < extended_lease:
                        att.lease_until = extended_lease
                    att.last_progress_at = ts
                    if progress_info["detail"]:
                        att.verification_detail = str(progress_info["detail"])
                    att.updated_at = ts
            db.commit()
        return {"ok": True, "lease_until": extended_lease}

    @app.get("/internal/agents/package")
    def download_agent_upgrade_script(node: ExecutorNode = Depends(agent_auth)):
        raw, digest = read_current_agent_script()
        return Response(
            content=raw,
            media_type="text/x-python; charset=utf-8",
            headers={
                "X-Agent-Version": CURRENT_AGENT_VERSION,
                "X-Package-Sha256": digest,
                "Cache-Control": "no-store",
            },
        )

    @app.get("/internal/agents/plugin-packs/catalog")
    def get_plugin_packs_catalog(node: ExecutorNode = Depends(agent_auth)):
        return load_pack_catalog(app.state.data_dir)

    @app.get("/internal/agents/plugin-packs/{pack_id}/{version}/{platform_key}")
    def download_plugin_pack(
        pack_id: str,
        version: str,
        platform_key: str,
        range_header: str | None = Header(default=None, alias="Range"),
        node: ExecutorNode = Depends(agent_auth),
    ):
        try:
            resolved = resolve_pack_artifact(app.state.data_dir, pack_id, version, platform_key)
        except ValueError as exc:
            raise HTTPException(422, str(exc))
        if not resolved:
            raise HTTPException(404, f"插件包不存在: {pack_id}@{version} ({platform_key})")
        file_path, art = resolved

        # When COS/OSS is active and this pack is synced, 302 redirect straight to COS Presigned GET (0 server bandwidth!)
        cos_client = get_workshop_cos_client(app.state.data_dir)
        cos_key = str(art.get("cos_object_key") or "").strip()
        if cos_client is not None and cos_key:
            cos_url = cos_client.presign_get_url(
                cos_key,
                expires_in=1800,
                attachment_filename=str(art.get("filename") or (file_path.name if file_path else f"{pack_id}-{version}-{platform_key}.tar.gz")),
            )
            return RedirectResponse(
                url=cos_url,
                status_code=302,
                headers={
                    "X-Pack-Sha256": str(art.get("sha256") or ""),
                    "X-Pack-Version": str(art.get("version") or version),
                    "X-Storage-Mode": "oss",
                    "X-Cos-Object-Key": cos_key,
                    "Cache-Control": "no-store",
                },
            )

        if file_path is None or not file_path.is_file():
            raise HTTPException(404, f"插件包本地文件缺失且未启用 COS: {pack_id}@{version} ({platform_key})")

        total_size = file_path.stat().st_size
        byte_range = parse_range_header(range_header, total_size)
        start, end = byte_range if byte_range is not None else (0, max(0, total_size - 1))
        chunk_len = (end - start + 1) if total_size > 0 else 0

        if not PACK_DOWNLOAD_SEMAPHORE.acquire(blocking=True, timeout=15.0):
            raise HTTPException(503, "服务端插件包下载并发已满，请稍后重试")

        def _iter_file():
            try:
                with file_path.open("rb") as fh:
                    fh.seek(start)
                    remaining = chunk_len
                    while remaining > 0:
                        data = fh.read(min(256 * 1024, remaining))
                        if not data:
                            break
                        remaining -= len(data)
                        yield data
            finally:
                PACK_DOWNLOAD_SEMAPHORE.release()

        headers = {
            "Accept-Ranges": "bytes",
            "Content-Length": str(chunk_len),
            "Content-Disposition": f'attachment; filename="{art.get("filename") or file_path.name}"',
            "X-Pack-Sha256": str(art.get("sha256") or ""),
            "X-Pack-Version": str(art.get("version") or version),
            "Cache-Control": "no-store",
        }
        status_code = 200
        if byte_range is not None:
            status_code = 206
            headers["Content-Range"] = f"bytes {start}-{end}/{total_size}"
        return StreamingResponse(
            _iter_file(),
            status_code=status_code,
            media_type="application/gzip",
            headers=headers,
        )

    def _resolve_timeline_cos_min_bytes() -> int:
        raw = str(os.environ.get("ACQ_TIMELINE_BUNDLE_COS_MIN_BYTES") or "").strip()
        if raw.isdigit():
            return max(0, int(raw))
        return TIMELINE_BUNDLE_COS_MIN_BYTES

    def _sha256_local_file(file_path: Path) -> str:
        h = hashlib.sha256()
        with file_path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                h.update(chunk)
        return h.hexdigest()

    def _maybe_redirect_timeline_bundle_to_cos(
        file_path: Path,
        *,
        pm_id: str,
        bname: str,
        ref_sha256: str = "",
    ) -> RedirectResponse | None:
        try:
            file_size = file_path.stat().st_size
        except OSError:
            return None
        if file_size <= _resolve_timeline_cos_min_bytes():
            return None
        cos_client = get_workshop_cos_client(app.state.data_dir)
        if cos_client is None:
            return None
        clean_sha = str(ref_sha256 or "").strip().lower()
        if not re.fullmatch(r"[0-9a-f]{64}", clean_sha):
            clean_sha = _sha256_local_file(file_path)
        cos_key = f"{workshop_cos_prefix('timeline-bundles')}/{pm_id}/{clean_sha[:16]}_{bname}"
        with _TIMELINE_COS_CACHE_LOCK:
            key_lock = _TIMELINE_COS_KEY_LOCKS.setdefault(cos_key, threading.Lock())
        try:
            with key_lock:
                with _TIMELINE_COS_CACHE_LOCK:
                    cached_size = _TIMELINE_COS_UPLOADED_KEYS.get(cos_key)
                if cached_size != file_size:
                    meta = None
                    if hasattr(cos_client, "head_object"):
                        meta = cos_client.head_object(cos_key)
                    if not (isinstance(meta, dict) and meta.get("exists") and int(meta.get("size_bytes") or 0) == file_size):
                        ctype = mimetypes.guess_type(bname)[0] or "application/octet-stream"
                        if hasattr(cos_client, "put_file"):
                            cos_client.put_file(cos_key, file_path, content_type=ctype)
                        else:
                            cos_client.put_object(cos_key, file_path.read_bytes(), content_type=ctype)
                    with _TIMELINE_COS_CACHE_LOCK:
                        if len(_TIMELINE_COS_UPLOADED_KEYS) >= 512:
                            oldest_key = next(iter(_TIMELINE_COS_UPLOADED_KEYS))
                            _TIMELINE_COS_UPLOADED_KEYS.pop(oldest_key, None)
                            _TIMELINE_COS_KEY_LOCKS.pop(oldest_key, None)
                        _TIMELINE_COS_UPLOADED_KEYS[cos_key] = file_size
            cos_url = cos_client.presign_get_url(
                cos_key,
                expires_in=1800,
                attachment_filename=bname,
            )
            return RedirectResponse(
                url=cos_url,
                status_code=302,
                headers={
                    "X-Storage-Mode": "oss",
                    "X-Cos-Object-Key": cos_key,
                    "X-File-Sha256": clean_sha,
                    "Cache-Control": "no-store",
                },
            )
        except Exception as exc:
            logger.warning(
                "timeline_bundle COS 302 offload failed, falling back to local FileResponse (pm_id=%s file=%s): %s",
                pm_id,
                bname,
                exc,
            )
            return None

    @app.get("/internal/agents/assets/{asset_id:path}")
    def download_asset(asset_id: str, action_id: str, request: Request, node: ExecutorNode = Depends(agent_auth)):
        supports_redirect = request.headers.get("x-supports-oss-redirect", "").strip() == "1"
        timeline_target: tuple[str, str, Path, str] | None = None
        with app.state.Session() as db:
            cmd = db.scalar(
                select(AgentCommand).where(
                    AgentCommand.action_id == action_id,
                    AgentCommand.node_id == node.id,
                    AgentCommand.status.in_(("queued", "leased")),
                )
            )
            if not cmd:
                raise HTTPException(403, "节点无权下载此资产")
            matched_ref = next(
                (m for m in (cmd.media_refs_json or []) if isinstance(m, dict) and m.get("asset_id") == asset_id),
                None,
            )
            if matched_ref is None:
                raise HTTPException(403, "资产未在指令白名单内")
            if asset_id.startswith("asr_staging:") or asset_id.startswith("asr_staging__"):
                sep = ":" if asset_id.startswith("asr_staging:") else "__"
                parts = asset_id.split(sep, 2)
                if len(parts) != 3:
                    raise HTTPException(404, "ASR 临时音频路径无效")
                _, token, fname = parts
                if not re.match(r"^[A-Za-z0-9_-]{6,64}$", token) or not re.match(r"^media\.[a-z0-9]{2,5}$", fname):
                    raise HTTPException(403, "非法的 ASR 临时音频路径")
                path = (app.state.data_dir / "asr-staging" / token / fname).resolve()
                if not path.is_file():
                    raise HTTPException(404, "ASR 临时音频已清理或不存在")
                return FileResponse(path, filename=fname)
            if asset_id.startswith("timeline_bundle:") or asset_id.startswith("timeline_bundle__"):
                sep = ":" if asset_id.startswith("timeline_bundle:") else "__"
                parts = asset_id.split(sep, 2)
                if len(parts) != 3:
                    raise HTTPException(404, "时间轴舞台包路径无效")
                _, pm_id, bname = parts
                if not re.match(r"^[A-Za-z0-9_-]{4,80}$", pm_id) or bname not in (
                    "timeline-bundle.tar.gz",
                    "pixel-bundle.tar.gz",
                    "mix.m4a",
                    "narration.m4a",
                    "narration.mp3",
                    "narration.wav",
                    "presenter-source.mp4",
                    "explainer-source.mp4",
                ):
                    raise HTTPException(403, "非法的时间轴舞台包文件名")
                path = (app.state.data_dir / "pixel-media" / pm_id / bname).resolve()
                timeline_target = (pm_id, bname, path, str(matched_ref.get("sha256") or ""))
            elif asset_id.startswith("pixel_media:") or asset_id.startswith("pixel_media__"):
                sep = ":" if asset_id.startswith("pixel_media:") else "__"
                parts = asset_id.split(sep, 2)
                if len(parts) != 3:
                    raise HTTPException(404, "历史媒体资产路径无效")
                _, pm_id, kind = parts
                pm_rec = db.get(Record, pm_id)
                if not pm_rec or pm_rec.kind != "pixel_media_jobs":
                    raise HTTPException(404, "历史媒体记录不存在")
                fname = ((pm_rec.payload or {}).get("outputs") or {}).get(kind)
                if not fname:
                    raise HTTPException(404, "历史媒体文件未就绪")
                path = app.state.data_dir / "pixel-media" / pm_id / str(fname)
                if not path.is_file():
                    path = app.state.data_dir / "pixel_media" / pm_id / str(fname)
                if not path.is_file():
                    raise HTTPException(404, "历史媒体文件缺失")
                return FileResponse(path, filename=str(fname))
            else:
                asset = db.get(Record, asset_id)
                if not asset or asset.kind != "assets":
                    raise HTTPException(404, "资产不存在")
                asset_payload = dict(asset.payload or {})
                if asset_payload.get("storage_mode") == "local_path":
                    raise HTTPException(409, "本机路径资产不支持从服务端下载")
                filename = asset_payload.get("filename") or f"{asset_id}.bin"
        if timeline_target is not None:
            from ..local_workshop.reusable_artifacts import (
                resolve_indexed_cos_download,
                restore_scope_files_from_store,
            )

            pm_id, bname, path, ref_sha256 = timeline_target
            local_exists = path.is_file()
            if not local_exists:
                with app.state.Session() as rdb:
                    if supports_redirect:
                        indexed = resolve_indexed_cos_download(
                            app,
                            rdb,
                            scope_kinds=("bundle", "classic_presenter"),
                            scope_id=pm_id,
                            filename=bname,
                            ref_sha256=ref_sha256,
                        )
                        if indexed is not None:
                            return RedirectResponse(
                                url=indexed["url"],
                                status_code=302,
                                headers={
                                    "X-Storage-Mode": "oss",
                                    "X-Cos-Object-Key": indexed["cos_object_key"],
                                    "X-File-Sha256": indexed["sha256"],
                                    "X-Recovered-From": "cos_index",
                                    "Cache-Control": "no-store",
                                },
                            )
                    # Fallback for legacy agents without redirect support: restore from COS onto local disk
                    for sk in ("bundle", "classic_presenter"):
                        res_map = restore_scope_files_from_store(
                            app,
                            rdb,
                            scope_kind=sk,
                            scope_id=pm_id,
                            work_dir=path.parent,
                            filenames=(bname,),
                        )
                        if res_map.get(bname) in ("local", "cos") and path.is_file():
                            local_exists = True
                            break
                if not local_exists:
                    raise HTTPException(404, "时间轴舞台包文件未就绪")

            if supports_redirect:
                try:
                    fsize = path.stat().st_size
                except OSError:
                    fsize = 0
                if fsize > _resolve_timeline_cos_min_bytes():
                    with app.state.Session() as rdb:
                        indexed = resolve_indexed_cos_download(
                            app,
                            rdb,
                            scope_kinds=("bundle", "classic_presenter"),
                            scope_id=pm_id,
                            filename=bname,
                            ref_sha256=ref_sha256,
                        )
                    if indexed is not None:
                        return RedirectResponse(
                            url=indexed["url"],
                            status_code=302,
                            headers={
                                "X-Storage-Mode": "oss",
                                "X-Cos-Object-Key": indexed["cos_object_key"],
                                "X-File-Sha256": indexed["sha256"],
                                "X-Recovered-From": "cos_index",
                                "Cache-Control": "no-store",
                            },
                        )
                redirect_resp = _maybe_redirect_timeline_bundle_to_cos(
                    path,
                    pm_id=pm_id,
                    bname=bname,
                    ref_sha256=ref_sha256,
                )
                if redirect_resp is not None:
                    return redirect_resp
            return FileResponse(path, filename=bname)
        path = app.state.data_dir / "assets" / asset_id
        storage = getattr(app.state, "storage", None)
        if storage is not None:
            return storage.stream_or_redirect_for_agent(
                asset_payload,
                path,
                filename=filename,
                supports_redirect=supports_redirect,
            )
        if not path.is_file():
            raise HTTPException(404, "资产文件缺失")
        return FileResponse(path, filename=filename)

    @app.put("/internal/agents/pixel-media/{job_id}/artifact/{kind}")
    async def upload_pixel_media_artifact(
        job_id: str,
        kind: str,
        request: Request,
        node: ExecutorNode = Depends(agent_auth),
    ):
        import hashlib as _hl

        kind_map = {
            "video": "video.mp4",
            "portrait": "cover-portrait.png",
            "landscape": "cover-landscape.png",
            "contact_sheet": "contact-sheet-9.png",
        }
        if not re.match(r"^[A-Za-z0-9_-]{4,80}$", job_id) or kind not in kind_map:
            raise HTTPException(422, "非法的任务 ID 或产物类型")
        action_id = (request.headers.get("x-action-id") or "").strip()
        if not action_id:
            raise HTTPException(403, "缺少 X-Action-Id 指令标识")
        with app.state.Session() as db:
            cmd = db.scalar(
                select(AgentCommand).where(
                    AgentCommand.action_id == action_id,
                    AgentCommand.node_id == node.id,
                    AgentCommand.status.in_(("queued", "leased")),
                )
            )
            if not cmd:
                raise HTTPException(403, "节点无权回传该任务产物")
            cmd_job_id = str((cmd.arguments_json or {}).get("job_id") or "")
            if cmd_job_id and cmd_job_id != job_id:
                raise HTTPException(403, "回传目标与指令任务不匹配")

        fname = kind_map[kind]
        work_dir = (app.state.data_dir / "pixel-media" / job_id).resolve()
        work_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp_path = work_dir / f".{fname}.{node.id[:8]}.upload.tmp"
        dest_path = work_dir / fname
        max_bytes = 100 * 1024 * 1024
        hasher = _hl.sha256()
        written = 0
        try:
            with tmp_path.open("wb") as fh:
                async for chunk in request.stream():
                    if not chunk:
                        continue
                    written += len(chunk)
                    if written > max_bytes:
                        raise HTTPException(413, "上传产物超过 100 MB 上限")
                    hasher.update(chunk)
                    fh.write(chunk)
            if written <= 0:
                raise HTTPException(422, "上传产物为空")
            expected_sha = (request.headers.get("x-file-sha256") or "").strip().lower()
            actual_sha = hasher.hexdigest()
            if expected_sha and actual_sha != expected_sha:
                raise HTTPException(422, "上传产物 SHA-256 校验不一致")
            tmp_path.replace(dest_path)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise
        return {
            "ok": True,
            "job_id": job_id,
            "kind": kind,
            "filename": fname,
            "size_bytes": written,
            "sha256": actual_sha,
        }

    @app.put("/internal/agents/social-cards/{job_id}/artifact/{filename}")
    async def upload_social_card_artifact(
        job_id: str,
        filename: str,
        request: Request,
        node: ExecutorNode = Depends(agent_auth),
    ):
        """Allow thick client to upload rendered legacy social-card PNGs directly into data_dir/social-cards/{job_id}/."""
        import hashlib as _hl

        if not re.match(r"^[A-Za-z0-9_-]{4,80}$", job_id) or not re.match(r"^[A-Za-z0-9_.-]{3,80}\.(png|jpg|jpeg|webp)$", filename):
            raise HTTPException(422, "非法的卡片任务 ID 或文件名")
        action_id = (request.headers.get("x-action-id") or "").strip()
        if not action_id:
            raise HTTPException(403, "缺少 X-Action-Id 指令标识")
        with app.state.Session() as db:
            cmd = db.scalar(
                select(AgentCommand).where(
                    AgentCommand.action_id == action_id,
                    AgentCommand.node_id == node.id,
                    AgentCommand.status.in_(("queued", "leased")),
                )
            )
            if not cmd:
                raise HTTPException(403, "节点无权回传该卡片产物")
        work_dir = (app.state.data_dir / "social-cards" / job_id).resolve()
        work_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        dest_path = (work_dir / filename).resolve()
        if not dest_path.is_relative_to(work_dir):
            raise HTTPException(403, "卡片回传路径越界")
        tmp_path = work_dir / f".{filename}.{node.id[:8]}.tmp"
        hasher = _hl.sha256()
        written = 0
        try:
            with tmp_path.open("wb") as fh:
                async for chunk in request.stream():
                    if not chunk:
                        continue
                    written += len(chunk)
                    if written > 25 * 1024 * 1024:
                        raise HTTPException(413, "单张卡片超过 25 MB 上限")
                    hasher.update(chunk)
                    fh.write(chunk)
            if written <= 0:
                raise HTTPException(422, "上传卡片为空")
            tmp_path.replace(dest_path)
        finally:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
        return {"ok": True, "filename": filename, "size_bytes": written, "sha256": hasher.hexdigest()}

    @app.post("/internal/agents/commands/{action_id}/result")
    def submit_result(action_id: str, data: AgentResultInput, node: ExecutorNode = Depends(agent_auth)):
        with app.state.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            row = db.scalar(select(AgentCommand).where(AgentCommand.action_id == action_id, AgentCommand.node_id == node.id))
            if not row:
                raise HTTPException(404, "指令不存在")
            if row.status in ("succeeded", "failed", "unknown", "expired", "paused"):
                db.commit()
                relay_bus.notify_result(action_id)
                return {"ok": True, "idempotent": True, "status": row.status}
            if data.status == "EXPIRED":
                normalized = "expired"
            elif data.status == "PAUSED_PREEMPTED":
                normalized = "paused"
            else:
                normalized = "succeeded" if data.ok else ("unknown" if data.status == "UNKNOWN" else "failed")
            row.status = normalized
            row.result_json = {
                "ok": data.ok,
                "status": data.status,
                "payload": data.payload,
                "error_class": data.error_class,
                "error_message": sanitize_summary(data.error_message) if data.error_message else None,
            }
            ts_done = now()
            row.finished_at = ts_done
            row.updated_at = ts_done
            node_row = db.get(ExecutorNode, node.id)
            if node_row and node_row.status != "revoked":
                node_row.last_heartbeat_at = ts_done
                node_row.updated_at = ts_done
            db.commit()
        had_sync_waiter = relay_bus.notify_result(action_id)

        # If the synchronous HTTP caller already returned IN_PROGRESS (e.g. >45s large video download),
        # finalize the corresponding SUBMITTING PublishAttempt asynchronously in background.
        ops_service = getattr(app.state, "ops_service", None)
        if ops_service is not None and action_id.startswith("attempt-"):
            def _bg_finalize():
                try:
                    # Brief yield so an active synchronous waiter gets first shot at finalizing
                    time.sleep(1.5 if had_sync_waiter else 0.25)
                    ops_service.handle_async_command_result(action_id)
                except Exception:
                    logger.exception("Async command result finalization failed for action %s", action_id)
            _FINALIZE_EXECUTOR.submit(_bg_finalize)
        elif action_id.startswith("workshop-"):
            def _bg_finalize_workshop():
                try:
                    from ..local_workshop.service import handle_workshop_command_finished

                    handle_workshop_command_finished(app, action_id)
                except Exception:
                    logger.exception("Async workshop command finalization failed for action %s", action_id)
            _FINALIZE_EXECUTOR.submit(_bg_finalize_workshop)

        return {"ok": True, "status": normalized}

    @app.post("/internal/agents/launch-report")
    def submit_launch_report(data: AgentLaunchReportInput):
        ops_service = getattr(app.state, "ops_service", None)
        if ops_service is None:
            raise HTTPException(503, "运营服务尚未初始化")
        return ops_service.record_agent_launch_report(
            launch_id=data.launch_id,
            launch_token=data.launch_token,
            status=data.status,
            error_code=data.error_code,
            message=data.message,
            requested_port=data.requested_port,
            active_port=data.active_port,
            suggested_port=data.suggested_port,
            node_id=data.node_id,
            node_name=data.node_name,
            occupier=data.occupier,
        )
