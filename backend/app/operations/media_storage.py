"""Distributed Agent media upload, routing, HMAC ticket security, hot-standby replication & GC."""
from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import ipaddress
import json
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import secrets
from typing import Any, Literal
from urllib.parse import urlparse

from fastapi import HTTPException, Request
import httpx
from sqlalchemy import select

from ..db import (
    AgentCommand,
    AssetReplica,
    AssetReplicationJob,
    ExecutorNode,
    NetworkRouteCache,
    NodeLinkMetric,
    PlatformAccount,
    PromoterAccount,
    PublishAttempt,
    PublishTarget,
    Record,
    User,
    live_record,
    now,
    uid,
)
from ..pixel_media import require_manual_upload
from ..security import can_access_owner, can_record, require_record
from .transport import MediaRef, PeerMediaSource, RelayEventBus

VIDEO_EXTS = {".mp4", ".mov"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg"}
ALLOWED_MEDIA_EXTS = VIDEO_EXTS | IMAGE_EXTS
SERVER_MAX_FILE_BYTES = 100 * 1024 * 1024
_WINDOWS_PATH_RE = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\)")
_SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,180}$")

DEFAULT_MEDIA_STORAGE: dict[str, Any] = {
    "upload_mode": "server",  # server | agent
    "routing_policy": "by_type",  # by_type | by_size | type_and_size
    "image_storage_mode": "server",  # server | agent
    "video_storage_mode": "agent",  # agent | server
    "agent_size_threshold_mb": 10.0,
    "prefer_lan": True,
    "hot_standby_replicas": 2,
    "replication_mode": "async_primary_first",  # async_primary_first | sync_all
    "min_success_replicas": 1,
    "prefer_local_replica_executor": True,
    "account_affinity": True,
    "unreachable_upload_policy": "reject",  # reject | fallback_server_mode
    "route_cache_ttl_minutes": 60,
    "agent_max_file_mb": 500,
    "agent_asset_retention_days": 30,
    "lan_min_speed_mbps": 0.5,
}

MEDIA_STORAGE_FIELDS = set(DEFAULT_MEDIA_STORAGE.keys())


def normalize_media_storage_config(raw: dict[str, Any] | None) -> dict[str, Any]:
    cfg = dict(DEFAULT_MEDIA_STORAGE)
    if isinstance(raw, dict):
        for k in MEDIA_STORAGE_FIELDS:
            if k in raw and raw[k] is not None:
                cfg[k] = raw[k]
    cfg["hot_standby_replicas"] = max(1, min(10, int(cfg.get("hot_standby_replicas", 2))))
    cfg["min_success_replicas"] = max(1, min(cfg["hot_standby_replicas"], int(cfg.get("min_success_replicas", 1))))
    cfg["agent_size_threshold_mb"] = max(0.0, min(500.0, float(cfg.get("agent_size_threshold_mb", 10.0))))
    cfg["route_cache_ttl_minutes"] = max(5, min(1440, int(cfg.get("route_cache_ttl_minutes", 60))))
    cfg["agent_max_file_mb"] = max(50, min(2048, int(cfg.get("agent_max_file_mb", 500))))
    cfg["agent_asset_retention_days"] = max(7, min(365, int(cfg.get("agent_asset_retention_days", 30))))
    cfg["lan_min_speed_mbps"] = max(0.0, min(1000.0, float(cfg.get("lan_min_speed_mbps", 0.5))))
    return cfg


def validate_media_storage_patch(patch: dict[str, Any], current: dict[str, Any] | None = None) -> dict[str, Any]:
    if not isinstance(patch, dict):
        raise HTTPException(422, "媒体存储配置必须是对象")
    merged = normalize_media_storage_config(current)
    for key, val in patch.items():
        if key not in MEDIA_STORAGE_FIELDS:
            raise HTTPException(422, f"未知媒体存储设置字段: {key}")
        if key == "upload_mode":
            if val not in ("server", "agent"):
                raise HTTPException(422, "上传模式仅支持 server 或 agent")
            merged[key] = val
        elif key == "routing_policy":
            if val not in ("by_type", "by_size", "type_and_size"):
                raise HTTPException(422, "分流策略仅支持 by_type、by_size 或 type_and_size")
            merged[key] = val
        elif key in ("image_storage_mode", "video_storage_mode"):
            if val not in ("server", "agent"):
                raise HTTPException(422, f"{key} 仅支持 server 或 agent")
            merged[key] = val
        elif key == "replication_mode":
            if val not in ("async_primary_first", "sync_all"):
                raise HTTPException(422, "热备同步策略仅支持 async_primary_first 或 sync_all")
            merged[key] = val
        elif key == "unreachable_upload_policy":
            if val not in ("fallback_server_mode", "reject"):
                raise HTTPException(422, "不可直连兜底策略仅支持 fallback_server_mode 或 reject")
            merged[key] = val
        elif key in ("prefer_lan", "prefer_local_replica_executor", "account_affinity"):
            if not isinstance(val, bool):
                raise HTTPException(422, f"{key} 必须是布尔值")
            merged[key] = val
        elif key == "hot_standby_replicas":
            if isinstance(val, bool) or not isinstance(val, int) or not 1 <= val <= 10:
                raise HTTPException(422, "热备副本数须为 1 至 10 的整数")
            merged[key] = val
        elif key == "min_success_replicas":
            if isinstance(val, bool) or not isinstance(val, int) or not 1 <= val <= 10:
                raise HTTPException(422, "最小成功副本数须为 1 至 10 的整数")
            merged[key] = val
        elif key == "agent_size_threshold_mb":
            if isinstance(val, bool) or not isinstance(val, (int, float)) or not 0 <= float(val) <= 500:
                raise HTTPException(422, "大小分流阈值须为 0 至 500 MB")
            merged[key] = float(val)
        elif key == "route_cache_ttl_minutes":
            if isinstance(val, bool) or not isinstance(val, int) or not 5 <= val <= 1440:
                raise HTTPException(422, "路由缓存有效期须为 5 至 1440 分钟")
            merged[key] = val
        elif key == "agent_max_file_mb":
            if isinstance(val, bool) or not isinstance(val, int) or not 50 <= val <= 2048:
                raise HTTPException(422, "Agent 单文件上限须为 50 至 2048 MB")
            merged[key] = val
        elif key == "agent_asset_retention_days":
            if isinstance(val, bool) or not isinstance(val, int) or not 7 <= val <= 365:
                raise HTTPException(422, "资产保留天数须为 7 至 365 天")
            merged[key] = val
        elif key == "lan_min_speed_mbps":
            if isinstance(val, bool) or not isinstance(val, (int, float)) or not 0 <= float(val) <= 1000:
                raise HTTPException(422, "局域网最低速度阈值须为 0 至 1000 MB/s")
            merged[key] = float(val)
    if merged["min_success_replicas"] > merged["hot_standby_replicas"]:
        merged["min_success_replicas"] = merged["hot_standby_replicas"]
    return merged


def resolve_file_storage_mode(
    cfg: dict[str, Any],
    *,
    asset_type: Literal["video", "cover"],
    file_bytes: int,
) -> Literal["server", "agent"]:
    norm = normalize_media_storage_config(cfg)
    if norm["upload_mode"] != "agent":
        return "server"
    policy = norm["routing_policy"]
    threshold_bytes = int(float(norm["agent_size_threshold_mb"]) * 1024 * 1024)
    if policy == "by_type":
        return norm["video_storage_mode"] if asset_type == "video" else norm["image_storage_mode"]
    if policy == "by_size":
        return "agent" if file_bytes > threshold_bytes else "server"
    # type_and_size
    if asset_type == "cover":
        return norm["image_storage_mode"]
    if norm["video_storage_mode"] != "agent":
        return "server"
    return "agent" if file_bytes > threshold_bytes else "server"


def infer_asset_type(filename: str) -> tuple[Literal["video", "cover"], str]:
    ext = Path(filename or "").suffix.lower()
    if ext in VIDEO_EXTS:
        return "video", ext
    if ext in IMAGE_EXTS:
        return "cover", ext
    raise HTTPException(422, "请上传有效 MP4/MOV 视频或 PNG/JPEG 封面")


# ---------- Cryptographic HMAC Tickets & Receipts ----------


