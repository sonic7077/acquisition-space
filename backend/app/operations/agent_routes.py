"""Internal agent relay endpoints for both server_relay and client_local agents."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import secrets
import time
from typing import Any

from fastapi import Depends, Header, HTTPException, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import select

from ..db import AgentCommand, AgentPairCode, ExecutorNode, Record, now, uid
from .agent_installer import CURRENT_AGENT_VERSION, read_current_agent_script
from .media_storage import MediaStorageService, ensure_node_upload_key, extract_client_ip
from .promoter_probe import apply_promoter_identity_to_node
from .transport import RelayEventBus, sanitize_summary


class AgentRegisterInput(BaseModel):
    pair_code: str = Field(min_length=1, max_length=200)
    node_name: str = Field(default="渠道推广器执行节点", max_length=80)
    vcat_version: str = Field(default="3.1.0", max_length=40)
    promoter_identity: dict[str, Any] | None = None
    network_profile: dict[str, Any] | None = None
    storage_pool_id: str | None = Field(default=None, max_length=120)
    storage_pool_type: str | None = Field(default=None, max_length=20)
    mount_root: str | None = Field(default=None, max_length=500)
    mount_healthy: bool | None = None
    lan_zone: str | None = Field(default=None, max_length=80)


class AgentHeartbeatInput(BaseModel):
    mcp_ready: bool = True
    vcat_version: str = Field(default="3.1.0", max_length=40)
    capabilities: dict[str, Any] = Field(default_factory=dict)
    node_name: str | None = Field(default=None, max_length=80)
    promoter_identity: dict[str, Any] | None = None
    network_profile: dict[str, Any] | None = None
    storage_pool_id: str | None = Field(default=None, max_length=120)
    storage_pool_type: str | None = Field(default=None, max_length=20)
    mount_root: str | None = Field(default=None, max_length=500)
    mount_healthy: bool | None = None
    lan_zone: str | None = Field(default=None, max_length=80)
    gc_deleted_replicas: list[str] = Field(default_factory=list)


class AgentResultInput(BaseModel):
    ok: bool
    status: str = Field(default="SUCCEEDED")
    payload: Any = None
    error_message: str | None = None


class AgentReplicaReportInput(BaseModel):
    asset_id: str = Field(min_length=1, max_length=120)
    storage_pool_id: str | None = Field(default=None, max_length=120)
    target_node_id: str | None = Field(default=None, max_length=120)
    relative_path: str = Field(default="", max_length=300)
    sha256: str = Field(default="", max_length=128)
    bytes: int = 0
    status: str = Field(default="ready", max_length=40)
    job_id: str | None = Field(default=None, max_length=120)
    transfer_mbps: float | None = None
    error_message: str | None = None
    commit_receipt: dict[str, Any] | None = None


class AgentLinkMetricsReportInput(BaseModel):
    results: list[dict[str, Any]] = Field(default_factory=list)


def register_agent_routes(app):
    if not hasattr(app.state, "relay_bus"):
        app.state.relay_bus = RelayEventBus()
    relay_bus: RelayEventBus = app.state.relay_bus
    if not hasattr(app.state, "media_storage"):
        app.state.media_storage = MediaStorageService(app)
    media_storage: MediaStorageService = app.state.media_storage

    def _apply_media_profile(node: ExecutorNode, data, egress_ip: str) -> bool:
        """Apply agent media/storage profile fields. Returns True if endpoints changed."""
        prev_eps = (node.network_profile_json or {}).get("endpoints") if isinstance(node.network_profile_json, dict) else None
        if egress_ip:
            node.egress_ip = egress_ip
        prof_in = data.network_profile if isinstance(data.network_profile, dict) else {}
        if prof_in:
            merged = dict(node.network_profile_json or {})
            merged.update(prof_in)
            node.network_profile_json = merged
        pool_id = (data.storage_pool_id or prof_in.get("storage_pool_id") or "").strip()
        if pool_id:
            node.storage_pool_id = pool_id
            node.storage_pool_type = "local" if pool_id == f"local:{node.id}" else (
                (data.storage_pool_type or prof_in.get("storage_pool_type") or "shared").strip() or "shared"
            )
        elif not node.storage_pool_id:
            node.storage_pool_id = f"local:{node.id}"
            node.storage_pool_type = "local"
        mount_root = (data.mount_root or prof_in.get("mount_root") or "").strip()
        if mount_root:
            node.mount_root = mount_root
        if data.mount_healthy is not None:
            node.mount_healthy = bool(data.mount_healthy)
        elif "mount_healthy" in prof_in:
            node.mount_healthy = bool(prof_in["mount_healthy"])
        lan_zone = data.lan_zone if data.lan_zone is not None else prof_in.get("lan_zone")
        if lan_zone is not None:
            clean_zone = str(lan_zone).strip()
            node.lan_zone = clean_zone or None
        new_eps = (node.network_profile_json or {}).get("endpoints") if isinstance(node.network_profile_json, dict) else None
        return bool(new_eps and new_eps != prev_eps)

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

    def _try_lease_command(node_id: str) -> dict[str, Any] | None:
        with app.state.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            current_node = db.get(ExecutorNode, node_id)
            if not current_node or current_node.status == "revoked" or not current_node.secret_hash:
                db.commit()
                raise HTTPException(401, "执行节点凭据无效或已吊销")
            row = db.scalar(
                select(AgentCommand)
                .where(
                    AgentCommand.node_id == node_id,
                    AgentCommand.status == "queued",
                    AgentCommand.tool_name != "internal_probe_peers",
                )
                .order_by(AgentCommand.created_at.asc())
            )
            if not row:
                row = db.scalar(
                    select(AgentCommand)
                    .where(AgentCommand.node_id == node_id, AgentCommand.status == "queued")
                    .order_by(AgentCommand.created_at.asc())
                )
            if not row:
                db.commit()
                return None
            row.status = "leased"
            row.lease_until = (datetime.now(timezone.utc) + timedelta(minutes=3)).isoformat()
            row.updated_at = now()
            cmd_payload = {
                "action_id": row.action_id,
                "tool_name": row.tool_name,
                "arguments": row.arguments_json,
                "media_refs": row.media_refs_json,
            }
            db.commit()
            return cmd_payload

    @app.post("/internal/agents/register")
    def register_agent(data: AgentRegisterInput, request: Request):
        code_hash = hashlib.sha256(data.pair_code.strip().encode()).hexdigest()
        egress_ip = extract_client_ip(request)
        should_probe = False
        with app.state.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            pair = db.scalar(select(AgentPairCode).where(AgentPairCode.code_hash == code_hash))
            if not pair or pair.used_at is not None or pair.expires_at < now():
                raise HTTPException(401, "配对码无效、已使用或已过期")
            raw_secret = "vcat_node_" + secrets.token_urlsafe(32)
            node_id = uid()
            node = ExecutorNode(
                id=node_id,
                name=data.node_name or pair.label,
                node_scope=pair.node_scope,
                owner_user_id=pair.owner_user_id,
                transport_mode="agent_relay",
                secret_hash=hashlib.sha256(raw_secret.encode()).hexdigest(),
                status="online",
                vcat_version=data.vcat_version,
                last_heartbeat_at=now(),
                storage_pool_id=f"local:{node_id}",
                storage_pool_type="local",
            )
            upload_key = ensure_node_upload_key(app.state.secrets, node)
            should_probe = _apply_media_profile(node, data, egress_ip)
            pair.used_at = now()
            db.add(node)
            db.flush()
            promo_info = apply_promoter_identity_to_node(db, node, data.promoter_identity)
            db.commit()
            result = {
                "node_id": node.id,
                "node_name": node.name,
                "node_scope": node.node_scope,
                "owner_user_id": node.owner_user_id,
                "node_secret": raw_secret,
                "upload_key": upload_key,
                "storage_pool_id": node.storage_pool_id,
                **promo_info,
            }
        if should_probe:
            media_storage.trigger_peer_link_probes()
        return result

    @app.post("/internal/agents/heartbeat")
    def heartbeat(data: AgentHeartbeatInput, request: Request, node: ExecutorNode = Depends(agent_auth)):
        egress_ip = extract_client_ip(request)
        should_probe = False
        came_online = False
        with app.state.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            row = db.get(ExecutorNode, node.id)
            if not row or row.status == "revoked" or not row.secret_hash:
                db.commit()
                raise HTTPException(401, "执行节点凭据无效或已吊销")
            prev_status = row.status
            row.status = "online" if data.mcp_ready else "mcp_error"
            if prev_status != "online" and row.status == "online":
                came_online = True
            if data.node_name is not None:
                clean_name = data.node_name.strip()
                if clean_name:
                    row.name = clean_name
            row.vcat_version = data.vcat_version
            row.last_heartbeat_at = now()
            merged_caps = dict(row.capabilities_json or {})
            if data.capabilities:
                merged_caps.update(data.capabilities)
            merged_caps["mcp_ready"] = bool(data.mcp_ready)
            if data.mcp_ready:
                merged_caps["mcp_error"] = None
            row.capabilities_json = merged_caps
            upload_key = ensure_node_upload_key(app.state.secrets, row)
            should_probe = _apply_media_profile(row, data, egress_ip)
            if data.gc_deleted_replicas:
                media_storage.ack_gc_deleted(db, row, data.gc_deleted_replicas)
            gc_tasks = media_storage.collect_gc_tasks_for_node(db, row)
            promo_info = apply_promoter_identity_to_node(db, row, data.promoter_identity)
            row.updated_at = now()
            db.commit()
            result = {
                "ok": True,
                "node_id": row.id,
                "node_name": row.name,
                "status": row.status,
                "upload_key": upload_key,
                "storage_pool_id": row.storage_pool_id,
                "gc_tasks": gc_tasks,
                **promo_info,
            }
        if should_probe:
            media_storage.trigger_peer_link_probes()
        if came_online or should_probe:
            media_storage.auto_heal_under_replicated(limit=5)
        return result

    @app.post("/internal/agents/poll")
    def poll_command(wait: float = 0.0, node: ExecutorNode = Depends(agent_auth)):
        wait_sec = max(0.0, min(float(wait), 30.0))
        cmd_payload = _try_lease_command(node.id)
        if cmd_payload is not None or wait_sec <= 0.0:
            return {"command": cmd_payload}

        # Refresh heartbeat and mark long-poll capability while parking on event bus.
        with app.state.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            row = db.get(ExecutorNode, node.id)
            if not row or row.status == "revoked" or not row.secret_hash:
                db.commit()
                raise HTTPException(401, "执行节点凭据无效或已吊销")
            row.last_heartbeat_at = now()
            caps = dict(row.capabilities_json or {})
            if row.status == "offline" and caps.get("mcp_ready", True):
                row.status = "online"
            caps["channel"] = "long_poll"
            row.capabilities_json = caps
            row.updated_at = now()
            db.commit()

        deadline = time.monotonic() + wait_sec
        with relay_bus.track_poller(node.id):
            while True:
                ver = relay_bus.current_command_version(node.id)
                cmd_payload = _try_lease_command(node.id)
                if cmd_payload is not None:
                    return {"command": cmd_payload}
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return {"command": None}
                relay_bus.wait_for_command(node.id, ver, min(remaining, 15.0))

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

    @app.get("/internal/agents/assets/{asset_id}")
    def download_asset(asset_id: str, action_id: str, node: ExecutorNode = Depends(agent_auth)):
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
            allowed_ids = {m.get("asset_id") for m in (cmd.media_refs_json or []) if isinstance(m, dict)}
            if asset_id not in allowed_ids:
                raise HTTPException(403, "资产未在指令白名单内")
            asset = db.get(Record, asset_id)
            if not asset or asset.kind != "assets":
                raise HTTPException(404, "资产不存在")
            filename = asset.payload.get("filename") or f"{asset_id}.bin"
        path = app.state.data_dir / "assets" / asset_id
        if not path.is_file():
            raise HTTPException(404, "资产文件缺失")
        return FileResponse(path, filename=filename)

    @app.post("/internal/agents/commands/{action_id}/result")
    def submit_result(action_id: str, data: AgentResultInput, node: ExecutorNode = Depends(agent_auth)):
        with app.state.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            row = db.scalar(select(AgentCommand).where(AgentCommand.action_id == action_id, AgentCommand.node_id == node.id))
            if not row:
                raise HTTPException(404, "指令不存在")
            if row.status in ("succeeded", "failed", "unknown"):
                db.commit()
                relay_bus.notify_result(action_id)
                return {"ok": True, "idempotent": True, "status": row.status}
            normalized = "succeeded" if data.ok else ("unknown" if data.status == "UNKNOWN" else "failed")
            row.status = normalized
            row.result_json = {
                "ok": data.ok,
                "status": data.status,
                "payload": data.payload,
                "error_message": sanitize_summary(data.error_message) if data.error_message else None,
            }
            row.finished_at = now()
            row.updated_at = now()
            db.commit()
        relay_bus.notify_result(action_id)
        return {"ok": True, "status": normalized}

    @app.post("/internal/agents/replicas/report")
    def report_replica(data: AgentReplicaReportInput, node: ExecutorNode = Depends(agent_auth)):
        with app.state.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            row = db.get(ExecutorNode, node.id)
            if not row or row.status == "revoked":
                db.commit()
                raise HTTPException(401, "执行节点凭据无效或已吊销")
            res = media_storage.record_replica_report(
                db,
                reporting_node=row,
                asset_id=data.asset_id,
                storage_pool_id=data.storage_pool_id,
                target_node_id=data.target_node_id,
                relative_path=data.relative_path,
                sha256=data.sha256,
                file_bytes=data.bytes,
                status=data.status,
                job_id=data.job_id,
                transfer_mbps=data.transfer_mbps,
                error_message=data.error_message,
                commit_receipt=data.commit_receipt,
            )
            db.commit()
        return res

    @app.post("/internal/agents/link-metrics/report")
    def report_link_metrics(data: AgentLinkMetricsReportInput, node: ExecutorNode = Depends(agent_auth)):
        with app.state.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            row = db.get(ExecutorNode, node.id)
            if not row or row.status == "revoked":
                db.commit()
                raise HTTPException(401, "执行节点凭据无效或已吊销")
            updated = media_storage.record_link_metrics(db, src_node=row, results=data.results)
            db.commit()
        return {"ok": True, "updated": updated}