def _b64e(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64d(text: str) -> bytes:
    pad = "=" * ((4 - len(text) % 4) % 4)
    return base64.urlsafe_b64decode((text + pad).encode("ascii"))


def _canonical_json(obj: dict[str, Any]) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def sign_media_ticket(upload_key: str, payload: dict[str, Any]) -> str:
    raw = _canonical_json(payload)
    sig = hmac.new(upload_key.encode("utf-8"), raw, hashlib.sha256).digest()
    return f"{_b64e(raw)}.{_b64e(sig)}"


def verify_media_ticket(upload_key: str, token: str, *, expected_purpose: str | None = None, now_ts: float | None = None) -> dict[str, Any]:
    if not upload_key or not token or "." not in token:
        raise ValueError("无效的媒体访问票据")
    try:
        raw_part, sig_part = token.split(".", 1)
        raw = _b64d(raw_part)
        sig = _b64d(sig_part)
    except Exception as exc:
        raise ValueError("媒体访问票据格式损坏") from exc
    expected_sig = hmac.new(upload_key.encode("utf-8"), raw, hashlib.sha256).digest()
    if not hmac.compare_digest(sig, expected_sig):
        raise ValueError("媒体访问票据签名校验失败")
    payload = json.loads(raw.decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("媒体访问票据载荷无效")
    cur = datetime.now(timezone.utc).timestamp() if now_ts is None else now_ts
    exp = float(payload.get("exp") or 0)
    if exp <= cur:
        raise ValueError("媒体访问票据已过期")
    if expected_purpose and payload.get("purpose") != expected_purpose:
        raise ValueError("媒体访问票据用途不匹配")
    return payload


def sign_commit_receipt(upload_key: str, receipt_body: dict[str, Any]) -> dict[str, Any]:
    clean = {k: v for k, v in receipt_body.items() if k != "sig"}
    raw = _canonical_json(clean)
    sig = hmac.new(upload_key.encode("utf-8"), raw, hashlib.sha256).hexdigest()
    return {**clean, "sig": sig}


def verify_commit_receipt(upload_key: str, receipt: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(receipt, dict) or not upload_key:
        raise ValueError("上传回执无效")
    given_sig = str(receipt.get("sig") or "").strip()
    if not given_sig:
        raise ValueError("上传回执缺少节点签名")
    clean = {k: v for k, v in receipt.items() if k != "sig"}
    raw = _canonical_json(clean)
    expected_sig = hmac.new(upload_key.encode("utf-8"), raw, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(given_sig, expected_sig):
        raise ValueError("上传回执签名无效，拒绝伪造路径或哈希")
    return clean


def ensure_node_upload_key(secrets_store, node: ExecutorNode) -> str:
    if node.upload_key_encrypted:
        existing = secrets_store.decrypt(node.upload_key_encrypted)
        if existing:
            return existing
    raw_key = "vcat_upk_" + secrets.token_urlsafe(32)
    node.upload_key_encrypted = secrets_store.encrypt(raw_key)
    return raw_key


# ---------- Safe Cross-OS Path Helpers ----------


def is_safe_relative_path(relative_path: str) -> bool:
    if not relative_path or not isinstance(relative_path, str):
        return False
    if "/" in relative_path or "\\" in relative_path or ".." in relative_path:
        return False
    return bool(_SAFE_FILENAME_RE.fullmatch(relative_path))


def resolve_node_local_path(mount_root: str | None, relative_path: str) -> str:
    if not is_safe_relative_path(relative_path):
        raise ValueError(f"非法资产相对路径: {relative_path!r}")
    root = (mount_root or "").strip()
    if not root:
        raise ValueError("执行节点缺少受管资产根目录 (mount_root)")
    if _WINDOWS_PATH_RE.match(root) or ("\\" in root and not root.startswith("/")):
        return str(PureWindowsPath(root) / relative_path)
    return str(PurePosixPath(root) / relative_path)


# ---------- Network Fingerprinting & Tier Classification ----------


def extract_client_ip(request: Request | None) -> str:
    if request is None:
        return "127.0.0.1"
    xff = (request.headers.get("x-forwarded-for") or "").strip()
    if xff:
        first = xff.split(",")[0].strip()
        if first:
            return first
    xri = (request.headers.get("x-real-ip") or "").strip()
    if xri:
        return xri
    if request.client and request.client.host:
        return request.client.host
    return "127.0.0.1"


def _parse_ip(raw: str | None):
    if not raw:
        return None
    text = raw.strip().split("%")[0]
    if text.startswith("::ffff:"):
        text = text[7:]
    try:
        return ipaddress.ip_address(text)
    except ValueError:
        return None


def compute_client_network_key(client_ip: str) -> str:
    ip_obj = _parse_ip(client_ip)
    if ip_obj is None:
        return f"raw:{hashlib.sha256((client_ip or 'unknown').encode()).hexdigest()[:12]}"
    if ip_obj.is_loopback:
        return "loopback"
    if ip_obj.version == 4 and ip_obj.is_private:
        net = ipaddress.ip_network(f"{ip_obj}/24", strict=False)
        return f"subnet:{net}"
    return f"egress:{hashlib.sha256(str(ip_obj).encode()).hexdigest()[:16]}"


def compute_net_fingerprint(client_network_key: str, local_agent_node_id: str = "", browser_net_epoch: int | str = 0) -> str:
    raw = f"{client_network_key}|{(local_agent_node_id or '').strip()}|{browser_net_epoch}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _ip_in_cidr(ip_str: str | None, cidr_str: str | None) -> bool:
    ip_obj = _parse_ip(ip_str)
    if ip_obj is None or not cidr_str:
        return False
    try:
        net = ipaddress.ip_network(cidr_str.strip(), strict=False)
        return ip_obj in net
    except ValueError:
        return False


def _node_endpoints(node: ExecutorNode) -> list[dict[str, Any]]:
    prof = node.network_profile_json if isinstance(node.network_profile_json, dict) else {}
    eps = prof.get("endpoints")
    if not isinstance(eps, list):
        return []
    out: list[dict[str, Any]] = []
    for item in eps:
        if isinstance(item, dict) and item.get("url"):
            out.append(item)
    return out


def classify_node_lan_tier(
    client_ip: str,
    node: ExecutorNode,
    *,
    local_agent_node_id: str = "",
) -> tuple[int, str]:
    """Return (tier, lan_hint): 0=same_host, 1=same_subnet|same_nat, 2=wan, 3=unreachable."""
    if local_agent_node_id and local_agent_node_id == node.id:
        return 0, "same_host"
    endpoints = _node_endpoints(node)
    has_lan = any(str(e.get("kind") or "").startswith("lan") for e in endpoints)
    has_wan = any(str(e.get("kind") or "") in ("wan", "overlay") for e in endpoints)
    for ep in endpoints:
        if str(ep.get("kind") or "").startswith("lan") and _ip_in_cidr(client_ip, ep.get("cidr")):
            return 1, "same_subnet"
    client_ip_obj = _parse_ip(client_ip)
    egress_obj = _parse_ip(node.egress_ip)
    if client_ip_obj is not None and egress_obj is not None and str(client_ip_obj) == str(egress_obj):
        if client_ip_obj.is_loopback:
            return 0, "same_host"
        if has_lan:
            return 1, "same_nat"
    if has_wan:
        return 2, "wan"
    if has_lan:
        return 1, "lan_candidate"
    return 3, "unreachable"


def _effective_pool_id(node: ExecutorNode) -> str:
    val = (node.storage_pool_id or "").strip()
    return val if val else f"local:{node.id}"


def _is_node_agent_online(node: ExecutorNode | None, relay_bus: RelayEventBus | None = None) -> bool:
    if not node or node.status == "revoked":
        return False
    if node.transport_mode == "direct_http":
        return bool(node.token_encrypted) and node.status == "online"
    if relay_bus and relay_bus.is_long_polling(node.id):
        return True
    if node.status == "offline" or not node.last_heartbeat_at:
        return False
    cutoff = (datetime.now(timezone.utc) - timedelta(seconds=90)).isoformat()
    return node.last_heartbeat_at >= cutoff


def _is_node_mcp_online(node: ExecutorNode | None, relay_bus: RelayEventBus | None = None) -> bool:
    if not _is_node_agent_online(node, relay_bus=relay_bus):
        return False
    assert node is not None
    if node.transport_mode == "direct_http":
        return node.status == "online"
    if node.status != "online":
        return False
    caps = node.capabilities_json if isinstance(node.capabilities_json, dict) else {}
    if "mcp_ready" in caps:
        return bool(caps.get("mcp_ready"))
    return True


def _is_node_upload_online(node: ExecutorNode | None, relay_bus: RelayEventBus | None = None) -> bool:
    if not node or node.transport_mode == "direct_http":
        return False
    if not bool(getattr(node, "is_activated", False)):
        return False
    return _is_node_agent_online(node, relay_bus=relay_bus)


def _node_upload_ready(node: ExecutorNode, *, required_bytes: int = 0, relay_bus: RelayEventBus | None = None) -> tuple[bool, str]:
    if node.status == "revoked" or node.transport_mode == "direct_http":
        return False, "not_agent"
    if not _is_node_agent_online(node, relay_bus=relay_bus):
        return False, "node_offline"
    if not bool(getattr(node, "is_activated", False)):
        return False, "node_not_activated"
    prof = node.network_profile_json if isinstance(node.network_profile_json, dict) else {}
    if not prof.get("upload_enabled"):
        return False, "upload_disabled"
    if node.mount_healthy is False:
        return False, "mount_unhealthy"
    endpoints = _node_endpoints(node)
    if not endpoints:
        return False, "no_endpoints"
    disk_free = prof.get("disk_free_bytes")
    if disk_free is not None and required_bytes > 0:
        min_free = max(required_bytes * 2 + 50 * 1024 * 1024, int(prof.get("min_free_bytes_floor") or 128 * 1024 * 1024))
        if int(disk_free) < min_free:
            return False, "disk_full"
    return True, "ok"


def _format_upload_block_reason(skipped_reasons: list[str]) -> str:
    not_activated = sum(1 for r in skipped_reasons if r.endswith(":node_not_activated"))
    upload_disabled = sum(1 for r in skipped_reasons if r.endswith(":upload_disabled") or r.endswith(":no_endpoints"))
    offline = sum(1 for r in skipped_reasons if r.endswith(":node_offline"))
    disk_full = sum(1 for r in skipped_reasons if r.endswith(":disk_full"))
    parts: list[str] = []
    if not_activated:
        parts.append(f"{not_activated} 台在线节点尚未激活（请前往「账号与授权」点击「激活」）")
    if upload_disabled:
        parts.append(f"{upload_disabled} 台节点未开启媒体直传或为旧版 Agent（请升级 Agent）")
    if disk_full:
        parts.append(f"{disk_full} 台节点磁盘剩余空间不足")
    if offline and not parts:
        parts.append(f"{offline} 台节点当前离线")
    if not parts:
        return "当前没有可用的已激活在线 Agent 节点，已阻断上传；请先部署并激活 Agent"
    return f"当前没有可用的在线 Agent 节点，已阻断上传：{'；'.join(parts)}"


def _select_peer_transfer_endpoint(
    db,
    *,
    src_node: ExecutorNode,
    dst_node: ExecutorNode,
) -> tuple[Literal["push", "pull"] | None, str, str]:
    """Choose best direct Agent<->Agent direction ('push' or 'pull'), link_type, and target URL.

    Returns (direction, link_type, best_url). If unreachable, direction is None.
    """
    link_s2d = db.scalar(
        select(NodeLinkMetric).where(
            NodeLinkMetric.src_node_id == src_node.id,
            NodeLinkMetric.dst_node_id == dst_node.id,
        )
    )
    link_d2s = db.scalar(
        select(NodeLinkMetric).where(
            NodeLinkMetric.src_node_id == dst_node.id,
            NodeLinkMetric.dst_node_id == src_node.id,
        )
    )

    candidates: list[tuple[int, float, Literal["push", "pull"], str, str]] = []
    if link_s2d and link_s2d.reachable and link_s2d.best_url:
        rank = 0 if link_s2d.link_type == "lan" else (1 if link_s2d.link_type == "wan" else 2)
        score = float(link_s2d.est_mbps or 50.0) - float(link_s2d.rtt_ms or 0.0) * 0.01
        candidates.append((rank, -score, "push", link_s2d.link_type or "lan", link_s2d.best_url))
    if link_d2s and link_d2s.reachable and link_d2s.best_url:
        rank = 0 if link_d2s.link_type == "lan" else (1 if link_d2s.link_type == "wan" else 2)
        score = float(link_d2s.est_mbps or 50.0) - float(link_d2s.rtt_ms or 0.0) * 0.01
        candidates.append((rank, -score, "pull", link_d2s.link_type or "lan", link_d2s.best_url))

    if candidates:
        candidates.sort(key=lambda item: (item[0], item[1]))
        _, _, direction, link_type, url = candidates[0]
        return direction, link_type, url

    # If both directions were explicitly probed and both unreachable, respect probed reality!
    if link_s2d is not None and link_d2s is not None and (not link_s2d.reachable) and (not link_d2s.reachable):
        return None, "none", ""

    # Fallback bootstrap heuristic before first link probe completes
    src_eps = _node_endpoints(src_node)
    dst_eps = _node_endpoints(dst_node)
    same_zone = bool(src_node.lan_zone and dst_node.lan_zone and src_node.lan_zone == dst_node.lan_zone)
    same_egress = bool(src_node.egress_ip and dst_node.egress_ip and src_node.egress_ip == dst_node.egress_ip)
    src_cidrs = {e.get("cidr") for e in src_eps if e.get("cidr")}
    dst_cidrs = {e.get("cidr") for e in dst_eps if e.get("cidr")}
    same_subnet = bool(src_cidrs and dst_cidrs and src_cidrs.intersection(dst_cidrs))

    if same_zone or same_subnet or same_egress:
        dst_lan = next((e["url"] for e in dst_eps if str(e.get("kind") or "").startswith("lan")), None)
        if dst_lan:
            return "push", "lan", dst_lan
        src_lan = next((e["url"] for e in src_eps if str(e.get("kind") or "").startswith("lan")), None)
        if src_lan:
            return "pull", "lan", src_lan

    dst_wan = next((e["url"] for e in dst_eps if e.get("kind") == "wan"), None)
    if dst_wan:
        return "push", "wan", dst_wan
    src_wan = next((e["url"] for e in src_eps if e.get("kind") == "wan"), None)
    if src_wan:
        return "pull", "wan", src_wan

    return None, "none", ""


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


@dataclass(frozen=True)
class ResolvedExecutionChoice:
    node: ExecutorNode
    account: PlatformAccount
    local_hit: bool
    reason: str


class MediaStorageService:
    """Control-plane coordinator for Agent direct upload, routing cache, replication & GC."""

    def __init__(self, app) -> None:
        self.app = app

    @property
    def Session(self):
        return self.app.state.Session

    @property
    def secrets(self):
        return self.app.state.secrets

    @property
    def data_dir(self) -> Path:
        return self.app.state.data_dir

    @property
    def relay_bus(self) -> RelayEventBus | None:
        return getattr(self.app.state, "relay_bus", None)

    def get_config(self, db) -> dict[str, Any]:
        row = db.get(Record, "system-settings")
        raw = (row.payload or {}).get("media_storage") if row else None
        return normalize_media_storage_config(raw)

    def summarize_upload_availability(self, db, actor: User | None = None) -> dict[str, Any]:
        all_nodes = list(db.scalars(select(ExecutorNode).order_by(ExecutorNode.created_at.desc())))
        ready_count = 0
        skipped: list[str] = []
        for n in all_nodes:
            if n.transport_mode == "direct_http" or n.status == "revoked":
                continue
            if actor is not None and not self._can_use_node_for_upload(db, actor, n):
                continue
            ok, reason = _node_upload_ready(n, required_bytes=0, relay_bus=self.relay_bus)
            if ok:
                ready_count += 1
            else:
                skipped.append(f"{n.name}:{reason}")
        return {
            "active_upload_agent_count": ready_count,
            "unactivated_online_count": sum(1 for r in skipped if r.endswith(":node_not_activated")),
            "upload_disabled_online_count": sum(1 for r in skipped if r.endswith(":upload_disabled") or r.endswith(":no_endpoints")),
            "offline_agent_count": sum(1 for r in skipped if r.endswith(":node_offline")),
            "upload_blocked_reason": None if ready_count > 0 else _format_upload_block_reason(skipped),
        }

    def get_storage_policy_with_runtime(self, db, actor: User | None = None) -> dict[str, Any]:
        cfg = self.get_config(db)
        avail = self.summarize_upload_availability(db, actor=actor)
        return {
            **cfg,
            **avail,
        }

    def _can_use_node_for_upload(self, db, actor: User, node: ExecutorNode) -> bool:
        if node.node_scope == "server_relay":
            return True
        if node.node_scope == "client_local":
            if actor.role == "admin":
                return True
            return node.owner_user_id == actor.id
        return False

    def _ip_affinity_nodes(self, db, ip_id: str | None) -> set[str]:
        if not ip_id:
            return set()
        rows = db.scalars(
            select(PlatformAccount.node_id).where(
                PlatformAccount.ip_id == ip_id,
                PlatformAccount.active.is_(True),
                PlatformAccount.account_status == "active",
            )
        )
        return {nid for nid in rows if nid}

    def _issue_probe_ticket(self, node: ExecutorNode, *, ttl_sec: int = 120) -> str:
        key = ensure_node_upload_key(self.secrets, node)
        exp = int((datetime.now(timezone.utc) + timedelta(seconds=ttl_sec)).timestamp())
        return sign_media_ticket(
            key,
            {
                "purpose": "probe",
                "node_id": node.id,
                "exp": exp,
                "nonce": secrets.token_hex(6),
            },
        )

    def _issue_upload_ticket(
        self,
        node: ExecutorNode,
        *,
        asset_id: str,
        max_bytes: int,
        allowed_exts: list[str],
        ttl_sec: int = 900,
        purpose: str = "upload",
    ) -> str:
        key = ensure_node_upload_key(self.secrets, node)
        exp = int((datetime.now(timezone.utc) + timedelta(seconds=ttl_sec)).timestamp())
        return sign_media_ticket(
            key,
            {
                "purpose": purpose,
                "asset_id": asset_id,
                "node_id": node.id,
                "max_bytes": max_bytes,
                "allowed_exts": allowed_exts,
                "exp": exp,
                "nonce": secrets.token_hex(8),
            },
        )

    def _issue_read_ticket(
        self,
        node: ExecutorNode,
        *,
        asset_id: str,
        relative_path: str,
        sha256: str,
        ttl_sec: int = 300,
    ) -> str:
        key = ensure_node_upload_key(self.secrets, node)
        exp = int((datetime.now(timezone.utc) + timedelta(seconds=ttl_sec)).timestamp())
        return sign_media_ticket(
            key,
            {
                "purpose": "read",
                "asset_id": asset_id,
                "node_id": node.id,
                "relative_path": relative_path,
                "sha256": sha256,
                "exp": exp,
                "nonce": secrets.token_hex(8),
            },
        )

    def create_upload_plan(
        self,
        db,
        actor: User,
        *,
        draft_id: str,
        filename: str,
        file_bytes: int,
        client_ip: str,
        local_agent_node_id: str = "",
        browser_net_epoch: int | str = 0,
        page_scheme: str = "http",
    ) -> dict[str, Any]:
        draft = db.get(Record, draft_id)
        if not live_record(draft, "drafts"):
            raise HTTPException(404, "稿件不存在")
        require_record(db, actor, draft, write=True)
        if draft.payload.get("approved_version") != draft.payload["version"]:
            raise HTTPException(409, "请先批准当前稿件版本")
        require_manual_upload(db, draft)
        if file_bytes <= 0:
            raise HTTPException(422, "文件大小必须大于 0")

        asset_type, ext = infer_asset_type(filename)
        cfg = self.get_config(db)
        resolved_mode = resolve_file_storage_mode(cfg, asset_type=asset_type, file_bytes=file_bytes)
        client_network_key = compute_client_network_key(client_ip)
        net_fingerprint = compute_net_fingerprint(client_network_key, local_agent_node_id, browser_net_epoch)

        if resolved_mode == "server":
            if file_bytes > SERVER_MAX_FILE_BYTES:
                raise HTTPException(422, "媒体文件上限100MB")
            return {
                "upload_mode_config": cfg["upload_mode"],
                "routing_policy": cfg["routing_policy"],
                "resolved_mode": "server",
                "asset_type": asset_type,
                "fallback_applied": False,
                "fallback_reason": None,
                "net_fingerprint": net_fingerprint,
                "client_network_key": client_network_key,
                "candidates": [],
                "config_summary": {
                    "hot_standby_replicas": cfg["hot_standby_replicas"],
                    "replication_mode": cfg["replication_mode"],
                    "prefer_lan": cfg["prefer_lan"],
                    "route_cache_ttl_minutes": cfg["route_cache_ttl_minutes"],
                },
            }

        max_agent_bytes = int(cfg["agent_max_file_mb"]) * 1024 * 1024
        if file_bytes > max_agent_bytes:
            raise HTTPException(422, f"Agent 直传单文件上限 {cfg['agent_max_file_mb']} MB")

        affinity_nodes = self._ip_affinity_nodes(db, draft.ip_id) if cfg["account_affinity"] else set()
        route_rows = {
            r.node_id: r
            for r in db.scalars(select(NetworkRouteCache).where(NetworkRouteCache.client_network_key == client_network_key))
        }
        all_nodes = list(db.scalars(select(ExecutorNode).order_by(ExecutorNode.created_at.desc())))

        asset_id = uid()
        candidates: list[dict[str, Any]] = []
        skipped_reasons: list[str] = []
        ttl_cutoff = datetime.now(timezone.utc) - timedelta(minutes=int(cfg["route_cache_ttl_minutes"]))

        for node in all_nodes:
            if not self._can_use_node_for_upload(db, actor, node):
                continue
            ok, reason = _node_upload_ready(node, required_bytes=file_bytes, relay_bus=self.relay_bus)
            if not ok:
                skipped_reasons.append(f"{node.name}:{reason}")
                continue
            tier, lan_hint = classify_node_lan_tier(client_ip, node, local_agent_node_id=local_agent_node_id)
            prof = node.network_profile_json if isinstance(node.network_profile_json, dict) else {}
            active_uploads = int(prof.get("active_uploads") or 0)
            route_entry = route_rows.get(node.id)
            route_fresh = False
            cached_mbps: float | None = None
            cached_endpoint_url: str | None = None
            cached_endpoint_kind: str | None = None
            if route_entry and route_entry.success_count > 0:
                last_dt = _parse_iso(route_entry.last_success_at)
                route_fresh = bool(last_dt and last_dt >= ttl_cutoff)
                cached_mbps = float(route_entry.ema_mbps or 0.0)
                cached_endpoint_url = route_entry.endpoint_url or None
                cached_endpoint_kind = route_entry.endpoint_kind or None

            base_speed = cached_mbps if cached_mbps and cached_mbps > 0 else float(prof.get("default_speed_mbps") or (80.0 if tier <= 1 else 15.0))
            effective_score = base_speed / (1.0 + 0.35 * active_uploads)
            has_affinity = node.id in affinity_nodes

            endpoints = list(_node_endpoints(node))
            # Sort endpoints according to page_scheme (https prefers lan_https/wan/loopback; http prefers loopback/lan_http/lan_https/wan)
            def _ep_sort_key(ep: dict[str, Any]) -> int:
                kind = str(ep.get("kind") or "")
                url = str(ep.get("url") or "")
                if kind == "loopback":
                    return 0 if tier == 0 else 50
                if page_scheme == "https":
                    if kind == "lan_https" or (kind.startswith("lan") and url.startswith("https://")):
                        return 1
                    if kind == "wan" and url.startswith("https://"):
                        return 2
                    if kind.startswith("lan"):
                        return 3  # Usable via 127.0.0.1 lan-forwarder
                    return 4
                if kind == "lan_http" or kind == "lan":
                    return 1
                if kind == "lan_https":
                    return 2
                if kind == "wan":
                    return 3
                return 4

            endpoints.sort(key=_ep_sort_key)
            candidates.append(
                {
                    "node_id": node.id,
                    "node_name": node.name,
                    "node_scope": node.node_scope,
                    "storage_pool_id": _effective_pool_id(node),
                    "tier": tier,
                    "lan_hint": lan_hint,
                    "lan_zone": node.lan_zone,
                    "supports_tls": bool(prof.get("supports_tls")),
                    "disk_free_bytes": prof.get("disk_free_bytes"),
                    "active_uploads": active_uploads,
                    "max_concurrent_uploads": int(prof.get("max_concurrent_uploads") or 4),
                    "account_affinity": has_affinity,
                    "effective_score": round(effective_score, 3),
                    "cached_mbps": round(cached_mbps, 2) if cached_mbps else None,
                    "cached_endpoint_url": cached_endpoint_url,
                    "cached_endpoint_kind": cached_endpoint_kind,
                    "fast_path_eligible": bool(route_fresh and cached_endpoint_url),
                    "endpoints": endpoints,
                    "probe_ticket": self._issue_probe_ticket(node),
                    "upload_ticket": self._issue_upload_ticket(
                        node,
                        asset_id=asset_id,
                        max_bytes=max_agent_bytes,
                        allowed_exts=[ext],
                    ),
                }
            )

        if not candidates:
            if cfg["unreachable_upload_policy"] == "fallback_server_mode":
                if file_bytes > SERVER_MAX_FILE_BYTES:
                    raise HTTPException(422, "当前无可用在线 Agent，且文件超过服务器模式 100 MB 上限")
                return {
                    "upload_mode_config": cfg["upload_mode"],
                    "routing_policy": cfg["routing_policy"],
                    "resolved_mode": "server",
                    "asset_type": asset_type,
                    "fallback_applied": True,
                    "fallback_reason": "当前无在线且空间充足的 Agent 媒体节点，已自动降级为服务器存储模式",
                    "skipped_nodes": skipped_reasons,
                    "net_fingerprint": net_fingerprint,
                    "client_network_key": client_network_key,
                    "candidates": [],
                    "config_summary": {
                        "hot_standby_replicas": cfg["hot_standby_replicas"],
                        "replication_mode": cfg["replication_mode"],
                        "prefer_lan": cfg["prefer_lan"],
                        "route_cache_ttl_minutes": cfg["route_cache_ttl_minutes"],
                    },
                }
            raise HTTPException(409, _format_upload_block_reason(skipped_reasons))

        # Sort candidates: prefer LAN tier first (when prefer_lan=True), then effective_score desc, then account_affinity
        def _cand_key(c: dict[str, Any]) -> tuple:
            tier_rank = c["tier"] if cfg["prefer_lan"] else (0 if c["tier"] <= 2 else 3)
            # Apply slight affinity boost (15% equivalence band)
            adj_score = c["effective_score"] * (1.15 if c["account_affinity"] else 1.0)
            return (tier_rank, -adj_score, -int(c["account_affinity"]), c["active_uploads"])

        candidates.sort(key=_cand_key)

        # Also surface local forwarder info if browser has a local agent on 127.0.0.1
        local_forwarder = None
        if local_agent_node_id:
            loc_cand = next((c for c in candidates if c["node_id"] == local_agent_node_id), None)
            if loc_cand:
                lp = next((e["url"] for e in loc_cand["endpoints"] if e.get("kind") == "loopback"), None)
                if lp:
                    local_forwarder = {
                        "node_id": loc_cand["node_id"],
                        "url": lp,
                        "forward_ticket": loc_cand["probe_ticket"],
                    }

        has_public_https_candidate = any(
            any(
                str(ep.get("kind") or "") == "wan" and str(ep.get("url") or "").startswith("https://")
                for ep in c["endpoints"]
            )
            for c in candidates
        )
        cross_network_hint: str | None = None
        if page_scheme == "https" and not has_public_https_candidate:
            cross_network_hint = (
                "当前在线节点均未配置公网 HTTPS 穿透地址；若从异地或公网浏览器上传，请前往「账号与授权」点击对应节点的「公网地址」配置国内内网穿透 HTTPS 地址（如 cpolar / 花生壳 / SakuraFrp）"
            )

        return {
            "upload_mode_config": cfg["upload_mode"],
            "routing_policy": cfg["routing_policy"],
            "resolved_mode": "agent",
            "asset_id": asset_id,
            "asset_type": asset_type,
            "fallback_applied": False,
            "fallback_reason": None,
            "net_fingerprint": net_fingerprint,
            "client_network_key": client_network_key,
            "fast_path_node_id": candidates[0]["node_id"] if candidates[0]["fast_path_eligible"] else None,
            "local_forwarder": local_forwarder,
            "has_public_https_candidate": has_public_https_candidate,
            "cross_network_hint": cross_network_hint,
            "candidates": candidates,
            "config_summary": {
                "hot_standby_replicas": cfg["hot_standby_replicas"],
                "replication_mode": cfg["replication_mode"],
                "min_success_replicas": cfg["min_success_replicas"],
                "prefer_lan": cfg["prefer_lan"],
                "lan_min_speed_mbps": cfg["lan_min_speed_mbps"],
                "unreachable_upload_policy": cfg["unreachable_upload_policy"],
                "route_cache_ttl_minutes": cfg["route_cache_ttl_minutes"],
            },
        }

    def commit_agent_upload(
        self,
        db,
        actor: User,
        *,
        asset_id: str,
        draft_id: str,
        receipts: list[dict[str, Any]],
        observed_mbps: float | None = None,
        endpoint_kind: str = "",
        endpoint_url: str = "",
        client_network_key: str = "",
    ) -> Record:
        draft = db.get(Record, draft_id)
        if not live_record(draft, "drafts"):
            raise HTTPException(404, "稿件不存在")
        require_record(db, actor, draft, write=True)
        if draft.payload.get("approved_version") != draft.payload["version"]:
            raise HTTPException(409, "请先批准当前稿件版本")
        if not receipts:
            raise HTTPException(422, "至少需要提供一份有效 Agent 上传回执")

        cfg = self.get_config(db)
        verified_items: list[tuple[ExecutorNode, dict[str, Any]]] = []
        canonical_sha = ""
        canonical_bytes = 0
        canonical_filename = ""
        canonical_type: Literal["video", "cover"] = "video"

        for rec in receipts:
            node_id = str(rec.get("node_id") or "").strip()
            node = db.get(ExecutorNode, node_id) if node_id else None
            if not node or not self._can_use_node_for_upload(db, actor, node):
                raise HTTPException(403, f"无权使用或未知的执行节点回执: {node_id}")
            if not bool(getattr(node, "is_activated", False)):
                raise HTTPException(409, f"执行节点「{node.name}」尚未激活，拒绝提交媒体资产")
            if not node.upload_key_encrypted:
                raise HTTPException(403, "节点尚未签发上传密钥，无法验签回执")
            upload_key = self.secrets.decrypt(node.upload_key_encrypted)
            try:
                clean = verify_commit_receipt(upload_key, rec)
            except ValueError as exc:
                raise HTTPException(403, str(exc)) from None
            if str(clean.get("asset_id") or "") != asset_id:
                raise HTTPException(422, "上传回执 asset_id 与上传计划不一致")
            if str(clean.get("node_id") or "") != node.id:
                raise HTTPException(422, "上传回执 node_id 与签名节点不一致")
            rel_path = str(clean.get("relative_path") or "").strip()
            if not is_safe_relative_path(rel_path):
                raise HTTPException(422, "上传回执包含非法相对路径")
            sha_val = str(clean.get("sha256") or "").strip().lower()
            if len(sha_val) != 64:
                raise HTTPException(422, "上传回执 SHA-256 格式无效")
            size_val = int(clean.get("bytes") or 0)
            if size_val <= 0:
                raise HTTPException(422, "上传回执文件大小无效")
            fname = Path(str(clean.get("filename") or rel_path)).name
            atype, _ = infer_asset_type(fname)
            if not canonical_sha:
                canonical_sha = sha_val
                canonical_bytes = size_val
                canonical_filename = fname
                canonical_type = atype
            elif sha_val != canonical_sha or size_val != canonical_bytes:
                raise HTTPException(422, "多份上传回执的哈希或字节数不一致")
            verified_items.append((node, clean))

        primary_node, primary_clean = verified_items[0]
        primary_pool_id = _effective_pool_id(primary_node)
        desired_replicas = int(cfg["hot_standby_replicas"])
        timestamp = now()

        # Idempotent check if already committed
        existing_row = db.get(Record, asset_id)
        if existing_row and live_record(existing_row, "assets"):
            return existing_row
        require_manual_upload(db, draft)

        # Record replicas per storage_pool_id
        seen_pools: set[str] = set()
        for idx, (node, clean) in enumerate(verified_items):
            pool_id = _effective_pool_id(node)
            if pool_id in seen_pools:
                continue
            seen_pools.add(pool_id)
            if clean.get("mount_root"):
                node.mount_root = str(clean["mount_root"])
            replica = db.scalar(
                select(AssetReplica).where(
                    AssetReplica.asset_id == asset_id,
                    AssetReplica.storage_pool_id == pool_id,
                )
            )
            if not replica:
                replica = AssetReplica(
                    id=uid(),
                    asset_id=asset_id,
                    storage_pool_id=pool_id,
                    writer_node_id=node.id,
                    role="primary" if idx == 0 else "standby",
                    relative_path=str(clean["relative_path"]),
                    sha256=canonical_sha,
                    bytes=canonical_bytes,
                    status="ready",
                    verified_at=timestamp,
                )
                db.add(replica)
            else:
                replica.writer_node_id = node.id
                replica.relative_path = str(clean["relative_path"])
                replica.sha256 = canonical_sha
                replica.bytes = canonical_bytes
                replica.status = "ready"
                replica.verified_at = timestamp
                replica.last_error = None
                replica.updated_at = timestamp

        ready_count = len(seen_pools)
        # Update network route cache + node baseline EMA speed
        if observed_mbps and observed_mbps > 0:
            prof = dict(primary_node.network_profile_json or {})
            prev_speed = float(prof.get("default_speed_mbps") or observed_mbps)
            prof["default_speed_mbps"] = round(prev_speed * 0.7 + float(observed_mbps) * 0.3, 2)
            primary_node.network_profile_json = prof
            if client_network_key:
                rc = db.scalar(
                    select(NetworkRouteCache).where(
                        NetworkRouteCache.client_network_key == client_network_key,
                        NetworkRouteCache.node_id == primary_node.id,
                    )
                )
                if not rc:
                    rc = NetworkRouteCache(
                        id=uid(),
                        client_network_key=client_network_key,
                        node_id=primary_node.id,
                        endpoint_kind=endpoint_kind or "lan_http",
                        endpoint_url=endpoint_url or "",
                        ema_mbps=round(float(observed_mbps), 2),
                        success_count=1,
                        last_success_at=timestamp,
                    )
                    db.add(rc)
                else:
                    rc.endpoint_kind = endpoint_kind or rc.endpoint_kind
                    if endpoint_url:
                        rc.endpoint_url = endpoint_url
                    rc.ema_mbps = round(float(rc.ema_mbps or observed_mbps) * 0.65 + float(observed_mbps) * 0.35, 2)
                    rc.success_count = int(rc.success_count or 0) + 1
                    rc.last_success_at = timestamp

        # Schedule hot-standby replication jobs for remaining independent storage pools
        jobs_created, unreachable_count = self._plan_standby_jobs(
            db,
            asset_id=asset_id,
            file_bytes=canonical_bytes,
            ip_id=draft.ip_id,
            actor=actor,
            desired_replicas=desired_replicas,
            existing_pools=seen_pools,
            primary_node=primary_node,
            primary_pool_id=primary_pool_id,
            account_affinity=bool(cfg["account_affinity"]),
        )
        if ready_count >= desired_replicas:
            rep_status = "ready"
        elif jobs_created > 0:
            rep_status = "syncing"
        elif unreachable_count > 0:
            rep_status = "unreachable_peer"
        else:
            rep_status = "under_replicated"

        row = Record(
            id=asset_id,
            kind="assets",
            ip_id=draft.ip_id,
            owner_id=actor.id,
            payload={
                "draft_id": draft_id,
                "draft_version": draft.payload["version"],
                "filename": canonical_filename,
                "type": canonical_type,
                "hash": canonical_sha,
                "bytes": canonical_bytes,
                "storage_mode": "agent",
                "primary_pool_id": primary_pool_id,
                "primary_node_id": primary_node.id,
                "desired_replicas": desired_replicas,
                "ready_replicas": ready_count,
                "replication_status": rep_status,
            },
        )
        db.add(row)
        db.flush()
        return row

    def _plan_standby_jobs(
        self,
        db,
        *,
        asset_id: str,
        file_bytes: int,
        ip_id: str | None,
        actor: User | None,
        desired_replicas: int,
        existing_pools: set[str],
        primary_node: ExecutorNode,
        primary_pool_id: str,
        account_affinity: bool = True,
    ) -> tuple[int, int]:
        needed = max(0, desired_replicas - len(existing_pools))
        if needed <= 0:
            return 0, 0
        # Exclude pools already queued/running
        active_jobs = list(
            db.scalars(
                select(AssetReplicationJob).where(
                    AssetReplicationJob.asset_id == asset_id,
                    AssetReplicationJob.status.in_(("queued", "running")),
                )
            )
        )
        inflight_pools = {j.target_pool_id for j in active_jobs}
        skip_pools = set(existing_pools) | inflight_pools
        needed = max(0, desired_replicas - len(skip_pools))
        if needed <= 0:
            return len(active_jobs), 0

        affinity_nodes = self._ip_affinity_nodes(db, ip_id) if account_affinity else set()
        all_nodes = list(db.scalars(select(ExecutorNode).order_by(ExecutorNode.last_heartbeat_at.desc())))

        # Group candidate healthy nodes by independent storage_pool_id
        pool_candidates: dict[str, tuple[int, int, float, ExecutorNode, Literal["push", "pull"], str]] = {}
        unreachable_pools: set[str] = set()
        for cand in all_nodes:
            if cand.id == primary_node.id:
                continue
            if actor is not None and not self._can_use_node_for_upload(db, actor, cand):
                continue
            ok, _ = _node_upload_ready(cand, required_bytes=file_bytes, relay_bus=self.relay_bus)
            if not ok:
                continue
            pool_id = _effective_pool_id(cand)
            if pool_id in skip_pools:
                continue
            direction, link_type, _url = _select_peer_transfer_endpoint(db, src_node=primary_node, dst_node=cand)
            if direction is None:
                unreachable_pools.add(pool_id)
                continue
            aff_rank = 0 if cand.id in affinity_nodes else 1
            link_rank = 0 if link_type == "lan" else 1
            prof = cand.network_profile_json if isinstance(cand.network_profile_json, dict) else {}
            speed = float(prof.get("default_speed_mbps") or 20.0)
            entry = (aff_rank, link_rank, -speed, cand, direction, link_type)
            prev = pool_candidates.get(pool_id)
            if prev is None or entry[:3] < prev[:3]:
                pool_candidates[pool_id] = entry

        chosen = sorted(pool_candidates.items(), key=lambda kv: kv[1][:3])[:needed]
        created = 0
        for pool_id, (_, _, _, target_node, direction, link_type) in chosen:
            job = AssetReplicationJob(
                id=uid(),
                asset_id=asset_id,
                source_pool_id=primary_pool_id,
                target_pool_id=pool_id,
                source_node_id=primary_node.id,
                target_node_id=target_node.id,
                direction=direction,
                link_type=link_type,
                status="queued",
            )
            db.add(job)
            created += 1

        # Record unreachable_peer diagnostics when no reachable standby exists for remaining slots
        still_missing = needed - created
        recorded_unreachable = 0
        if still_missing > 0 and unreachable_pools:
            for pool_id in list(unreachable_pools)[:still_missing]:
                target_node = next((n for n in all_nodes if _effective_pool_id(n) == pool_id), None)
                if not target_node:
                    continue
                existing_unreach = db.scalar(
                    select(AssetReplicationJob).where(
                        AssetReplicationJob.asset_id == asset_id,
                        AssetReplicationJob.target_pool_id == pool_id,
                        AssetReplicationJob.status == "unreachable_peer",
                    )
                )
                if not existing_unreach:
                    db.add(
                        AssetReplicationJob(
                            id=uid(),
                            asset_id=asset_id,
                            source_pool_id=primary_pool_id,
                            target_pool_id=pool_id,
                            source_node_id=primary_node.id,
                            target_node_id=target_node.id,
                            direction="pull",
                            link_type="none",
                            status="unreachable_peer",
                            error_message="源节点与目标热备节点跨 NAT 互不可直连（已禁止经主服务器中转大视频），请为任一方开放可达入口或待同网节点上线",
                        )
                    )
                recorded_unreachable += 1
        return created, recorded_unreachable

    def _refresh_asset_replication_summary(self, db, asset_id: str) -> None:
        asset = db.get(Record, asset_id)
        if not asset or asset.kind != "assets":
            return
        if (asset.payload or {}).get("storage_mode", "server") != "agent":
            return
        ready_replicas = list(
            db.scalars(
                select(AssetReplica).where(
                    AssetReplica.asset_id == asset_id,
                    AssetReplica.status == "ready",
                )
            )
        )
        active_jobs = list(
            db.scalars(
                select(AssetReplicationJob).where(
                    AssetReplicationJob.asset_id == asset_id,
                    AssetReplicationJob.status.in_(("queued", "running")),
                )
            )
        )
        unreach_jobs = list(
            db.scalars(
                select(AssetReplicationJob).where(
                    AssetReplicationJob.asset_id == asset_id,
                    AssetReplicationJob.status == "unreachable_peer",
                )
            )
        )
        desired = int((asset.payload or {}).get("desired_replicas") or 1)
        ready_cnt = len(ready_replicas)
        if ready_cnt >= desired:
            rep_status = "ready"
        elif active_jobs:
            rep_status = "syncing"
        elif unreach_jobs and ready_cnt > 0:
            rep_status = "unreachable_peer"
        elif ready_cnt > 0:
            rep_status = "under_replicated"
        else:
            rep_status = "degraded"
        asset.payload = {
            **asset.payload,
            "ready_replicas": ready_cnt,
            "replication_status": rep_status,
        }
        asset.updated_at = now()

    def enrich_assets_with_replicas(self, db, asset_dicts: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not asset_dicts:
            return asset_dicts
        asset_ids = [str(a["id"]) for a in asset_dicts if a.get("id")]
        replicas = list(db.scalars(select(AssetReplica).where(AssetReplica.asset_id.in_(asset_ids))))
        jobs = list(db.scalars(select(AssetReplicationJob).where(AssetReplicationJob.asset_id.in_(asset_ids))))
        nodes = {n.id: n for n in db.scalars(select(ExecutorNode))}
        nodes_by_pool: dict[str, list[ExecutorNode]] = {}
        for n in nodes.values():
            if n.status != "revoked":
                nodes_by_pool.setdefault(_effective_pool_id(n), []).append(n)

        rep_by_asset: dict[str, list[AssetReplica]] = {}
        for r in replicas:
            rep_by_asset.setdefault(r.asset_id, []).append(r)
        jobs_by_asset: dict[str, list[AssetReplicationJob]] = {}
        for j in jobs:
            jobs_by_asset.setdefault(j.asset_id, []).append(j)

        out: list[dict[str, Any]] = []
        for item in asset_dicts:
            mode = item.get("storage_mode") or "server"
            if mode != "agent":
                out.append({**item, "storage_mode": "server", "replicas": []})
                continue
            aid = str(item["id"])
            reps = rep_by_asset.get(aid, [])
            rep_views = []
            ready_cnt = 0
            for r in reps:
                if r.status == "deleted":
                    continue
                if r.status == "ready":
                    ready_cnt += 1
                pool_nodes = nodes_by_pool.get(r.storage_pool_id, [])
                writer = nodes.get(r.writer_node_id)
                online_nodes = [n for n in pool_nodes if _is_node_upload_online(n, relay_bus=self.relay_bus)]
                rep_views.append(
                    {
                        "storage_pool_id": r.storage_pool_id,
                        "writer_node_id": r.writer_node_id,
                        "node_name": writer.name if writer else r.writer_node_id,
                        "role": r.role,
                        "status": r.status,
                        "online": bool(online_nodes),
                        "online_node_names": [n.name for n in online_nodes],
                        "verified_at": r.verified_at,
                    }
                )
            desired = int(item.get("desired_replicas") or 1)
            asset_jobs = jobs_by_asset.get(aid, [])
            has_inflight = any(j.status in ("queued", "running") for j in asset_jobs)
            has_unreach = any(j.status == "unreachable_peer" for j in asset_jobs)
            if ready_cnt >= desired:
                rep_status = "ready"
            elif has_inflight:
                rep_status = "syncing"
            elif has_unreach and ready_cnt > 0:
                rep_status = "unreachable_peer"
            elif ready_cnt > 0:
                rep_status = "under_replicated"
            else:
                rep_status = "degraded"
            out.append(
                {
                    **item,
                    "storage_mode": "agent",
                    "desired_replicas": desired,
                    "ready_replicas": ready_cnt,
                    "replication_status": rep_status,
                    "replicas": rep_views,
                }
            )
        return out

    def create_download_ticket(
        self,
        db,
        actor: User,
        asset: Record,
        *,
        client_ip: str,
        local_agent_node_id: str = "",
        page_scheme: str = "http",
    ) -> dict[str, Any]:
        mode = (asset.payload or {}).get("storage_mode", "server")
        if mode != "agent":
            return {
                "storage_mode": "server",
                "download_url": f"/api/assets/{asset.id}/download",
                "filename": asset.payload.get("filename"),
            }
        replicas = list(
            db.scalars(
                select(AssetReplica).where(
                    AssetReplica.asset_id == asset.id,
                    AssetReplica.status == "ready",
                )
            )
        )
        if not replicas:
            raise HTTPException(503, "该资产暂无可用的 Agent 副本，无法下载")
        ready_pools = {r.storage_pool_id: r for r in replicas}
        all_nodes = list(db.scalars(select(ExecutorNode)))
        ranked: list[tuple[int, str, ExecutorNode, AssetReplica, str]] = []
        offline_names: list[str] = []

        for node in all_nodes:
            pool_id = _effective_pool_id(node)
            if pool_id not in ready_pools:
                continue
            if not _is_node_upload_online(node, relay_bus=self.relay_bus) or node.mount_healthy is False:
                offline_names.append(node.name)
                continue
            eps = _node_endpoints(node)
            if not eps:
                offline_names.append(node.name)
                continue
            tier, lan_hint = classify_node_lan_tier(client_ip, node, local_agent_node_id=local_agent_node_id)
            chosen_url = ""
            if tier == 0:
                chosen_url = next((e["url"] for e in eps if e.get("kind") == "loopback"), "")
            if not chosen_url and page_scheme == "https":
                chosen_url = next((e["url"] for e in eps if str(e.get("url") or "").startswith("https://")), "")
            if not chosen_url:
                chosen_url = next((e["url"] for e in eps if str(e.get("kind") or "").startswith("lan")), "") or eps[0]["url"]
            ranked.append((tier, lan_hint, node, ready_pools[pool_id], chosen_url))

        if not ranked:
            names = "、".join(sorted(set(offline_names))) or "未知节点"
            raise HTTPException(503, f"该视频存放于节点 [{names}]，当前均离线，请任一节点上线后重试下载")

        ranked.sort(key=lambda x: x[0])
        tier, lan_hint, node, rep, base_url = ranked[0]
        read_ticket = self._issue_read_ticket(
            node,
            asset_id=asset.id,
            relative_path=rep.relative_path,
            sha256=rep.sha256,
            ttl_sec=300,
        )
        return {
            "storage_mode": "agent",
            "node_id": node.id,
            "node_name": node.name,
            "tier": tier,
            "lan_hint": lan_hint,
            "download_url": f"{base_url.rstrip('/')}/agent-media/assets/{asset.id}?ticket={read_ticket}&filename={asset.payload.get('filename', '')}",
            "read_ticket": read_ticket,
            "filename": asset.payload.get("filename"),
            "sha256": rep.sha256,
        }

    def has_available_asset_file(self, db, asset: Record | None) -> bool:
        if not live_record(asset, "assets"):
            return False
        mode = (asset.payload or {}).get("storage_mode", "server")
        if mode != "agent":
            return (self.data_dir / "assets" / asset.id).is_file()
        rep = db.scalar(
            select(AssetReplica.id).where(
                AssetReplica.asset_id == asset.id,
                AssetReplica.status.in_(("ready", "syncing")),
            )
        )
        return rep is not None

    def fetch_cover_bytes_from_replica(self, db, asset: Record) -> bytes | None:
        """Fallback for WeChat Official Account cover when an image asset was stored in agent mode."""
        if (asset.payload or {}).get("storage_mode", "server") != "agent":
            path = self.data_dir / "assets" / asset.id
            return path.read_bytes() if path.is_file() else None
        replicas = list(
            db.scalars(
                select(AssetReplica).where(
                    AssetReplica.asset_id == asset.id,
                    AssetReplica.status == "ready",
                )
            )
        )
        for rep in replicas:
            node = db.get(ExecutorNode, rep.writer_node_id)
            if not node or not _is_node_upload_online(node, relay_bus=self.relay_bus):
                continue
            eps = _node_endpoints(node)
            if not eps:
                continue
            ticket = self._issue_read_ticket(
                node,
                asset_id=asset.id,
                relative_path=rep.relative_path,
                sha256=rep.sha256,
                ttl_sec=120,
            )
            for ep in eps:
                url = f"{str(ep['url']).rstrip('/')}/agent-media/assets/{asset.id}"
                try:
                    with httpx.Client(timeout=15.0, follow_redirects=False, trust_env=False, verify=False) as client:
                        resp = client.get(url, params={"ticket": ticket})
                        if resp.status_code == 200 and hashlib.sha256(resp.content).hexdigest() == rep.sha256:
                            return resp.content
                except Exception:
                    continue
        return None

    # ---------- E ∩ R Local-Replica-First Publish Routing ----------

    def resolve_execution_node_for_assets(
        self,
        db,
        *,
        primary_account: PlatformAccount,
        asset_ids: list[str],
        actor: User | None,
    ) -> ResolvedExecutionChoice:
        """Choose execution node prioritizing E ∩ R (eligible account node that already holds local asset replica)."""
        primary_node = db.get(ExecutorNode, primary_account.node_id)
        cfg = self.get_config(db)
        if not cfg.get("prefer_local_replica_executor", True) or not asset_ids:
            return ResolvedExecutionChoice(primary_node, primary_account, False, "default_bound_node")

        # Determine which assets are in agent mode and find their ready storage pools
        agent_asset_pools: list[set[str]] = []
        for aid in asset_ids:
            asset = db.get(Record, aid)
            if not asset or (asset.payload or {}).get("storage_mode", "server") != "agent":
                continue
            pools = {
                r.storage_pool_id
                for r in db.scalars(
                    select(AssetReplica).where(
                        AssetReplica.asset_id == aid,
                        AssetReplica.status == "ready",
                    )
                )
            }
            agent_asset_pools.append(pools)

        if not agent_asset_pools:
            return ResolvedExecutionChoice(primary_node, primary_account, False, "server_mode_assets")

        # Pools that hold ALL required agent-mode assets
        common_ready_pools = set.intersection(*agent_asset_pools) if agent_asset_pools else set()

        # Build Eligible Executor Pool E: all active accounts sharing (platform, vendor_uid) on online unswitched nodes
        eq_accounts = list(
            db.scalars(
                select(PlatformAccount).where(
                    PlatformAccount.platform == primary_account.platform,
                    PlatformAccount.vendor_uid == primary_account.vendor_uid,
                    PlatformAccount.active.is_(True),
                    PlatformAccount.account_status == "active",
                )
            )
        )
        eligible: list[tuple[PlatformAccount, ExecutorNode, bool]] = []
        for acc in eq_accounts:
            node = db.get(ExecutorNode, acc.node_id)
            if not node or node.status == "revoked":
                continue
            if not bool(getattr(node, "is_activated", False)):
                continue
            if actor is not None and node.node_scope == "client_local" and actor.role != "admin" and node.owner_user_id != actor.id:
                continue
            if acc.promoter_account_id:
                pa = db.get(PromoterAccount, acc.promoter_account_id)
                if pa and pa.status != "active":
                    continue
                if pa and pa.external_user_id and node.active_promoter_user_id:
                    if (pa.external_user_id, pa.external_sub_id or "") != (
                        node.active_promoter_user_id,
                        node.active_promoter_sub_id or "",
                    ):
                        continue
            online = _is_node_mcp_online(node, relay_bus=self.relay_bus)
            if not online:
                continue
            pool_id = _effective_pool_id(node)
            has_local = bool(node.mount_healthy is not False and pool_id in common_ready_pools)
            eligible.append((acc, node, has_local))

        # First priority: E ∩ R (online eligible node that already has local replica!)
        hits = [item for item in eligible if item[2]]
        if hits:
            # Prefer original bound account/node on tie, otherwise lowest active uploads / queued cmds
            def _hit_sort(item: tuple[PlatformAccount, ExecutorNode, bool]) -> tuple:
                acc, node, _ = item
                is_primary = 0 if acc.id == primary_account.id else 1
                prof = node.network_profile_json if isinstance(node.network_profile_json, dict) else {}
                load = int(prof.get("active_uploads") or 0)
                return (is_primary, load, node.id)

            hits.sort(key=_hit_sort)
            best_acc, best_node, _ = hits[0]
            return ResolvedExecutionChoice(best_node, best_acc, True, "local_replica_hit")

        return ResolvedExecutionChoice(primary_node, primary_account, False, "no_local_replica_in_eligible_pool")

    def build_media_ref_for_node(
        self,
        db,
        *,
        asset: Record,
        target_node: ExecutorNode,
    ) -> tuple[MediaRef | None, dict[str, Any]]:
        """Build MediaRef for target_node.

        Returns (media_ref, info).
        info['needs_pre_push'] may carry a push instruction dict when source can Push to target but target cannot Pull.
        info['missing_sources'] lists offline/unreachable replica node names when no transfer path exists.
        """
        payload = asset.payload or {}
        mode = payload.get("storage_mode", "server")
        sha256 = str(payload.get("hash") or "")
        filename = str(payload.get("filename") or f"{asset.id}.bin")

        if mode != "agent":
            return (
                MediaRef(
                    asset_id=asset.id,
                    sha256=sha256,
                    filename=filename,
                    storage_mode="server",
                    resolution_mode="server_pull",
                    local_server_path=str(self.data_dir / "assets" / asset.id),
                ),
                {"hit": False, "mode": "server"},
            )

        target_pool_id = _effective_pool_id(target_node)
        replicas = list(
            db.scalars(
                select(AssetReplica).where(
                    AssetReplica.asset_id == asset.id,
                    AssetReplica.status == "ready",
                )
            )
        )
        local_rep = next((r for r in replicas if r.storage_pool_id == target_pool_id), None)

        # Also collect online peer pull sources (as fallback even when local_direct, in case local file was damaged)
        pull_sources: list[PeerMediaSource] = []
        push_candidates: list[tuple[int, ExecutorNode, AssetReplica, str]] = []
        offline_or_unreachable: list[str] = []

        for rep in replicas:
            if rep.storage_pool_id == target_pool_id:
                continue
            src_node = db.get(ExecutorNode, rep.writer_node_id)
            if not src_node or not _is_node_upload_online(src_node, relay_bus=self.relay_bus):
                offline_or_unreachable.append(src_node.name if src_node else rep.writer_node_id)
                continue
            direction, link_type, best_url = _select_peer_transfer_endpoint(db, src_node=src_node, dst_node=target_node)
            pull_url: str | None = None
            if direction == "pull" and best_url:
                pull_url = best_url
            else:
                link_d2s = db.scalar(
                    select(NodeLinkMetric).where(
                        NodeLinkMetric.src_node_id == target_node.id,
                        NodeLinkMetric.dst_node_id == src_node.id,
                    )
                )
                if link_d2s and link_d2s.reachable and link_d2s.best_url:
                    pull_url = link_d2s.best_url
            if pull_url:
                read_ticket = self._issue_read_ticket(
                    src_node,
                    asset_id=asset.id,
                    relative_path=rep.relative_path,
                    sha256=rep.sha256,
                    ttl_sec=300,
                )
                pull_sources.append(
                    PeerMediaSource(
                        node_id=src_node.id,
                        direction="pull",
                        url=f"{pull_url.rstrip('/')}/agent-media/assets/{asset.id}",
                        ticket=read_ticket,
                    )
                )
            elif direction == "push" and best_url:
                rank = 0 if link_type == "lan" else 1
                push_candidates.append((rank, src_node, rep, best_url))
            else:
                offline_or_unreachable.append(f"{src_node.name}(跨NAT不可直连)")

        if local_rep and target_node.mount_healthy is not False and target_node.mount_root:
            local_abs = resolve_node_local_path(target_node.mount_root, local_rep.relative_path)
            return (
                MediaRef(
                    asset_id=asset.id,
                    sha256=local_rep.sha256,
                    filename=filename,
                    storage_mode="agent",
                    resolution_mode="local_direct",
                    storage_pool_id=target_pool_id,
                    relative_path=local_rep.relative_path,
                    local_path=local_abs,
                    peer_sources=pull_sources,
                ),
                {"hit": True, "mode": "local_direct", "local_path": local_abs},
            )

        if pull_sources:
            return (
                MediaRef(
                    asset_id=asset.id,
                    sha256=sha256,
                    filename=filename,
                    storage_mode="agent",
                    resolution_mode="peer_pull",
                    storage_pool_id=target_pool_id,
                    peer_sources=pull_sources,
                ),
                {"hit": False, "mode": "peer_pull"},
            )

        if push_candidates:
            push_candidates.sort(key=lambda x: x[0])
            _, src_node, src_rep, target_url = push_candidates[0]
            ext = Path(filename).suffix.lower() or ".mp4"
            cfg = self.get_config(db)
            upload_ticket = self._issue_upload_ticket(
                target_node,
                asset_id=asset.id,
                max_bytes=int(cfg["agent_max_file_mb"]) * 1024 * 1024,
                allowed_exts=[ext],
                purpose="replicate",
            )
            return (
                None,
                {
                    "hit": False,
                    "mode": "needs_pre_push",
                    "pre_push": {
                        "source_node_id": src_node.id,
                        "target_node_id": target_node.id,
                        "target_pool_id": target_pool_id,
                        "asset_id": asset.id,
                        "source_relative_path": src_rep.relative_path,
                        "filename": filename,
                        "sha256": src_rep.sha256,
                        "target_url": f"{target_url.rstrip('/')}/agent-media/replicate",
                        "upload_ticket": upload_ticket,
                    },
                },
            )

        return (
            None,
            {
                "hit": False,
                "mode": "source_offline",
                "missing_sources": offline_or_unreachable,
            },
        )

    # ---------- Agent Internal Command Dispatch (Replication & Link Probe) ----------

    def dispatch_pending_replications(self, *, limit: int = 10) -> int:
        dispatched = 0
        current_utc = now()
        to_notify: list[str] = []

        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            cfg = self.get_config(db)
            jobs = list(
                db.scalars(
                    select(AssetReplicationJob)
                    .where(AssetReplicationJob.status == "queued")
                    .order_by(AssetReplicationJob.created_at.asc())
                    .limit(limit)
                )
            )
            for job in jobs:
                if job.next_retry_at and job.next_retry_at > current_utc:
                    continue
                asset = db.get(Record, job.asset_id)
                if not live_record(asset, "assets"):
                    job.status = "failed"
                    job.error_message = "资产已删除，取消热备任务"
                    job.updated_at = current_utc
                    continue
                src_node = db.get(ExecutorNode, job.source_node_id)
                dst_node = db.get(ExecutorNode, job.target_node_id)
                src_rep = db.scalar(
                    select(AssetReplica).where(
                        AssetReplica.asset_id == job.asset_id,
                        AssetReplica.storage_pool_id == job.source_pool_id,
                        AssetReplica.status == "ready",
                    )
                )
                if not src_node or not dst_node or not src_rep:
                    job.status = "failed"
                    job.error_message = "源副本或节点已失效"
                    job.updated_at = current_utc
                    continue
                if not _is_node_upload_online(src_node, relay_bus=self.relay_bus) or not _is_node_upload_online(
                    dst_node, relay_bus=self.relay_bus
                ):
                    continue

                direction, link_type, best_url = _select_peer_transfer_endpoint(db, src_node=src_node, dst_node=dst_node)
                if direction is None or not best_url:
                    job.status = "unreachable_peer"
                    job.error_message = "源节点与目标热备节点不可直连（零服务器视频中转策略）"
                    job.updated_at = current_utc
                    self._refresh_asset_replication_summary(db, job.asset_id)
                    continue

                job.direction = direction
                job.link_type = link_type
                job.status = "running"
                job.attempts = int(job.attempts or 0) + 1
                job.updated_at = current_utc

                filename = str((asset.payload or {}).get("filename") or src_rep.relative_path)
                ext = Path(filename).suffix.lower() or ".mp4"
                action_id = f"rep-{job.id}-{job.attempts}"
                if direction == "push":
                    upload_ticket = self._issue_upload_ticket(
                        dst_node,
                        asset_id=job.asset_id,
                        max_bytes=int(cfg["agent_max_file_mb"]) * 1024 * 1024,
                        allowed_exts=[ext],
                        purpose="replicate",
                    )
                    cmd = AgentCommand(
                        id=uid(),
                        action_id=action_id,
                        node_id=src_node.id,
                        tool_name="internal_push_replica",
                        arguments_json={
                            "job_id": job.id,
                            "asset_id": job.asset_id,
                            "source_relative_path": src_rep.relative_path,
                            "filename": filename,
                            "sha256": src_rep.sha256,
                            "target_node_id": dst_node.id,
                            "target_pool_id": job.target_pool_id,
                            "target_url": f"{best_url.rstrip('/')}/agent-media/replicate",
                            "upload_ticket": upload_ticket,
                        },
                        media_refs_json=[],
                        status="queued",
                    )
                    db.add(cmd)
                    to_notify.append(src_node.id)
                else:
                    read_ticket = self._issue_read_ticket(
                        src_node,
                        asset_id=job.asset_id,
                        relative_path=src_rep.relative_path,
                        sha256=src_rep.sha256,
                        ttl_sec=600,
                    )
                    cmd = AgentCommand(
                        id=uid(),
                        action_id=action_id,
                        node_id=dst_node.id,
                        tool_name="internal_pull_replica",
                        arguments_json={
                            "job_id": job.id,
                            "asset_id": job.asset_id,
                            "filename": filename,
                            "sha256": src_rep.sha256,
                            "source_node_id": src_node.id,
                            "source_url": f"{best_url.rstrip('/')}/agent-media/assets/{job.asset_id}",
                            "read_ticket": read_ticket,
                            "target_pool_id": job.target_pool_id,
                        },
                        media_refs_json=[],
                        status="queued",
                    )
                    db.add(cmd)
                    to_notify.append(dst_node.id)
                dispatched += 1
            db.commit()

        if self.relay_bus:
            for nid in set(to_notify):
                self.relay_bus.notify_command(nid)
        return dispatched

    def auto_heal_under_replicated(self, *, limit: int = 10) -> int:
        healed_jobs = 0
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            cfg = self.get_config(db)
            assets = list(
                db.scalars(
                    select(Record)
                    .where(Record.kind == "assets")
                    .order_by(Record.created_at.desc())
                )
            )
            checked = 0
            for asset in assets:
                if checked >= limit:
                    break
                if not live_record(asset, "assets"):
                    continue
                p = asset.payload or {}
                if p.get("storage_mode", "server") != "agent":
                    continue
                desired = int(p.get("desired_replicas") or cfg["hot_standby_replicas"])
                ready_reps = list(
                    db.scalars(
                        select(AssetReplica).where(
                            AssetReplica.asset_id == asset.id,
                            AssetReplica.status == "ready",
                        )
                    )
                )
                if not ready_reps or len(ready_reps) >= desired:
                    continue
                # Find an online source replica
                src_pair = None
                for rep in ready_reps:
                    cand_node = db.get(ExecutorNode, rep.writer_node_id)
                    if cand_node and _is_node_upload_online(cand_node, relay_bus=self.relay_bus):
                        src_pair = (cand_node, rep)
                        break
                if not src_pair:
                    continue
                checked += 1
                src_node, src_rep = src_pair
                created, _ = self._plan_standby_jobs(
                    db,
                    asset_id=asset.id,
                    file_bytes=int(p.get("bytes") or src_rep.bytes or 0),
                    ip_id=asset.ip_id,
                    actor=None,
                    desired_replicas=desired,
                    existing_pools={r.storage_pool_id for r in ready_reps},
                    primary_node=src_node,
                    primary_pool_id=src_rep.storage_pool_id,
                    account_affinity=bool(cfg["account_affinity"]),
                )
                if created > 0:
                    healed_jobs += created
                    self._refresh_asset_replication_summary(db, asset.id)
            db.commit()
        if healed_jobs > 0:
            self.dispatch_pending_replications(limit=limit)
        return healed_jobs

    def sync_asset_replicas(self, db, actor: User, asset: Record) -> dict[str, Any]:
        p = asset.payload or {}
        if p.get("storage_mode", "server") != "agent":
            raise HTTPException(409, "服务器存储模式资产无需热备复制")
        cfg = self.get_config(db)
        desired = int(p.get("desired_replicas") or cfg["hot_standby_replicas"])
        ready_reps = list(
            db.scalars(
                select(AssetReplica).where(
                    AssetReplica.asset_id == asset.id,
                    AssetReplica.status == "ready",
                )
            )
        )
        if not ready_reps:
            raise HTTPException(409, "该资产无可用健康源副本")
        src_pair = None
        for rep in ready_reps:
            n = db.get(ExecutorNode, rep.writer_node_id)
            if n and _is_node_upload_online(n, relay_bus=self.relay_bus):
                src_pair = (n, rep)
                break
        if not src_pair:
            raise HTTPException(409, "持有副本的源 Agent 节点均离线或未激活，已阻断热备补齐操作")
        src_node, src_rep = src_pair
        # Clear previous unreachable_peer records to allow fresh retry
        for old_job in db.scalars(
            select(AssetReplicationJob).where(
                AssetReplicationJob.asset_id == asset.id,
                AssetReplicationJob.status.in_(("failed", "unreachable_peer")),
            )
        ):
            db.delete(old_job)
        db.flush()
        created, unreach = self._plan_standby_jobs(
            db,
            asset_id=asset.id,
            file_bytes=int(p.get("bytes") or src_rep.bytes or 0),
            ip_id=asset.ip_id,
            actor=actor,
            desired_replicas=desired,
            existing_pools={r.storage_pool_id for r in ready_reps},
            primary_node=src_node,
            primary_pool_id=src_rep.storage_pool_id,
            account_affinity=bool(cfg["account_affinity"]),
        )
        self._refresh_asset_replication_summary(db, asset.id)
        if created == 0 and len(ready_reps) < desired:
            if unreach > 0:
                raise HTTPException(409, "目标热备 Agent 与源节点跨 NAT 互不可直连（已禁止经中心服务器中转视频），无法完成热备补齐")
            raise HTTPException(409, "当前没有其他已激活且开启媒体直传的在线 Agent 节点，已阻断热备补齐操作；请先激活或上线备用 Agent")
        return {"queued": created, "unreachable": unreach, "desired_replicas": desired, "ready_replicas": len(ready_reps)}

    def record_replica_report(
        self,
        db,
        *,
        reporting_node: ExecutorNode,
        asset_id: str,
        storage_pool_id: str | None = None,
        target_node_id: str | None = None,
        relative_path: str = "",
        sha256: str = "",
        file_bytes: int = 0,
        status: str = "ready",
        job_id: str | None = None,
        transfer_mbps: float | None = None,
        error_message: str | None = None,
        commit_receipt: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        # If reporting_node pushed to target_node_id, verify target_node's signed receipt!
        owner_node = reporting_node
        if target_node_id and target_node_id != reporting_node.id:
            target = db.get(ExecutorNode, target_node_id)
            if not target:
                raise HTTPException(404, "目标副本节点不存在")
            if status == "ready":
                if not commit_receipt or not target.upload_key_encrypted:
                    raise HTTPException(403, "Push 复制回执缺少目标节点签名")
                target_key = self.secrets.decrypt(target.upload_key_encrypted)
                try:
                    clean = verify_commit_receipt(target_key, commit_receipt)
                except ValueError as exc:
                    raise HTTPException(403, str(exc)) from None
                if str(clean.get("asset_id") or "") != asset_id or str(clean.get("node_id") or "") != target.id:
                    raise HTTPException(422, "Push 复制回执资产或节点不匹配")
                relative_path = str(clean.get("relative_path") or relative_path)
                sha256 = str(clean.get("sha256") or sha256)
                file_bytes = int(clean.get("bytes") or file_bytes)
                if clean.get("mount_root"):
                    target.mount_root = str(clean["mount_root"])
            owner_node = target

        pool_id = (storage_pool_id or "").strip() or _effective_pool_id(owner_node)
        timestamp = now()

        if status == "ready":
            if not is_safe_relative_path(relative_path):
                raise HTTPException(422, "副本相对路径非法")
            rep = db.scalar(
                select(AssetReplica).where(
                    AssetReplica.asset_id == asset_id,
                    AssetReplica.storage_pool_id == pool_id,
                )
            )
            if not rep:
                rep = AssetReplica(
                    id=uid(),
                    asset_id=asset_id,
                    storage_pool_id=pool_id,
                    writer_node_id=owner_node.id,
                    role="standby" if job_id else "on_demand",
                    relative_path=relative_path,
                    sha256=sha256,
                    bytes=file_bytes,
                    status="ready",
                    verified_at=timestamp,
                )
                db.add(rep)
            else:
                rep.writer_node_id = owner_node.id
                rep.relative_path = relative_path
                rep.sha256 = sha256 or rep.sha256
                rep.bytes = file_bytes or rep.bytes
                rep.status = "ready"
                rep.verified_at = timestamp
                rep.last_error = None
                rep.updated_at = timestamp
        elif status in ("missing", "failed"):
            rep = db.scalar(
                select(AssetReplica).where(
                    AssetReplica.asset_id == asset_id,
                    AssetReplica.storage_pool_id == pool_id,
                )
            )
            if rep:
                rep.status = status
                rep.last_error = error_message
                rep.updated_at = timestamp

        if job_id:
            job = db.get(AssetReplicationJob, job_id)
            if job:
                if status == "ready":
                    job.status = "succeeded"
                    job.error_message = None
                    job.updated_at = timestamp
                    if transfer_mbps and transfer_mbps > 0:
                        src_id = job.source_node_id if job.direction == "push" else job.target_node_id
                        dst_id = job.target_node_id if job.direction == "push" else job.source_node_id
                        lm = db.scalar(
                            select(NodeLinkMetric).where(
                                NodeLinkMetric.src_node_id == src_id,
                                NodeLinkMetric.dst_node_id == dst_id,
                            )
                        )
                        if lm:
                            lm.est_mbps = round(float(lm.est_mbps or transfer_mbps) * 0.6 + float(transfer_mbps) * 0.4, 2)
                            lm.probed_at = timestamp
                else:
                    if int(job.attempts or 0) < 3:
                        job.status = "queued"
                        job.next_retry_at = (datetime.now(timezone.utc) + timedelta(seconds=30 * (job.attempts or 1))).isoformat()
                    else:
                        job.status = "failed"
                    job.error_message = error_message or "热备复制失败"
                    job.updated_at = timestamp

        self._refresh_asset_replication_summary(db, asset_id)
        return {"ok": True, "asset_id": asset_id, "storage_pool_id": pool_id, "status": status}

    def trigger_peer_link_probes(self, *, node_ids: list[str] | None = None, force: bool = False) -> int:
        to_notify: list[str] = []
        dispatched = 0
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            if not force:
                cfg = self.get_config(db)
                if cfg.get("upload_mode") != "agent":
                    db.commit()
                    return 0
            all_nodes = [
                n
                for n in db.scalars(select(ExecutorNode))
                if _is_node_upload_online(n, relay_bus=self.relay_bus)
                and (n.network_profile_json or {}).get("upload_enabled")
                and _node_endpoints(n)
            ]
            if len(all_nodes) < 2:
                db.commit()
                return 0
            selected = [n for n in all_nodes if (not node_ids or n.id in node_ids)]
            for src in selected:
                peers = []
                for dst in all_nodes:
                    if dst.id == src.id:
                        continue
                    dst_eps = [e for e in _node_endpoints(dst) if e.get("kind") != "loopback"]
                    if not dst_eps:
                        continue
                    peers.append(
                        {
                            "node_id": dst.id,
                            "endpoints": dst_eps,
                            "probe_ticket": self._issue_probe_ticket(dst, ttl_sec=180),
                        }
                    )
                if not peers:
                    continue
                cmd = AgentCommand(
                    id=uid(),
                    action_id=f"probe-links-{src.id[:8]}-{uid()[:8]}",
                    node_id=src.id,
                    tool_name="internal_probe_peers",
                    arguments_json={"peers": peers},
                    media_refs_json=[],
                    status="queued",
                )
                db.add(cmd)
                to_notify.append(src.id)
                dispatched += 1
            db.commit()
        if self.relay_bus:
            for nid in set(to_notify):
                self.relay_bus.notify_command(nid)
        return dispatched

    def record_link_metrics(self, db, *, src_node: ExecutorNode, results: list[dict[str, Any]]) -> int:
        timestamp = now()
        count = 0
        for item in results:
            dst_id = str(item.get("dst_node_id") or "").strip()
            if not dst_id or dst_id == src_node.id:
                continue
            reachable = bool(item.get("reachable", False))
            link_type = str(item.get("link_type") or ("none" if not reachable else "lan"))
            best_url = str(item.get("best_url") or "") or None
            rtt_ms = float(item["rtt_ms"]) if item.get("rtt_ms") is not None else None
            row = db.scalar(
                select(NodeLinkMetric).where(
                    NodeLinkMetric.src_node_id == src_node.id,
                    NodeLinkMetric.dst_node_id == dst_id,
                )
            )
            if not row:
                row = NodeLinkMetric(
                    id=uid(),
                    src_node_id=src_node.id,
                    dst_node_id=dst_id,
                    reachable=reachable,
                    link_type=link_type,
                    best_url=best_url,
                    rtt_ms=rtt_ms,
                    probed_at=timestamp,
                )
                db.add(row)
            else:
                row.reachable = reachable
                row.link_type = link_type
                row.best_url = best_url
                row.rtt_ms = rtt_ms
                row.probed_at = timestamp
            count += 1
        return count

    # ---------- Server-Driven Lifecycle GC ----------

    def mark_asset_replicas_pending_delete(self, db, asset_id: str) -> int:
        replicas = list(
            db.scalars(
                select(AssetReplica).where(
                    AssetReplica.asset_id == asset_id,
                    AssetReplica.status != "deleted",
                )
            )
        )
        marked = 0
        timestamp = now()
        for rep in replicas:
            rep.status = "pending_delete"
            rep.updated_at = timestamp
            marked += 1
        return marked

    def collect_gc_tasks_for_node(self, db, node: ExecutorNode) -> list[dict[str, Any]]:
        pool_id = _effective_pool_id(node)
        # Pool Leader selection: only lexicographically smallest online node in the pool runs physical GC
        pool_nodes = sorted(
            [
                n.id
                for n in db.scalars(select(ExecutorNode).where(ExecutorNode.status != "revoked"))
                if _effective_pool_id(n) == pool_id and _is_node_upload_online(n, relay_bus=self.relay_bus)
            ]
        )
        if pool_nodes and pool_nodes[0] != node.id:
            return []

        pending = list(
            db.scalars(
                select(AssetReplica).where(
                    AssetReplica.storage_pool_id == pool_id,
                    AssetReplica.status == "pending_delete",
                )
            )
        )
        tasks: list[dict[str, Any]] = []
        for rep in pending:
            # Check if any OTHER active replica in the same pool references the exact same relative_path
            other_live = db.scalar(
                select(AssetReplica.id).where(
                    AssetReplica.storage_pool_id == pool_id,
                    AssetReplica.relative_path == rep.relative_path,
                    AssetReplica.id != rep.id,
                    AssetReplica.status.in_(("ready", "syncing", "uploading")),
                )
            )
            tasks.append(
                {
                    "replica_id": rep.id,
                    "asset_id": rep.asset_id,
                    "relative_path": rep.relative_path,
                    "unlink_file": other_live is None,
                }
            )
        return tasks

    def ack_gc_deleted(self, db, node: ExecutorNode, deleted_ids: list[str]) -> int:
        if not deleted_ids:
            return 0
        pool_id = _effective_pool_id(node)
        timestamp = now()
        done = 0
        for rid in deleted_ids:
            rep = db.get(AssetReplica, rid)
            if rep and rep.storage_pool_id == pool_id and rep.status == "pending_delete":
                rep.status = "deleted"
                rep.updated_at = timestamp
                done += 1
        return done

    def reconcile_expired_asset_gc(self, *, now_dt: datetime | None = None) -> int:
        current_dt = now_dt or datetime.now(timezone.utc)
        marked = 0
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            cfg = self.get_config(db)
            retention_days = int(cfg.get("agent_asset_retention_days") or 30)
            cutoff = (current_dt - timedelta(days=retention_days)).isoformat()
            # Find all agent assets older than retention cutoff that have ONLY terminal publish targets (and at least one)
            all_targets = list(db.scalars(select(PublishTarget)))
            targets_by_asset: dict[str, list[PublishTarget]] = {}
            for t in all_targets:
                snap = t.approved_snapshot_json or {}
                for field in ("video_asset_id", "cover_asset_id"):
                    aid = snap.get(field)
                    if aid:
                        targets_by_asset.setdefault(aid, []).append(t)

            terminal_states = {"PUBLISHED", "CANCELLED", "REJECTED", "MISSED"}
            for aid, tlist in targets_by_asset.items():
                if not tlist:
                    continue
                if not all(t.status in terminal_states and (t.updated_at or "") < cutoff for t in tlist):
                    continue
                asset = db.get(Record, aid)
                if not asset or (asset.payload or {}).get("storage_mode", "server") != "agent":
                    continue
                marked += self.mark_asset_replicas_pending_delete(db, aid)
            db.commit()
        return marked

    def wake_waiting_media_source_attempts(self) -> list[str]:
        """Find WAITING_MEDIA_SOURCE_ONLINE attempts whose asset now has an online reachable source."""
        ready_attempt_ids: list[str] = []
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            waiting = list(
                db.scalars(
                    select(PublishAttempt)
                    .where(PublishAttempt.state == "WAITING_MEDIA_SOURCE_ONLINE")
                    .order_by(PublishAttempt.updated_at.asc())
                )
            )
            for att in waiting:
                target = db.get(PublishTarget, att.target_id)
                if not target:
                    continue
                acc = db.get(PlatformAccount, target.account_id)
                if not acc:
                    continue
                snap = target.approved_snapshot_json or {}
                vid_id = snap.get("video_asset_id")
                if not vid_id:
                    continue
                asset = db.get(Record, vid_id)
                if not live_record(asset, "assets"):
                    continue
                choice = self.resolve_execution_node_for_assets(
                    db, primary_account=acc, asset_ids=[vid_id], actor=None
                )
                if not choice.node:
                    continue
                ref, info = self.build_media_ref_for_node(db, asset=asset, target_node=choice.node)
                if ref is not None or info.get("mode") == "needs_pre_push":
                    att.attempt_no += 1
                    att.state = "QUEUED"
                    att.error_class = None
                    att.error_message = None
                    att.updated_at = now()
                    target.status = "QUEUED"
                    ready_attempt_ids.append(att.id)
            db.commit()
        return ready_attempt_ids
