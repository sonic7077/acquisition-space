"""Unified Xiaovmao operations service across server-connected and client-local modes."""
from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
import hashlib
import ipaddress
import json
import os
import re
import secrets
import ssl
import threading
import time
from typing import Any, Callable
from urllib.parse import urlparse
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
    NodeLinkMetric,
    PlatformAccount,
    PromoterAccount,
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
from ..pixel_media import package_assets, package_for
from ..security import active_ip, approver, can_access_owner, can_ip, can_record, require_ip, require_record
from ..writing import draft_checks, video_publish_copy
from .agent_installer import (
    CPOLAR_DOWNLOAD_URLS,
    CPOLAR_VERSION,
    CURRENT_AGENT_VERSION,
    DEFAULT_PROTOCOL_SCHEME,
    SUPPORTED_AGENT_OS,
    default_agent_download_urls,
    is_agent_version_outdated,
    read_current_agent_script,
    render_install_script,
    render_upgrade_script,
    resolve_agent_download_urls,
    try_start_local_agent,
    validate_download_urls,
)
from .media_storage import _is_node_agent_online, _is_node_mcp_online
from .promoter_probe import (
    apply_promoter_identity_to_node,
    build_promoter_display_label,
    detect_local_promoter_state,
    find_promoter_account,
    mask_mobile_text,
)
from .qr import render_qr_png
from .transport import (
    MediaRef,
    StreamableHttpMcpClient,
    TransportRouter,
    VcatActionCommand,
    VcatActionResult,
    clean_metric_number,
    sanitize_summary,
)
from .wechat_draft import push_official_account_draft

SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
DAILY_LIMIT_PER_ACCOUNT = 3
ACTIVE_DAILY_ATTEMPT_STATES = {
    "QUEUED",
    "WAITING_CLIENT_ONLINE",
    "WAITING_MEDIA_SOURCE_ONLINE",
    "SUBMITTING",
    "ACCEPTED",
    "PUBLISHING",
    "PLATFORM_SCHEDULED",
    "REVIEWING",
    "DRAFT_PUSHED",
    "PUBLISHED",
    "UNKNOWN",
}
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


def _promoter_display_label(pa: PromoterAccount) -> str:
    return build_promoter_display_label(
        remark=pa.remark,
        nickname=pa.nickname,
        username=pa.username,
        masked_mobile=pa.masked_mobile,
        external_user_id=pa.external_user_id,
    )


def _effective_node_status(n: ExecutorNode, *, active_poll: bool = False) -> str:
    cutoff = (datetime.now(timezone.utc) - timedelta(seconds=90)).isoformat()
    effective_status = n.status
    if n.status == "revoked":
        effective_status = "revoked"
    elif active_poll and n.status != "mcp_error":
        effective_status = "online"
    elif n.transport_mode == "direct_http" and not n.token_encrypted:
        effective_status = "offline"
    elif n.transport_mode == "agent_relay" and (not n.last_heartbeat_at or n.last_heartbeat_at < cutoff):
        effective_status = "offline"
    return effective_status


def _promoter_runtime_status(
    pa: PromoterAccount,
    node: ExecutorNode | None,
    *,
    active_poll: bool = False,
) -> tuple[str, str]:
    if pa.status != "active":
        return "disabled", "该渠道推广器账号已下线失效，请重新激活或清理"
    if not node or node.status == "revoked":
        return "offline", "关联执行节点不存在或已吊销"
    eff = _effective_node_status(node, active_poll=active_poll)
    if eff == "mcp_error":
        return "service_error", "执行节点在线，但本机渠道推广器服务异常或未登录会员"
    if eff != "online":
        return "offline", "执行节点离线或未配置访问令牌"
    if pa.identity_source == "local_probe" and pa.external_user_id and node.active_promoter_user_id:
        if (pa.external_user_id, pa.external_sub_id or "") != (node.active_promoter_user_id, node.active_promoter_sub_id or ""):
            cur_label = node.active_promoter_label or f"渠道推广器 #{node.active_promoter_user_id}"
            return "switched_away", f"当前节点已切换为另一账号（{cur_label}），请先切回后再操作"
    return "online_active", "渠道推广器在线且已激活"


def _account_availability(
    a: PlatformAccount,
    pa: PromoterAccount | None,
    node: ExecutorNode | None,
    *,
    active_poll: bool = False,
) -> tuple[str, str]:
    if not a.active:
        if (a.account_status or "") == "deleted" or a.deleted_at:
            return "deleted", "该业务账号已逻辑删除，保留历史发布与数据记录"
        return "removed", "已在渠道推广器移除，仅保留本地历史与审计"
    if (a.account_status or "active") == "disabled":
        return "disabled", "该业务账号已下线禁用，暂不参与发布与实时操作"
    if pa is not None:
        rt, reason = _promoter_runtime_status(pa, node, active_poll=active_poll)
        if rt == "disabled":
            return "promoter_disabled", "所属渠道推广器账号已下线失效，请重新激活或转移至其他渠道推广器"
        if rt == "switched_away":
            return "promoter_switched", reason
        if rt in ("offline", "service_error"):
            return "node_offline", f"{reason}（当前仅展示本地缓存）"
    elif not node or _effective_node_status(node, active_poll=active_poll) != "online":
        return "node_offline", "所属执行节点当前离线或服务异常（当前仅展示本地缓存）"
    if (a.login_status or "") == "登录有效":
        return "ready", "渠道推广器在线且平台账号登录有效"
    return "platform_expired", f"平台账号状态为「{_clean_legacy_login_status(a.login_status)}」，建议重新扫码登录"


def _promoter_dict(
    pa: PromoterAccount,
    node: ExecutorNode | None = None,
    *,
    account_count: int = 0,
    active_poll: bool = False,
) -> dict[str, Any]:
    rt, reason = _promoter_runtime_status(pa, node, active_poll=active_poll)
    return {
        "id": pa.id,
        "provider": pa.provider,
        "external_user_id": pa.external_user_id,
        "external_sub_id": pa.external_sub_id,
        "nickname": pa.nickname,
        "username": pa.username,
        "masked_mobile": pa.masked_mobile,
        "remark": pa.remark or "",
        "display_label": _promoter_display_label(pa),
        "avatar": pa.avatar,
        "node_id": pa.node_id,
        "node_name": node.name if node else None,
        "node_scope": node.node_scope if node else None,
        "owner_scope": pa.owner_scope,
        "owner_user_id": pa.owner_user_id,
        "identity_source": pa.identity_source,
        "capabilities": pa.capabilities_json or {},
        "status": pa.status,
        "deactivated_at": pa.deactivated_at,
        "runtime_status": rt,
        "runtime_reason": reason,
        "account_count": account_count,
        "activated_by": pa.activated_by,
        "activated_at": pa.activated_at,
        "last_seen_at": pa.last_seen_at,
        "last_synced_at": pa.last_synced_at,
        "updated_at": pa.updated_at,
    }


_FORBIDDEN_STORAGE_ROOTS = {
    "/",
    "/bin",
    "/sbin",
    "/usr",
    "/etc",
    "/var",
    "/dev",
    "/proc",
    "/sys",
    "/boot",
    "/root",
    "/System",
    "/Library",
    "/Applications",
}


def _validate_absolute_storage_path(raw_path: str) -> str:
    text = (raw_path or "").strip()
    if not text:
        raise HTTPException(422, "保存路径不能为空")
    if len(text) > 500 or "\x00" in text or "\n" in text or "\r" in text:
        raise HTTPException(422, "保存路径格式非法或超过长度限制")
    is_posix_abs = text.startswith("/")
    is_win_abs = bool(re.match(r"^(?:[A-Za-z]:[\\/]|\\\\[^\\/]+[\\/][^\\/]+)", text))
    if not is_posix_abs and not is_win_abs:
        raise HTTPException(422, "保存路径必须是本机绝对路径（例如 /Users/xxx/videos 或 D:\\videos）")
    if ".." in text.replace("\\", "/").split("/"):
        raise HTTPException(422, "保存路径不允许包含上级目录跳转 (..)")
    norm_posix = text.rstrip("/") or "/"
    if is_posix_abs and norm_posix in _FORBIDDEN_STORAGE_ROOTS:
        raise HTTPException(422, f"不允许使用系统根目录作为文件保存路径: {norm_posix}")
    low = text.lower().rstrip("\\/")
    if is_win_abs and (re.fullmatch(r"[a-z]:", low) or low in ("c:\\windows", "c:\\program files", "c:\\program files (x86)")):
        raise HTTPException(422, f"不允许使用系统根目录作为文件保存路径: {text}")
    return text


def _infer_os_key_from_node(n: ExecutorNode) -> str:
    caps = n.capabilities_json if isinstance(n.capabilities_json, dict) else {}
    os_plat = str(caps.get("os_platform") or "").lower()
    if os_plat.startswith("win"):
        return "windows_x64"
    if os_plat == "linux":
        return "linux_x64"
    return "macos_arm64"


_PUBLIC_HOST_LABEL_RE = re.compile(
    r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$"
)


def _validate_public_advertise_urls(raw_urls: list[str] | str) -> list[str]:
    if isinstance(raw_urls, str):
        items = [x.strip() for x in re.split(r"[\n,]+", raw_urls) if x.strip()]
    elif isinstance(raw_urls, list):
        items = [str(x).strip() for x in raw_urls if str(x).strip()]
    else:
        raise HTTPException(422, "advertise_urls 参数格式无效")
    if len(items) > 5:
        raise HTTPException(422, "单节点最多配置 5 个公网直连地址")
    out: list[str] = []
    for text in items:
        if len(text) > 300 or any(ch in text for ch in ("\r", "\n", "\x00", " ", "\t")):
            raise HTTPException(422, f"公网直连地址格式非法: {text[:80]}")
        parsed = urlparse(text)
        if parsed.scheme.lower() != "https":
            raise HTTPException(422, f"公网直连地址必须使用 https:// 协议: {text}")
        if parsed.username or parsed.password:
            raise HTTPException(422, "公网直连地址不允许包含用户名或密码")
        if parsed.query or parsed.fragment:
            raise HTTPException(422, "公网直连地址不允许包含查询参数或锚点")
        if parsed.path not in ("", "/"):
            raise HTTPException(422, "公网直连地址只需填写协议、域名和可选端口，不要包含路径")
        host = (parsed.hostname or "").strip().lower().rstrip(".")
        if not host:
            raise HTTPException(422, f"公网直连地址缺少有效域名或主机名: {text}")
        if host in ("localhost", "localhost.localdomain") or host.endswith(".localhost") or host.endswith(".local"):
            raise HTTPException(422, f"公网直连地址不允许填写本机回环或局域网域名: {host}")
        try:
            port = parsed.port
        except ValueError:
            raise HTTPException(422, f"公网直连地址端口无效: {text}") from None
        if port is not None and not (1 <= port <= 65535):
            raise HTTPException(422, f"公网直连地址端口超出合法范围: {port}")
        try:
            ip_obj = ipaddress.ip_address(host)
        except ValueError:
            ip_obj = None
        if ip_obj is not None:
            if (
                ip_obj.is_loopback
                or ip_obj.is_private
                or ip_obj.is_link_local
                or ip_obj.is_multicast
                or ip_obj.is_unspecified
                or ip_obj.is_reserved
            ):
                raise HTTPException(422, f"公网直连地址不允许使用内网或回环 IP: {host}")
            host_fmt = f"[{host}]" if ip_obj.version == 6 else host
        else:
            if "." not in host or not _PUBLIC_HOST_LABEL_RE.fullmatch(host):
                raise HTTPException(422, f"公网直连地址域名格式无效: {host}")
            host_fmt = host
        port_suffix = f":{port}" if (port is not None and port != 443) else ""
        norm = f"https://{host_fmt}{port_suffix}"
        if norm not in out:
            out.append(norm)
    return out


def _validate_cpolar_api_url(raw_url: str | None) -> str:
    text = (raw_url or "").strip()
    if not text:
        return ""
    if len(text) > 300 or any(ch in text for ch in ("\r", "\n", "\x00", " ", "\t")):
        raise HTTPException(422, "cpolar 状态接口地址格式非法")
    parsed = urlparse(text)
    if parsed.scheme.lower() not in ("http", "https"):
        raise HTTPException(422, "cpolar 状态接口地址必须以 http:// 或 https:// 开头")
    host = (parsed.hostname or "").strip().lower()
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise HTTPException(422, "cpolar 状态接口仅允许填写本机回环地址（例如 http://127.0.0.1:4040/api/tunnels）")
    try:
        port = parsed.port
    except ValueError:
        raise HTTPException(422, "cpolar 状态接口端口无效") from None
    if port is not None and not (1 <= port <= 65535):
        raise HTTPException(422, "cpolar 状态接口端口超出合法范围")
    return text.rstrip("/")


_CPOLAR_SUBDOMAIN_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
_CPOLAR_REGION_RE = re.compile(r"^[a-z0-9_]{1,32}$")


def _validate_cpolar_authtoken(raw_token: str | None) -> str:
    text = (raw_token or "").strip()
    if not text:
        return ""
    if len(text) > 256 or any(ch in text for ch in ("\r", "\n", "\x00", " ", "\t")):
        raise HTTPException(422, "cpolar Authtoken 格式无效，请检查是否误复制了空格或换行")
    return text


def _validate_cpolar_subdomain(raw_sub: str | None) -> str:
    text = (raw_sub or "").strip()
    if not text:
        return ""
    if not _CPOLAR_SUBDOMAIN_RE.fullmatch(text):
        raise HTTPException(422, "cpolar 固定子域名仅允许字母、数字与连字符（1-63 位）")
    return text


def _validate_cpolar_region(raw_reg: str | None) -> str:
    text = (raw_reg or "").strip().lower()
    if not text:
        return ""
    if not _CPOLAR_REGION_RE.fullmatch(text):
        raise HTTPException(422, "cpolar 区域标识格式无效（例如 cn_top / cn_vip）")
    return text


def _probe_public_advertise_url(
    url: str,
    *,
    probe_ticket: str,
    expected_node_id: str,
    timeout_sec: float = 8.0,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    target = f"{url.rstrip('/')}/agent-media/ping"
    t0 = time.monotonic()
    try:
        if http_client is not None:
            resp = http_client.get(target, headers={"X-Probe-Ticket": probe_ticket}, timeout=timeout_sec)
        else:
            with httpx.Client(timeout=timeout_sec, follow_redirects=False, trust_env=False, verify=True) as client:
                resp = client.get(target, headers={"X-Probe-Ticket": probe_ticket})
        rtt_ms = round((time.monotonic() - t0) * 1000.0, 2)
        if resp.status_code != 200:
            if resp.status_code == 403:
                err = "已连通但票据或节点身份校验失败（HTTP 403），请确认穿透隧道指向当前节点的 18900 端口"
            elif resp.status_code == 429:
                err = "Agent 媒体端口当前触发频控（HTTP 429），请稍后重试"
            elif resp.status_code in (502, 503, 504):
                err = f"穿透网关已响应但后端不可达（HTTP {resp.status_code}），请确认本机 Agent 已启动并监听 18900 端口"
            else:
                err = f"公网探测返回异常状态码 HTTP {resp.status_code}，请确认穿透指向本地 18900 媒体端口"
            return {
                "url": url,
                "reachable": False,
                "rtt_ms": rtt_ms,
                "tls_valid": True,
                "matched_node": False,
                "status_code": resp.status_code,
                "error": err,
            }
        try:
            body = resp.json()
        except Exception:
            body = {}
        ok_flag = isinstance(body, dict) and body.get("ok") is True
        resp_node_id = str(body.get("node_id") or "").strip() if isinstance(body, dict) else ""
        matched = bool(ok_flag and resp_node_id == expected_node_id)
        if not ok_flag:
            err = "响应内容不是有效的 Agent 媒体端口回执，请确认穿透端口指向 18900（而非 18899 或 3199）"
        elif not matched:
            err = f"该公网地址连通到了其他执行节点（{resp_node_id or '未知'}），请核对穿透映射的机器与端口"
        else:
            err = None
        return {
            "url": url,
            "reachable": matched,
            "rtt_ms": rtt_ms,
            "tls_valid": True,
            "matched_node": matched,
            "status_code": 200,
            "error": err,
        }
    except httpx.TimeoutException:
        return {
            "url": url,
            "reachable": False,
            "rtt_ms": round((time.monotonic() - t0) * 1000.0, 2),
            "tls_valid": False,
            "matched_node": False,
            "status_code": None,
            "error": f"公网探测超时（{int(timeout_sec)} 秒），请确认穿透客户端在线且域名可从公网访问",
        }
    except httpx.ConnectError as exc:
        raw_msg = str(exc)
        is_tls_err = isinstance(exc.__cause__, ssl.SSLError) or "CERTIFICATE" in raw_msg.upper() or "SSL" in raw_msg.upper()
        err = (
            "HTTPS 证书校验失败，请确认穿透域名具备受信任的正式 HTTPS 证书"
            if is_tls_err
            else f"无法连接公网地址，请确认穿透隧道已启动且域名拼写正确 ({raw_msg[:120]})"
        )
        return {
            "url": url,
            "reachable": False,
            "rtt_ms": round((time.monotonic() - t0) * 1000.0, 2),
            "tls_valid": not is_tls_err,
            "matched_node": False,
            "status_code": None,
            "error": err,
        }
    except Exception as exc:
        raw_msg = str(exc)
        is_tls_err = "CERTIFICATE" in raw_msg.upper() or "SSL" in raw_msg.upper()
        return {
            "url": url,
            "reachable": False,
            "rtt_ms": round((time.monotonic() - t0) * 1000.0, 2),
            "tls_valid": not is_tls_err,
            "matched_node": False,
            "status_code": None,
            "error": f"公网连通性探测异常: {raw_msg[:160]}",
        }


def _node_dict(
    n: ExecutorNode,
    *,
    default_node_id: str = "",
    active_poll: bool = False,
    queued_commands: int = 0,
    running_commands: int = 0,
    matched_promoter: PromoterAccount | None = None,
    peer_links_summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    hb_dt = _parse_iso(n.last_heartbeat_at)
    heartbeat_age_sec = max(0, int((datetime.now(timezone.utc) - hb_dt).total_seconds())) if hb_dt else None
    effective_status = _effective_node_status(n, active_poll=active_poll)

    caps = n.capabilities_json if isinstance(n.capabilities_json, dict) else {}
    if n.transport_mode == "direct_http":
        channel = "direct_http"
    elif active_poll or caps.get("channel") == "long_poll":
        channel = "long_poll"
    else:
        channel = "short_poll"

    # Separate Agent process online state vs MCP readiness state
    if n.status == "revoked":
        agent_online = False
        mcp_online = False
    elif n.transport_mode == "direct_http":
        agent_online = bool(n.token_encrypted) and effective_status == "online"
        mcp_online = agent_online
    else:
        cutoff = (datetime.now(timezone.utc) - timedelta(seconds=90)).isoformat()
        hb_fresh = bool(n.last_heartbeat_at and n.last_heartbeat_at >= cutoff)
        agent_online = bool(active_poll or (n.status != "offline" and hb_fresh))
        if not agent_online:
            mcp_online = False
        elif effective_status == "mcp_error":
            mcp_online = False
        elif "mcp_ready" in caps:
            mcp_online = bool(caps.get("mcp_ready"))
        else:
            mcp_online = effective_status == "online"

    mcp_port = caps.get("mcp_port")
    mcp_port_open = caps.get("mcp_port_open") if "mcp_port_open" in caps else (True if mcp_online else None)
    mcp_tool_count = caps.get("tool_count") if mcp_online else 0
    mcp_error = caps.get("mcp_error")
    if not mcp_online and not mcp_error:
        if n.transport_mode == "direct_http" and not n.token_encrypted:
            mcp_error = "未配置 MCP 访问令牌"
        elif agent_online:
            mcp_error = "MCP 服务未开启或连接异常"
        else:
            mcp_error = "Agent 离线"

    agent_version = str(caps.get("agent_version") or "").strip() or None
    is_outdated = bool(n.transport_mode == "agent_relay" and is_agent_version_outdated(agent_version))
    supports_self_upgrade = bool(caps.get("supports_self_upgrade"))
    supports_storage_config = bool(caps.get("supports_storage_config"))
    supports_network_config = bool(caps.get("supports_network_config"))
    supports_cpolar_managed = bool(caps.get("supports_cpolar_managed"))
    net_prof = n.network_profile_json if isinstance(n.network_profile_json, dict) else {}
    raw_eps = net_prof.get("endpoints") if isinstance(net_prof.get("endpoints"), list) else []
    wan_https_urls = [
        str(ep["url"])
        for ep in raw_eps
        if isinstance(ep, dict) and ep.get("kind") == "wan" and str(ep.get("url") or "").startswith("https://")
    ]
    advertise_urls = (
        [str(u) for u in net_prof["advertise_urls"] if u]
        if isinstance(net_prof.get("advertise_urls"), list)
        else ([str(u) for u in caps["advertise_urls"] if u] if isinstance(caps.get("advertise_urls"), list) else [])
    )
    cpolar_api_url = str(net_prof.get("cpolar_api_url") or caps.get("cpolar_api_url") or "").strip() or None
    cpolar_info = net_prof.get("cpolar") if isinstance(net_prof.get("cpolar"), dict) else (
        caps.get("cpolar") if isinstance(caps.get("cpolar"), dict) else None
    )

    is_activated = bool(getattr(n, "is_activated", False))
    promoter_activated = bool(matched_promoter and matched_promoter.status == "active")
    promoter_label = (
        _promoter_display_label(matched_promoter)
        if matched_promoter
        else (n.active_promoter_label or (f"渠道推广器 #{n.active_promoter_user_id}" if n.active_promoter_user_id else None))
    )

    return {
        "id": n.id,
        "name": n.name,
        "provider": n.provider or "vcat",
        "node_scope": n.node_scope,
        "owner_user_id": n.owner_user_id,
        "transport_mode": n.transport_mode,
        "mcp_url": n.mcp_url,
        "token_configured": bool(n.token_encrypted),
        "status": effective_status,
        "agent_online": agent_online,
        "mcp_online": mcp_online,
        "mcp_ready": mcp_online,
        "mcp_port": mcp_port,
        "mcp_port_open": mcp_port_open,
        "mcp_tool_count": mcp_tool_count,
        "mcp_error": mcp_error if not mcp_online else None,
        "agent_version": agent_version,
        "latest_agent_version": CURRENT_AGENT_VERSION,
        "is_outdated": is_outdated,
        "supports_self_upgrade": supports_self_upgrade,
        "supports_storage_config": supports_storage_config,
        "supports_network_config": supports_network_config,
        "supports_cpolar_managed": supports_cpolar_managed,
        "advertise_urls": advertise_urls,
        "cpolar_api_url": cpolar_api_url,
        "cpolar": cpolar_info,
        "wan_https_urls": wan_https_urls,
        "has_public_https": bool(wan_https_urls),
        "is_activated": is_activated,
        "is_default": bool(default_node_id and default_node_id == n.id),
        "heartbeat_age_sec": heartbeat_age_sec,
        "channel": channel,
        "active_poll": active_poll,
        "queued_commands": queued_commands,
        "running_commands": running_commands,
        "revoked_at": n.revoked_at,
        "vcat_version": n.vcat_version,
        "last_heartbeat_at": n.last_heartbeat_at,
        "capabilities": caps,
        "active_promoter_user_id": n.active_promoter_user_id,
        "active_promoter_sub_id": n.active_promoter_sub_id,
        "active_promoter_label": promoter_label,
        "detected_promoter_accounts": n.detected_promoter_accounts_json or [],
        "promoter_activated": promoter_activated,
        "promoter_account_id": matched_promoter.id if matched_promoter else None,
        "storage_pool_id": n.storage_pool_id or f"local:{n.id}",
        "storage_pool_type": n.storage_pool_type or "local",
        "mount_root": n.mount_root or caps.get("asset_dir"),
        "mount_healthy": bool(n.mount_healthy) if n.mount_healthy is not None else True,
        "lan_zone": n.lan_zone,
        "egress_ip": n.egress_ip,
        "network_profile": n.network_profile_json or {},
        "peer_links": peer_links_summary or {"reachable_peers": 0, "total_peers": 0},
        "updated_at": n.updated_at,
    }


def _account_dict(
    a: PlatformAccount,
    node: ExecutorNode | None = None,
    promoter: PromoterAccount | None = None,
    *,
    active_poll: bool = False,
) -> dict[str, Any]:
    avail_status, avail_reason = _account_availability(a, promoter, node, active_poll=active_poll)
    return {
        "id": a.id,
        "node_id": a.node_id,
        "node_scope": node.node_scope if node else None,
        "node_name": node.name if node else None,
        "promoter_account_id": a.promoter_account_id,
        "promoter_account_label": _promoter_display_label(promoter) if promoter else None,
        "promoter_provider": promoter.provider if promoter else (node.provider if node else None),
        "promoter_external_user_id": promoter.external_user_id if promoter else None,
        "promoter_username": promoter.username if promoter else None,
        "promoter_masked_mobile": promoter.masked_mobile if promoter else None,
        "vendor_uid": a.vendor_uid,
        "platform": a.platform,
        "platform_name": a.platform_name or PLATFORM_CN_MAP.get(a.platform, a.platform),
        "nickname": a.nickname,
        "avatar": a.avatar,
        "source": a.source or "promoter_import",
        "group_name": a.group_name,
        "tags": a.tags_json or [],
        "remark": a.remark or "",
        "fans_total": a.fans_total,
        "team_id": a.team_id,
        "ip_id": a.ip_id,
        "login_status": _clean_legacy_login_status(a.login_status),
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
        "cover_asset_id": snap.get("cover_asset_id"),
        "video_filename": snap.get("video_filename"),
        "cover_filename": snap.get("cover_filename"),
        "publish_copy": snap.get("desc") if target and target.platform != "GongZhongHao" else None,
        "attempt_no": att.attempt_no,
        "idempotency_key": att.idempotency_key,
        "state": att.state,
        "node_id": att.node_id,
        "submit_started_at": att.submit_started_at,
        "vendor_local_id": att.vendor_local_id,
        "vendor_draft_id": att.vendor_draft_id,
        "vendor_batch_name": att.vendor_batch_name,
        "platform_post_id": att.platform_post_id,
        "evidence_url": att.evidence_url,
        "remote_status": att.remote_status,
        "verification_status": att.verification_status or "pending",
        "verification_detail": att.verification_detail,
        "last_verified_at": att.last_verified_at,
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
            if video_asset_id and video_hash and f"{video_asset_id}_{video_hash[:12]}" in media_text:
                score += 100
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


class VcatOperationsService:
    """Single business service shared by API routes and independent publish worker."""

    def __init__(self, app) -> None:
        self.app = app
        self.Session = app.state.Session
        self.router = TransportRouter(app)
        self._activate_jobs_lock = threading.Lock()
        self._activate_jobs: dict[str, dict[str, Any]] = {}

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
    ) -> tuple[ExecutorNode, VcatActionResult]:
        relay_bus = getattr(self.app.state, "relay_bus", None)
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            try:
                node = self.router.resolve_node(db, node_id=node_id, actor=actor)
            except PermissionError as exc:
                raise HTTPException(403, str(exc)) from None
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from None
            if account_id:
                acc_row = db.get(PlatformAccount, account_id)
                if acc_row:
                    if not acc_row.active:
                        raise HTTPException(409, "目标业务账号已删除或已移除，无法执行实时操作")
                    if (acc_row.account_status or "active") == "disabled":
                        raise HTTPException(409, "该业务账号已下线禁用，请先上线启用后再执行")
                    if acc_row.promoter_account_id:
                        pa_row = db.get(PromoterAccount, acc_row.promoter_account_id)
                        if pa_row:
                            active_poll = bool(relay_bus and relay_bus.is_long_polling(node.id))
                            rt, _ = _promoter_runtime_status(pa_row, node, active_poll=active_poll)
                            if rt == "disabled":
                                raise HTTPException(
                                    409,
                                    "所属渠道推广器已下线失效，请先重新激活或将业务账号转移至其他渠道推广器",
                                )
                            if rt == "switched_away":
                                cur_label = node.active_promoter_label or (
                                    f"渠道推广器 #{node.active_promoter_user_id}" if node.active_promoter_user_id else "其他账号"
                                )
                                target_label = _promoter_display_label(pa_row)
                                raise HTTPException(
                                    409,
                                    f"当前节点的渠道推广器已切换为另一账号（{cur_label}），请先在客户端切回（{target_label}）后再执行该操作",
                                )
            transport = self.router.transport_for(db, node, sync_wait_sec=sync_wait_sec)
            resolved_node_id = node.id
            db.commit()

        cmd = VcatActionCommand(
            action_id=action_id or uid(),
            node_id=resolved_node_id,
            tool_name=tool_name,
            arguments=arguments,
            media_refs=media_refs or [],
            timeout_sec=timeout_sec,
            requires_rate_limit=requires_rate_limit,
        )
        t0 = time.monotonic()
        res = transport.execute(cmd)
        elapsed_ms = int((time.monotonic() - t0) * 1000)

        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            node_row = db.get(ExecutorNode, resolved_node_id)
            if node_row and node_row.transport_mode == "direct_http":
                node_row.status = "offline" if res.status == "NODE_OFFLINE" else "online"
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
            return node_row or node, res

    # ---------- Nodes, Promoters & Pairing ----------

    def _can_access_node(self, db, actor: User, node: ExecutorNode, *, write=False) -> bool:
        return can_access_owner(db, actor, node.owner_user_id, write=write)

    def _can_access_promoter(self, db, actor: User, promoter: PromoterAccount, *, write=False) -> bool:
        return can_access_owner(db, actor, promoter.owner_user_id or promoter.activated_by, write=write)

    def _can_manage_promoter(self, db, actor: User, promoter: PromoterAccount) -> bool:
        return self._can_access_promoter(db, actor, promoter, write=True)

    def _owned_operation_node(self, actor: User, node_id: str | None) -> str | None:
        """Unfiltered upstream reports require an individually owned node."""
        if actor.role == "admin":
            return node_id
        with self.Session() as db:
            if node_id:
                node = db.get(ExecutorNode, node_id)
                if node and node.node_scope == "client_local" and node.owner_user_id == actor.id and node.status != "revoked":
                    return node.id
                raise HTTPException(403, "该操作仅可在本人绑定的渠道推广器节点执行")
            return db.scalar(select(ExecutorNode.id).where(
                ExecutorNode.node_scope == "client_local", ExecutorNode.owner_user_id == actor.id,
                ExecutorNode.status != "revoked",
            ).order_by(ExecutorNode.last_heartbeat_at.desc()))

    def _refresh_direct_node_identity(self, db, node: ExecutorNode | None) -> dict[str, Any] | None:
        if not node or node.transport_mode != "direct_http" or not node.token_encrypted:
            return None
        data_home = getattr(self.app.state, "promoter_data_home", None)
        identity = detect_local_promoter_state(provider=node.provider or "vcat", data_home=data_home)
        if identity.get("detected"):
            apply_promoter_identity_to_node(db, node, identity)
        return identity

    def _promoter_key_map(self, db) -> dict[tuple[str, str, str], PromoterAccount]:
        out: dict[tuple[str, str, str], PromoterAccount] = {}
        for pa in db.scalars(select(PromoterAccount)):
            if pa.external_user_id:
                out[(pa.provider or "vcat", pa.external_user_id, pa.external_sub_id or "")] = pa
        return out

    def _pending_promoter_activations(
        self,
        db,
        actor: User,
        nodes: list[ExecutorNode],
        promoter_by_key: dict[tuple[str, str, str], PromoterAccount],
        *,
        relay_bus=None,
    ) -> list[dict[str, Any]]:
        pending: list[dict[str, Any]] = []
        for n in nodes:
            if not self._can_access_node(db, actor, n):
                continue
            if actor.role == "member" and n.node_scope != "client_local":
                continue
            active_poll = bool(relay_bus and relay_bus.is_long_polling(n.id))
            if _effective_node_status(n, active_poll=active_poll) != "online":
                continue
            if not n.active_promoter_user_id:
                continue
            key = (n.provider or "vcat", n.active_promoter_user_id, n.active_promoter_sub_id or "")
            existing = promoter_by_key.get(key)
            if existing and existing.status == "active":
                continue
            matched_known = next(
                (
                    item
                    for item in (n.detected_promoter_accounts_json or [])
                    if isinstance(item, dict)
                    and str(item.get("external_user_id") or "") == n.active_promoter_user_id
                    and str(item.get("external_sub_id") or "") == (n.active_promoter_sub_id or "")
                ),
                {},
            )
            pending.append(
                {
                    "node_id": n.id,
                    "node_name": n.name,
                    "node_scope": n.node_scope,
                    "provider": n.provider or "vcat",
                    "external_user_id": n.active_promoter_user_id,
                    "external_sub_id": n.active_promoter_sub_id,
                    "nickname": matched_known.get("nickname") or n.active_promoter_label or f"渠道推广器 #{n.active_promoter_user_id}",
                    "username": matched_known.get("username"),
                    "masked_mobile": matched_known.get("masked_mobile"),
                    "display_label": matched_known.get("display_label")
                    or n.active_promoter_label
                    or f"渠道推广器 #{n.active_promoter_user_id}",
                    "default_owner_scope": "personal" if n.node_scope == "client_local" else "team_shared",
                }
            )
        return pending

    def list_nodes(self, actor: User) -> dict[str, Any]:
        relay_bus = getattr(self.app.state, "relay_bus", None)
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            direct_node = self.router.ensure_direct_node(db)
            self._refresh_direct_node_identity(db, direct_node)
            settings = self._settings(db)
            ex = settings.get("executor", {})
            default_node_id = (ex.get("default_node_id") or "").strip()
            rows = list(db.scalars(select(ExecutorNode).order_by(ExecutorNode.created_at.desc())))
            pending_cmds = list(
                db.scalars(select(AgentCommand).where(AgentCommand.status.in_(("queued", "leased"))))
            )
            link_rows = list(db.scalars(select(NodeLinkMetric)))
            promoter_by_key = self._promoter_key_map(db)
            allow_hard_delete = self._hard_delete_enabled(db)
            db.commit()

            queued_map: dict[str, int] = {}
            running_map: dict[str, int] = {}
            for cmd in pending_cmds:
                if cmd.status == "queued":
                    queued_map[cmd.node_id] = queued_map.get(cmd.node_id, 0) + 1
                elif cmd.status == "leased":
                    running_map[cmd.node_id] = running_map.get(cmd.node_id, 0) + 1

            peer_reach_map: dict[str, set[str]] = {}
            peer_total_map: dict[str, set[str]] = {}
            for lm in link_rows:
                peer_total_map.setdefault(lm.src_node_id, set()).add(lm.dst_node_id)
                peer_total_map.setdefault(lm.dst_node_id, set()).add(lm.src_node_id)
                if lm.reachable:
                    peer_reach_map.setdefault(lm.src_node_id, set()).add(lm.dst_node_id)
                    peer_reach_map.setdefault(lm.dst_node_id, set()).add(lm.src_node_id)

            visible_nodes = []
            for n in rows:
                if self._can_access_node(db, actor, n):
                    active_poll = bool(relay_bus and relay_bus.is_long_polling(n.id))
                    matched_promoter = (
                        promoter_by_key.get((n.provider or "vcat", n.active_promoter_user_id, n.active_promoter_sub_id or ""))
                        if n.active_promoter_user_id
                        else None
                    )
                    if matched_promoter and not self._can_access_promoter(db, actor, matched_promoter):
                        continue
                    visible_nodes.append(
                        _node_dict(
                            n,
                            default_node_id=default_node_id,
                            active_poll=active_poll,
                            queued_commands=queued_map.get(n.id, 0),
                            running_commands=running_map.get(n.id, 0),
                            matched_promoter=matched_promoter,
                            peer_links_summary={
                                "reachable_peers": len(peer_reach_map.get(n.id, set())),
                                "total_peers": len(peer_total_map.get(n.id, set())),
                            },
                        )
                    )
            pending_activations = self._pending_promoter_activations(db, actor, rows, promoter_by_key, relay_bus=relay_bus)
            media_svc = getattr(self.app.state, "media_storage", None)
            media_storage_summary = (
                media_svc.get_storage_policy_with_runtime(db, actor)
                if media_svc
                else {"upload_mode": "server", "active_upload_agent_count": 0}
            )
            return {
                "mode": ex.get("mode", "manual"),
                "default_node_id": default_node_id,
                "local_fallback_ready": bool(direct_node and direct_node.token_encrypted),
                "allow_client_local": bool(ex.get("allow_client_local", True)),
                "allow_interaction_write": bool(ex.get("allow_interaction_write", False)),
                "allow_account_hard_delete": allow_hard_delete,
                "catchup_minutes": int(ex.get("catchup_minutes", 30)),
                "preflight_minutes": int(ex.get("preflight_minutes", 30)),
                "media_storage_summary": media_storage_summary,
                "nodes": visible_nodes,
                "pending_promoter_activations": pending_activations,
            }

    def create_pair_code(self, actor: User, node_scope: str, label: str = "") -> dict[str, Any]:
        if node_scope not in ("server_relay", "client_local"):
            raise HTTPException(422, "配对节点类型仅支持 server_relay 或 client_local")
        with self.Session() as db:
            ex = self._settings(db).get("executor", {})
            if node_scope == "server_relay" and actor.role != "admin":
                raise HTTPException(403, "仅管理员可创建服务器执行机配对码")
            if node_scope == "client_local" and not ex.get("allow_client_local", True) and actor.role != "admin":
                raise HTTPException(403, "管理员未启用前端本机渠道推广器模式")

            raw_code = "vcat_pair_" + secrets.token_urlsafe(18)
            expires = (datetime.now(timezone.utc) + timedelta(minutes=30)).isoformat()
            resolved_label = (label or ("前端本机代理" if node_scope == "client_local" else "托管执行机")).strip()[:60]
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            row = AgentPairCode(
                id=uid(),
                code_hash=hashlib.sha256(raw_code.encode()).hexdigest(),
                node_scope=node_scope,
                owner_user_id=actor.id if node_scope == "client_local" else None,
                label=resolved_label,
                expires_at=expires,
                created_by=actor.id,
            )
            db.add(row)
            db.commit()
        agent_mode = "client_local" if node_scope == "client_local" else "server_managed"
        safe_label = resolved_label.replace('"', '\\"')
        return {
            "pair_code": raw_code,
            "node_scope": node_scope,
            "expires_at": expires,
            "command_hint": (
                f"python3 executor/vcat_agent.py --mode {agent_mode} "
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
            if node_id == "server-direct-default":
                self.router.ensure_direct_node(db)
            node = db.get(ExecutorNode, node_id)
            if not node:
                raise HTTPException(404, "执行节点不存在")
            if not self._can_manage_node(actor, node):
                raise HTTPException(403, "无权修改该执行节点名称")
            node.name = clean
            node.updated_at = now()
            default_node_id = (self._settings(db).get("executor", {}).get("default_node_id") or "").strip()
            db.commit()
            return _node_dict(
                node,
                default_node_id=default_node_id,
                active_poll=bool(relay_bus and relay_bus.is_long_polling(node.id)),
            )

    def switch_executor(
        self,
        actor: User,
        *,
        mode: str | None = None,
        default_node_id: str | None = ...,
    ) -> dict[str, Any]:
        if actor.role != "admin":
            raise HTTPException(403, "仅管理员可切换执行模式与默认节点")
        if mode is not None and mode not in ("manual", "server_direct", "server_relay", "client_local", "hybrid"):
            raise HTTPException(422, "执行器模式无效")
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            if default_node_id is not ...:
                clean_default = (default_node_id or "").strip()
                if clean_default:
                    if clean_default == "server-direct-default":
                        self.router.ensure_direct_node(db)
                    target = db.get(ExecutorNode, clean_default)
                    if not target or target.status == "revoked":
                        raise HTTPException(404, "默认执行节点不存在或已吊销")
            else:
                clean_default = None

            settings_row = db.get(Record, "system-settings")
            if not settings_row:
                settings_row = Record(id="system-settings", kind="settings", payload={})
                db.add(settings_row)
            payload = dict(settings_row.payload or {})
            ex = dict(payload.get("executor") or {})
            if mode is not None:
                ex["mode"] = mode
            if clean_default is not None:
                ex["default_node_id"] = clean_default
            payload["executor"] = ex
            settings_row.payload = payload
            settings_row.updated_at = now()
            db.commit()
        return self.list_nodes(actor)

    def get_agent_deploy_config(self, actor: User, base_url: str) -> dict[str, Any]:
        with self.Session() as db:
            ex = self._settings(db).get("executor", {})
        custom_urls = ex.get("agent_download_urls") or {}
        return {
            "supported_os": SUPPORTED_AGENT_OS,
            "default_urls": default_agent_download_urls(base_url),
            "custom_urls": custom_urls if actor.role == "admin" else {},
            "effective_urls": resolve_agent_download_urls(base_url, custom_urls),
            "cpolar_version": CPOLAR_VERSION,
            "cpolar_download_urls": CPOLAR_DOWNLOAD_URLS,
            "protocol_scheme": DEFAULT_PROTOCOL_SCHEME,
            "protocol_start_url": f"{DEFAULT_PROTOCOL_SCHEME}://start",
            "keepalive_summary": [
                "第 1 层 · OS 原生守护：macOS LaunchAgent (KeepAlive=true, 5秒自启) / Windows 计划任务+循环守护 / Linux systemd (Restart=always)",
                "第 2 层 · 进程防假死：单实例文件锁防多开、120秒看门狗阻塞自杀重拉、日志轮转与 7 天媒体缓存自动清理",
                "第 3 层 · 断网与穿透自愈：HTTP 长轮询自动重连、1s→10s 退避重试、内置 cpolar 隧道断线自动重拉与公网域名自动上报",
                "第 4 层 · Web 监控兜底：顶部实时胶囊与每 3 秒节点面板标红告警，支持一键切回本地直连兜底",
            ],
        }

    def create_agent_deploy_plan(
        self,
        actor: User,
        *,
        os_key: str,
        node_scope: str,
        label: str,
        download_url: str | None,
        server_url: str,
        poll_wait: float = 25.0,
        advertise_urls: list[str] | None = None,
        install_cpolar: bool = True,
        cpolar_authtoken: str | None = None,
        cpolar_subdomain: str | None = None,
        cpolar_region: str | None = None,
    ) -> dict[str, Any]:
        if os_key not in SUPPORTED_AGENT_OS:
            raise HTTPException(422, f"不支持的操作系统类型: {os_key}")
        clean_server = server_url.strip().rstrip("/")
        if not clean_server:
            raise HTTPException(422, "服务端访问地址不能为空")
        parsed_srv = urlparse(clean_server)
        if parsed_srv.scheme not in ("http", "https") or not parsed_srv.netloc:
            raise HTTPException(422, "服务端访问地址须为有效 HTTP/HTTPS URL")
        clean_adv_urls = _validate_public_advertise_urls(advertise_urls) if advertise_urls else None
        clean_cp_tok = _validate_cpolar_authtoken(cpolar_authtoken)
        clean_cp_sub = _validate_cpolar_subdomain(cpolar_subdomain)
        clean_cp_reg = _validate_cpolar_region(cpolar_region)

        with self.Session() as db:
            custom_urls = self._settings(db).get("executor", {}).get("agent_download_urls") or {}
        effective_urls = resolve_agent_download_urls(clean_server, custom_urls)
        resolved_download_url = (download_url or "").strip() or effective_urls[os_key]
        try:
            validate_download_urls({os_key: resolved_download_url})
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

        pair = self.create_pair_code(actor, node_scope, label)
        agent_mode = "client_local" if node_scope == "client_local" else "server_managed"
        node_name = (label or ("个人本机Agent" if node_scope == "client_local" else "托管桌面Agent")).strip()
        script_filename, script_content, one_line = render_install_script(
            os_key=os_key,
            download_url=resolved_download_url,
            server_url=clean_server,
            agent_mode=agent_mode,
            pair_code=pair["pair_code"],
            node_name=node_name,
            poll_wait=poll_wait,
            advertise_urls=clean_adv_urls,
            install_cpolar=bool(install_cpolar),
            cpolar_authtoken=clean_cp_tok,
            cpolar_subdomain=clean_cp_sub,
            cpolar_region=clean_cp_reg,
        )
        return {
            "os_key": os_key,
            "os_label": SUPPORTED_AGENT_OS[os_key]["label"],
            "keepalive_detail": SUPPORTED_AGENT_OS[os_key]["keepalive"],
            "node_scope": node_scope,
            "node_name": node_name,
            "pair_code": pair["pair_code"],
            "expires_at": pair["expires_at"],
            "download_url": resolved_download_url,
            "package_url": f"{clean_server}/api/ops/agent/package?os={os_key}",
            "install_cpolar": bool(install_cpolar),
            "cpolar_version": CPOLAR_VERSION,
            "cpolar_download_url": CPOLAR_DOWNLOAD_URLS.get(os_key),
            "script_filename": script_filename,
            "script_content": script_content,
            "one_line_command": one_line,
            "protocol_start_url": f"{DEFAULT_PROTOCOL_SCHEME}://start",
        }

    def try_local_agent_start(self, actor: User) -> dict[str, Any]:
        return try_start_local_agent()

    def probe_node(self, actor: User, node_id: str) -> dict[str, Any]:
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            try:
                node = self.router.resolve_node(db, node_id=node_id, actor=actor)
            except PermissionError as exc:
                raise HTTPException(403, str(exc)) from None
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from None
            db.commit()
            if node.transport_mode == "direct_http":
                token = self.app.state.secrets.decrypt(node.token_encrypted or "")
                if not token:
                    raise HTTPException(422, "节点未配置渠道推广器访问令牌")
                client = StreamableHttpMcpClient(node.mcp_url or "http://127.0.0.1:3199/mcp", token)
                try:
                    tools = client.list_tools(timeout_sec=10)
                except Exception as exc:
                    db.connection().exec_driver_sql("BEGIN IMMEDIATE")
                    n = db.get(ExecutorNode, node.id)
                    if n:
                        n.status = "mcp_error"
                        n.updated_at = now()
                    db.commit()
                    raise HTTPException(502, f"探测渠道推广器服务失败: {exc}") from None
                db.connection().exec_driver_sql("BEGIN IMMEDIATE")
                n = db.get(ExecutorNode, node.id)
                n.status = "online"
                n.last_heartbeat_at = now()
                n.vcat_version = "3.1.0"
                n.capabilities_json = {"tool_count": len(tools), "tool_names": [t.get("name") for t in tools[:30]]}
                self._refresh_direct_node_identity(db, n)
                db.commit()
                return {"node": _node_dict(n), "tool_count": len(tools)}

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
            n = db.get(ExecutorNode, node_id)
            return {"node": _node_dict(n) if n else None, "ok": res.ok, "error": res.error_message}

    def _can_manage_node(self, actor: User, node: ExecutorNode) -> bool:
        return actor.role == "admin" or (node.node_scope == "client_local" and node.owner_user_id == actor.id)

    def revoke_node(self, actor: User, node_id: str) -> dict[str, Any]:
        if node_id == "server-direct-default":
            raise HTTPException(422, "内置直连节点不可吊销，请通过「系统设置 → 发布执行器」切换模式停用")

        relay_bus = getattr(self.app.state, "relay_bus", None)
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            node = db.get(ExecutorNode, node_id)
            if not node:
                raise HTTPException(404, "执行节点不存在")
            if not self._can_manage_node(actor, node):
                raise HTTPException(403, "无权吊销该执行节点")
            node.secret_hash = None
            node.status = "revoked"
            node.revoked_at = now()
            node.updated_at = now()
            settings_row = db.get(Record, "system-settings")
            if settings_row:
                ex = dict((settings_row.payload or {}).get("executor") or {})
                if (ex.get("default_node_id") or "").strip() == node.id:
                    ex["default_node_id"] = ""
                    settings_row.payload = {**(settings_row.payload or {}), "executor": ex}
                    settings_row.updated_at = now()
            for cmd in db.scalars(
                select(AgentCommand).where(AgentCommand.node_id == node.id, AgentCommand.status.in_(("queued", "leased")))
            ):
                cmd.status = "expired"
                cmd.finished_at = now()
                cmd.updated_at = now()
            for att in db.scalars(
                select(PublishAttempt).where(PublishAttempt.node_id == node.id, PublishAttempt.state == "QUEUED")
            ):
                att.state = "WAITING_CLIENT_ONLINE"
                att.error_class = "NODE_REVOKED"
                att.error_message = "执行节点已吊销，请重新配对或改派账号"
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
        if node_id == "server-direct-default":
            raise HTTPException(422, "内置直连节点不可移除")
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            node = db.get(ExecutorNode, node_id)
            if not node:
                raise HTTPException(404, "执行节点不存在")
            if not self._can_manage_node(actor, node):
                raise HTTPException(403, "无权移除该执行节点")
            eff = _node_dict(node)["status"]
            if eff not in ("revoked", "offline"):
                raise HTTPException(409, "在线节点请先执行「吊销下线」后再移除")
            active_accs = list(
                db.scalars(select(PlatformAccount).where(PlatformAccount.node_id == node.id, PlatformAccount.active.is_(True)))
            )
            if active_accs:
                raise HTTPException(409, f"该节点下仍有 {len(active_accs)} 个活跃绑定账号，请先移除账号后再删节点")
            self._log_action(
                db,
                actor_id=actor.id,
                node_id=node.id,
                account_id=None,
                action_type="delete_node",
                tool_name="local_node_delete",
                arguments={"node_id": node.id},
                res=VcatActionResult(action_id=uid(), ok=True, status="SUCCEEDED", payload={"deleted": True}),
                duration_ms=0,
            )
            db.delete(node)
            db.commit()
            return {"ok": True, "deleted_node_id": node_id}

    def activate_node(
        self,
        actor: User,
        node_id: str,
        *,
        remark: str = "",
        masked_mobile: str | None = None,
        owner_scope: str | None = None,
        manual_name: str = "",
    ) -> dict[str, Any]:
        """Lightweight node activation: marks Agent usable without importing or mutating promoter accounts."""
        relay_bus = getattr(self.app.state, "relay_bus", None)
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            if node_id == "server-direct-default":
                self.router.ensure_direct_node(db)
            node = db.get(ExecutorNode, node_id)
            if not node:
                raise HTTPException(404, "执行节点不存在")
            if node.status == "revoked":
                raise HTTPException(409, "已吊销的节点无法激活，请重新配对")
            if not self._can_manage_node(actor, node):
                raise HTTPException(403, "无权激活该执行节点")
            if actor.role == "member" and node.node_scope != "client_local":
                raise HTTPException(403, "仅管理员或团队长可激活共享 Agent 节点")
            if node.transport_mode == "direct_http":
                self._refresh_direct_node_identity(db, node)

            node.is_activated = True
            node.updated_at = now()

            self._log_action(
                db,
                actor_id=actor.id,
                node_id=node.id,
                account_id=None,
                action_type="activate_node",
                tool_name="local_node_activate",
                arguments={"node_id": node.id},
                res=VcatActionResult(action_id=uid(), ok=True, status="SUCCEEDED", payload={"activated": True}),
                duration_ms=0,
            )
            default_node_id = (self._settings(db).get("executor", {}).get("default_node_id") or "").strip()
            active_poll = bool(relay_bus and relay_bus.is_long_polling(node.id))
            promoter = (
                find_promoter_account(
                    db,
                    provider=node.provider or "vcat",
                    external_user_id=node.active_promoter_user_id,
                    external_sub_id=node.active_promoter_sub_id,
                )
                if node.active_promoter_user_id
                else None
            )
            node_out = _node_dict(
                node,
                default_node_id=default_node_id,
                active_poll=active_poll,
                matched_promoter=promoter,
            )
            db.commit()
            return {"ok": True, "node": node_out}

    def deactivate_node(self, actor: User, node_id: str) -> dict[str, Any]:
        """Deactivate a node without revoking credentials or deleting account history."""
        if node_id == "server-direct-default":
            raise HTTPException(422, "内置直连兜底节点请通过运行模式切换停用")
        relay_bus = getattr(self.app.state, "relay_bus", None)
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            node = db.get(ExecutorNode, node_id)
            if not node:
                raise HTTPException(404, "执行节点不存在")
            if node.status == "revoked":
                raise HTTPException(409, "已吊销的节点不可停用")
            if not self._can_manage_node(actor, node):
                raise HTTPException(403, "无权停用该执行节点")
            ts = now()
            node.is_activated = False
            node.updated_at = ts
            self._log_action(
                db,
                actor_id=actor.id,
                node_id=node.id,
                account_id=None,
                action_type="deactivate_node",
                tool_name="local_node_deactivate",
                arguments={"node_id": node.id},
                res=VcatActionResult(action_id=uid(), ok=True, status="SUCCEEDED", payload={"activated": False}),
                duration_ms=0,
            )
            default_node_id = (self._settings(db).get("executor", {}).get("default_node_id") or "").strip()
            active_poll = bool(relay_bus and relay_bus.is_long_polling(node.id))
            node_out = _node_dict(node, default_node_id=default_node_id, active_poll=active_poll)
            db.commit()
            return {"ok": True, "node": node_out}

    def update_node_storage_config(
        self,
        actor: User,
        node_id: str,
        *,
        asset_dir: str,
        migrate_existing: bool = True,
    ) -> dict[str, Any]:
        """Update an online Agent's local absolute media storage directory remotely."""
        clean_dir = _validate_absolute_storage_path(asset_dir)
        relay_bus = getattr(self.app.state, "relay_bus", None)
        with self.Session() as db:
            node = db.get(ExecutorNode, node_id)
            if not node:
                raise HTTPException(404, "执行节点不存在")
            if node.status == "revoked":
                raise HTTPException(409, "执行节点已吊销")
            if not self._can_manage_node(actor, node):
                raise HTTPException(403, "无权修改该执行节点的保存路径")
            if node.transport_mode == "direct_http":
                raise HTTPException(422, "内置直连兜底节点不使用 Agent 本机文件保存路径")
            if not _is_node_agent_online(node, relay_bus=relay_bus):
                raise HTTPException(409, f"节点「{node.name}」的 Agent 当前离线，请先启动 Agent 后再修改保存路径")
            caps = node.capabilities_json if isinstance(node.capabilities_json, dict) else {}
            if not caps.get("supports_storage_config"):
                raise HTTPException(409, f"节点「{node.name}」为旧版 Agent，不支持在线修改保存路径；请先点击「一键升级」更新 Agent")

        _, res = self._execute_mcp(
            actor=actor,
            node_id=node_id,
            account_id=None,
            action_type="update_storage_config",
            tool_name="internal_update_storage_config",
            arguments={"asset_dir": clean_dir, "migrate_existing": bool(migrate_existing)},
            requires_rate_limit=False,
            sync_wait_sec=90.0,
            timeout_sec=90,
        )
        if not res.ok:
            status_code = 409 if res.status == "NODE_OFFLINE" else 502
            raise HTTPException(status_code, res.error_message or "修改 Agent 本机保存路径失败")

        payload = res.payload if isinstance(res.payload, dict) else {}
        new_mount = str(payload.get("mount_root") or clean_dir)
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            node = db.get(ExecutorNode, node_id)
            if node:
                node.mount_root = new_mount
                node.mount_healthy = bool(payload.get("mount_healthy", True))
                caps = dict(node.capabilities_json or {})
                caps["asset_dir"] = new_mount
                node.capabilities_json = caps
                prof = dict(node.network_profile_json or {})
                if payload.get("disk_free_bytes") is not None:
                    prof["disk_free_bytes"] = int(payload["disk_free_bytes"])
                prof["mount_healthy"] = node.mount_healthy
                node.network_profile_json = prof
                node.updated_at = now()
            default_node_id = (self._settings(db).get("executor", {}).get("default_node_id") or "").strip()
            active_poll = bool(relay_bus and relay_bus.is_long_polling(node_id))
            node_out = _node_dict(node, default_node_id=default_node_id, active_poll=active_poll) if node else None
            db.commit()
        return {
            "ok": True,
            "node": node_out,
            "mount_root": new_mount,
            "previous_mount_root": payload.get("previous_mount_root"),
            "migrated_files": int(payload.get("migrated_files") or 0),
        }

    def update_node_network_config(
        self,
        actor: User,
        node_id: str,
        *,
        advertise_urls: list[str] | None = None,
        lan_zone: str | None = ...,
        cpolar_api_url: str | None = ...,
        install_cpolar: bool | None = None,
        cpolar_enabled: bool | None = None,
        cpolar_authtoken: str | None = ...,
        cpolar_subdomain: str | None = ...,
        cpolar_region: str | None = ...,
        verify_connectivity: bool = True,
    ) -> dict[str, Any]:
        """Update an online Agent's public HTTPS tunnel URLs / LAN zone / managed cpolar config and verify HTTPS reachability."""
        cmd_args: dict[str, Any] = {}
        clean_urls: list[str] | None = None
        if advertise_urls is not None:
            clean_urls = _validate_public_advertise_urls(advertise_urls)
            cmd_args["advertise_urls"] = clean_urls
        if lan_zone is not ...:
            raw_zone = "" if lan_zone is None else str(lan_zone).strip()
            if len(raw_zone) > 64 or any(ch in raw_zone for ch in ("\r", "\n", "\x00")):
                raise HTTPException(422, "局域网区域标识 (lan_zone) 长度不能超过 64 且不能包含非法字符")
            cmd_args["lan_zone"] = raw_zone or None
        if cpolar_api_url is not ...:
            cmd_args["cpolar_api_url"] = _validate_cpolar_api_url(cpolar_api_url)
        if install_cpolar is not None:
            cmd_args["install_cpolar"] = bool(install_cpolar)
        if cpolar_enabled is not None:
            cmd_args["cpolar_enabled"] = bool(cpolar_enabled)
        if cpolar_authtoken is not ...:
            clean_tok = _validate_cpolar_authtoken(cpolar_authtoken)
            if clean_tok:
                cmd_args["cpolar_authtoken"] = clean_tok
        if cpolar_subdomain is not ...:
            cmd_args["cpolar_subdomain"] = _validate_cpolar_subdomain(cpolar_subdomain)
        if cpolar_region is not ...:
            cmd_args["cpolar_region"] = _validate_cpolar_region(cpolar_region)

        relay_bus = getattr(self.app.state, "relay_bus", None)
        with self.Session() as db:
            node = db.get(ExecutorNode, node_id)
            if not node:
                raise HTTPException(404, "执行节点不存在")
            if node.status == "revoked":
                raise HTTPException(409, "执行节点已吊销")
            if not self._can_manage_node(actor, node):
                raise HTTPException(403, "无权修改该执行节点的公网直连地址")
            if node.transport_mode == "direct_http":
                raise HTTPException(422, "内置直连兜底节点不支持配置 Agent 公网穿透地址")
            if not _is_node_agent_online(node, relay_bus=relay_bus):
                raise HTTPException(409, f"节点「{node.name}」的 Agent 当前离线，请先启动 Agent 后再配置公网地址")
            caps = node.capabilities_json if isinstance(node.capabilities_json, dict) else {}
            if not caps.get("supports_network_config"):
                raise HTTPException(
                    409,
                    f"节点「{node.name}」当前版本暂不支持在线配置公网地址；请先点击「一键升级」更新 Agent 至 v{CURRENT_AGENT_VERSION}",
                )

        needs_longer_wait = bool(cmd_args.get("install_cpolar") or cmd_args.get("cpolar_enabled"))
        _, res = self._execute_mcp(
            actor=actor,
            node_id=node_id,
            account_id=None,
            action_type="update_network_config",
            tool_name="internal_update_network_config",
            arguments=cmd_args,
            requires_rate_limit=False,
            sync_wait_sec=60.0 if needs_longer_wait else 30.0,
            timeout_sec=60 if needs_longer_wait else 30,
        )
        if not res.ok:
            status_code = 409 if res.status == "NODE_OFFLINE" else 502
            raise HTTPException(status_code, res.error_message or "下发 Agent 公网直连配置失败")

        payload = res.payload if isinstance(res.payload, dict) else {}
        new_prof = payload.get("network_profile") if isinstance(payload.get("network_profile"), dict) else None
        probe_ticket = ""
        probe_urls: list[str] = []
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            node = db.get(ExecutorNode, node_id)
            if node:
                if "lan_zone" in cmd_args:
                    node.lan_zone = cmd_args["lan_zone"]
                elif payload.get("lan_zone") is not None:
                    node.lan_zone = str(payload["lan_zone"]).strip() or None
                if new_prof is not None:
                    node.network_profile_json = new_prof
                else:
                    prof = dict(node.network_profile_json or {})
                    if clean_urls is not None:
                        prof["advertise_urls"] = clean_urls
                    if "cpolar_api_url" in cmd_args:
                        prof["cpolar_api_url"] = cmd_args["cpolar_api_url"] or None
                    if isinstance(payload.get("cpolar"), dict):
                        prof["cpolar"] = payload["cpolar"]
                    node.network_profile_json = prof
                caps = dict(node.capabilities_json or {})
                prof_now = node.network_profile_json if isinstance(node.network_profile_json, dict) else {}
                caps["advertise_urls"] = prof_now.get("advertise_urls") or []
                caps["cpolar_api_url"] = prof_now.get("cpolar_api_url")
                if isinstance(prof_now.get("cpolar"), dict):
                    caps["cpolar"] = prof_now["cpolar"]
                node.capabilities_json = caps
                node.updated_at = now()

                if verify_connectivity:
                    for u in (clean_urls or []):
                        if u not in probe_urls:
                            probe_urls.append(u)
                    cp_live = (prof_now.get("cpolar") or {}).get("public_url") if isinstance(prof_now.get("cpolar"), dict) else None
                    if isinstance(cp_live, str) and cp_live.startswith("https://") and cp_live.rstrip("/") not in probe_urls:
                        probe_urls.append(cp_live.rstrip("/"))
                    for ep in (prof_now.get("endpoints") or []):
                        if isinstance(ep, dict) and ep.get("kind") == "wan" and str(ep.get("url") or "").startswith("https://"):
                            eu = str(ep["url"]).rstrip("/")
                            if eu not in probe_urls:
                                probe_urls.append(eu)
                    if probe_urls:
                        media_svc = getattr(self.app.state, "media_storage", None)
                        if media_svc is not None:
                            probe_ticket = media_svc._issue_probe_ticket(node, ttl_sec=30)

            default_node_id = (self._settings(db).get("executor", {}).get("default_node_id") or "").strip()
            active_poll = bool(relay_bus and relay_bus.is_long_polling(node_id))
            node_out = _node_dict(node, default_node_id=default_node_id, active_poll=active_poll) if node else None
            db.commit()

        checks: list[dict[str, Any]] = []
        if verify_connectivity and probe_urls and probe_ticket:
            custom_probe_client = getattr(self.app.state, "network_probe_client", None)
            for target_url in probe_urls:
                checks.append(
                    _probe_public_advertise_url(
                        target_url,
                        probe_ticket=probe_ticket,
                        expected_node_id=node_id,
                        timeout_sec=8.0,
                        http_client=custom_probe_client,
                    )
                )

        return {
            "ok": True,
            "node": node_out,
            "advertise_urls": (node_out or {}).get("advertise_urls") or [],
            "lan_zone": (node_out or {}).get("lan_zone"),
            "cpolar_api_url": (node_out or {}).get("cpolar_api_url"),
            "cpolar": (node_out or {}).get("cpolar"),
            "cpolar_newly_installed": bool(payload.get("cpolar_newly_installed", False)),
            "connectivity_checks": checks,
            "all_reachable": all(bool(c.get("reachable")) for c in checks) if checks else True,
        }

    def upgrade_node_agent(
        self,
        actor: User,
        node_id: str,
        *,
        server_url: str,
        os_key: str | None = None,
        restart: bool = True,
        install_cpolar: bool = True,
    ) -> dict[str, Any]:
        """Trigger one-click remote self-upgrade (v2+) or generate in-place upgrade script (legacy), bundling cpolar install."""
        clean_server = (server_url or "").strip().rstrip("/")
        if clean_server:
            parsed_srv = urlparse(clean_server)
            if parsed_srv.scheme not in ("http", "https") or not parsed_srv.netloc:
                raise HTTPException(422, "服务端访问地址须为有效 HTTP/HTTPS URL")
        relay_bus = getattr(self.app.state, "relay_bus", None)
        with self.Session() as db:
            node = db.get(ExecutorNode, node_id)
            if not node:
                raise HTTPException(404, "执行节点不存在")
            if node.status == "revoked":
                raise HTTPException(409, "已吊销的节点无法升级，请重新部署配对")
            if not self._can_manage_node(actor, node):
                raise HTTPException(403, "无权升级该执行节点")
            if node.transport_mode == "direct_http":
                raise HTTPException(422, "内置直连兜底节点无需 Agent 升级")
            caps = node.capabilities_json if isinstance(node.capabilities_json, dict) else {}
            agent_online = _is_node_agent_online(node, relay_bus=relay_bus)
            supports_self_upgrade = bool(caps.get("supports_self_upgrade"))
            current_ver = str(caps.get("agent_version") or "").strip() or None
            resolved_os = os_key if (os_key in SUPPORTED_AGENT_OS) else _infer_os_key_from_node(node)
            node_name = node.name

        if agent_online and supports_self_upgrade:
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
                    "install_cpolar": bool(install_cpolar),
                },
                requires_rate_limit=False,
                sync_wait_sec=90.0 if install_cpolar else 45.0,
                timeout_sec=90 if install_cpolar else 45,
            )
            if not res.ok:
                raise HTTPException(502, res.error_message or "远程触发 Agent 自动升级失败")
            payload = res.payload if isinstance(res.payload, dict) else {}
            cp_suffix = ""
            if payload.get("cpolar_newly_installed"):
                cp_suffix = "，并已自动补装 cpolar 内网穿透客户端"
            elif payload.get("cpolar_installed"):
                cp_suffix = "（本机 cpolar 客户端已就绪）"
            elif payload.get("cpolar_install_error"):
                cp_suffix = f"（cpolar 自动补装未完成：{payload['cpolar_install_error']}，可稍后在「公网地址」重试）"
            return {
                "ok": True,
                "mode": "remote_self_upgrade",
                "node_id": node_id,
                "node_name": node_name,
                "previous_version": current_ver,
                "target_version": CURRENT_AGENT_VERSION,
                "restarting": bool(payload.get("restarting", restart)),
                "sha256": payload.get("sha256") or expected_sha,
                "cpolar_installed": bool(payload.get("cpolar_installed", False)),
                "cpolar_newly_installed": bool(payload.get("cpolar_newly_installed", False)),
                "cpolar_binary_path": payload.get("cpolar_binary_path"),
                "cpolar_install_error": payload.get("cpolar_install_error"),
                "message": f"节点「{node_name}」已完成远程升级（目标版本 v{CURRENT_AGENT_VERSION}）{cp_suffix}，守护进程将在数秒内自动重启并恢复在线",
            }

        if not clean_server:
            raise HTTPException(422, "缺少服务端访问地址，无法生成原地升级脚本")
        with self.Session() as db:
            custom_urls = self._settings(db).get("executor", {}).get("agent_download_urls") or {}
        effective_urls = resolve_agent_download_urls(clean_server, custom_urls)
        resolved_download_url = effective_urls[resolved_os]
        script_filename, script_content, one_line = render_upgrade_script(
            os_key=resolved_os,
            download_url=resolved_download_url,
            server_url=clean_server,
            install_cpolar=bool(install_cpolar),
        )
        reason = (
            "该节点为历史旧版 Agent，尚未内置远程自升级接口，请在对应电脑执行一次原地升级脚本（无需重新配对，保留原节点与令牌，同时自动补装 cpolar 内网穿透绿色客户端，升级完成后即可支持后续远程一键升级）"
            if agent_online
            else "该节点当前离线，请在对应电脑执行一次原地升级脚本以更新并拉起守护进程（无需重新配对，保留原节点与令牌，同时自动补装 cpolar 内网穿透客户端）"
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
            "install_cpolar": bool(install_cpolar),
            "cpolar_version": CPOLAR_VERSION,
            "package_url": f"{clean_server}/api/ops/agent/package?os={resolved_os}",
            "script_filename": script_filename,
            "script_content": script_content,
            "one_line_command": one_line,
            "message": reason,
        }

    def _require_publish_node_available(
        self,
        db,
        acc: PlatformAccount,
        *,
        actor: User | None = None,
        target_node_id: str | None = None,
        asset_ids: list[str] | None = None,
    ) -> ExecutorNode | None:
        """Interactive publish/draft/retry guard: block with 409 if no activated online Agent + MCP is ready."""
        if acc.platform == "GongZhongHao":
            return db.get(ExecutorNode, acc.node_id)
        relay_bus = getattr(self.app.state, "relay_bus", None)
        primary_node = db.get(ExecutorNode, target_node_id or acc.node_id)
        candidates: list[ExecutorNode] = []
        if primary_node:
            candidates.append(primary_node)

        media_svc = getattr(self.app.state, "media_storage", None)
        if media_svc and asset_ids:
            choice = media_svc.resolve_execution_node_for_assets(
                db,
                primary_account=acc,
                asset_ids=asset_ids,
                actor=actor,
            )
            if choice.node and all(c.id != choice.node.id for c in candidates):
                candidates.insert(0, choice.node)
        elif acc.platform and acc.vendor_uid:
            mirror_accs = list(
                db.scalars(
                    select(PlatformAccount).where(
                        PlatformAccount.platform == acc.platform,
                        PlatformAccount.vendor_uid == acc.vendor_uid,
                        PlatformAccount.active.is_(True),
                        PlatformAccount.account_status == "active",
                    )
                )
            )
            for ma in mirror_accs:
                mn = db.get(ExecutorNode, ma.node_id)
                if mn and all(c.id != mn.id for c in candidates):
                    if actor is None or self._can_access_account(db, actor, ma, mn, write=True):
                        candidates.append(mn)

        for cand in candidates:
            if cand.status == "revoked":
                continue
            if not bool(getattr(cand, "is_activated", False)):
                continue
            if _is_node_mcp_online(cand, relay_bus=relay_bus):
                return cand

        if not primary_node:
            raise HTTPException(409, "当前没有可用的已激活在线 Agent 节点，已阻断发布操作；请先部署并激活 Agent")
        if primary_node.status == "revoked":
            raise HTTPException(409, f"执行节点「{primary_node.name}」已吊销，已阻断发布操作；请重新配对或改派账号")
        if not bool(getattr(primary_node, "is_activated", False)):
            raise HTTPException(
                409,
                f"执行节点「{primary_node.name}」尚未激活，已阻断发布操作；请前往「账号与授权」点击「激活」后再重试",
            )
        if not _is_node_agent_online(primary_node, relay_bus=relay_bus):
            raise HTTPException(
                409,
                f"执行节点「{primary_node.name}」的 Agent 当前离线，已阻断发布操作；请先启动 Agent 后再重试",
            )
        caps = primary_node.capabilities_json if isinstance(primary_node.capabilities_json, dict) else {}
        mcp_err = caps.get("mcp_error") or "MCP 服务未开启或连接异常"
        raise HTTPException(
            409,
            f"执行节点「{primary_node.name}」的 MCP 服务离线（{mcp_err}），已阻断发布操作；请先开启 MCP 服务后再重试",
        )

    # ---------- Accounts, Promoters & Binding ----------

    def _can_access_account(
        self, db, actor: User, acc: PlatformAccount, node: ExecutorNode | None,
        promoter: PromoterAccount | None = None, *, write=False,
    ) -> bool:
        if actor.role == "admin":
            return True
        if acc.ip_id and not can_ip(db, actor, acc.ip_id):
            return False
        if promoter is None and acc.promoter_account_id:
            promoter = db.get(PromoterAccount, acc.promoter_account_id)
        promoter_owner = (promoter.owner_user_id or promoter.activated_by) if promoter else None
        owner_id = acc.owner_user_id or promoter_owner or (node.owner_user_id if node else None) or acc.bound_by
        if promoter and not self._can_access_promoter(db, actor, promoter, write=write):
            return False
        return can_access_owner(db, actor, owner_id, write=write)

    def _can_access_target(self, db, actor: User, target: PublishTarget | None, *, write=False) -> bool:
        if not target:
            return actor.role == "admin"
        schedule = db.get(Record, target.schedule_id)
        owner_id = target.created_by or (schedule.owner_id if schedule else None)
        return (not target.ip_id or can_ip(db, actor, target.ip_id)) and can_access_owner(
            db, actor, owner_id, write=write,
        )

    def _can_access_post(self, db, actor: User, post: PublishedPost, account, node, *, write=False) -> bool:
        if actor.role == "admin":
            return True
        if post.ip_id and not can_ip(db, actor, post.ip_id):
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
        promoter: PromoterAccount | None,
        actor: User,
        items: list[dict[str, Any]],
        default_source: str = "promoter_import",
        mark_missing: bool = True,
    ) -> tuple[int, int]:
        returned_uids: set[str] = set()
        synced = 0
        for raw in items:
            if not isinstance(raw, dict) or not raw.get("uid"):
                continue
            v_uid = str(raw["uid"])
            returned_uids.add(v_uid)
            plat_code = str(raw.get("platform") or "")
            existing = None
            if promoter is not None:
                existing = db.scalar(
                    select(PlatformAccount).where(
                        PlatformAccount.promoter_account_id == promoter.id,
                        PlatformAccount.vendor_uid == v_uid,
                    )
                )
                if not existing:
                    existing = db.scalar(
                        select(PlatformAccount).where(
                            PlatformAccount.node_id == node.id,
                            PlatformAccount.vendor_uid == v_uid,
                            PlatformAccount.promoter_account_id.is_(None),
                            PlatformAccount.active.is_(True),
                        )
                    )
                if not existing and plat_code:
                    existing = db.scalar(
                        select(PlatformAccount).where(
                            PlatformAccount.platform == plat_code,
                            PlatformAccount.vendor_uid == v_uid,
                            PlatformAccount.promoter_account_id.is_(None),
                            PlatformAccount.active.is_(True),
                        )
                    )
            else:
                existing = db.scalar(
                    select(PlatformAccount).where(
                        PlatformAccount.node_id == node.id,
                        PlatformAccount.vendor_uid == v_uid,
                    )
                )
            if not existing:
                soft_deleted_stmt = select(PlatformAccount).where(
                    PlatformAccount.vendor_uid == v_uid,
                    PlatformAccount.active.is_(False),
                    PlatformAccount.account_status == "deleted",
                )
                if plat_code:
                    soft_deleted_stmt = soft_deleted_stmt.where(PlatformAccount.platform == plat_code)
                if db.scalar(soft_deleted_stmt):
                    continue
            if existing and not existing.active and ((existing.account_status or "") == "deleted" or existing.deleted_at):
                continue
            plat_name = str(raw.get("platformName") or PLATFORM_CN_MAP.get(plat_code, plat_code))
            raw_tags = raw.get("tags") if isinstance(raw.get("tags"), list) else []
            tags_clean = [str(t.get("name") if isinstance(t, dict) else t).strip() for t in raw_tags if str(t.get("name") if isinstance(t, dict) else t).strip()]
            group_name = str(raw.get("groupName") or "").strip() or None
            remark = str(raw.get("remark") or "").strip()
            fans_total = clean_metric_number(raw.get("fansTotal"))
            if existing:
                if not self._can_access_account(db, actor, existing, node, promoter, write=True):
                    continue
                existing.node_id = node.id
                if promoter is not None and not existing.promoter_account_id:
                    existing.promoter_account_id = promoter.id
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
                existing.login_status = str(raw.get("loginStatus") or existing.login_status)
                existing.active = True
                if (existing.account_status or "active") != "disabled":
                    existing.account_status = "active"
                existing.removed_at = None
                existing.updated_at = now()
            else:
                db.add(
                    PlatformAccount(
                        id=uid(),
                        node_id=node.id,
                        promoter_account_id=promoter.id if promoter is not None else None,
                        vendor_uid=v_uid,
                        owner_user_id=(promoter.owner_user_id or promoter.activated_by) if promoter else node.owner_user_id or actor.id,
                        platform=plat_code,
                        platform_name=plat_name,
                        nickname=str(raw.get("nickname") or v_uid),
                        avatar=raw.get("avatar"),
                        source=default_source,
                        group_name=group_name,
                        tags_json=tags_clean,
                        remark=remark,
                        fans_total=fans_total,
                        login_status=str(raw.get("loginStatus") or "未知"),
                        account_status="active",
                        bound_by=actor.id if node.node_scope == "client_local" else None,
                    )
                )
            synced += 1

        removed_count = 0
        if mark_missing:
            stale_stmt = select(PlatformAccount).where(PlatformAccount.active.is_(True))
            if promoter is not None:
                stale_stmt = stale_stmt.where(PlatformAccount.promoter_account_id == promoter.id)
            else:
                stale_stmt = stale_stmt.where(
                    PlatformAccount.node_id == node.id,
                    PlatformAccount.promoter_account_id.is_(None),
                )
            for stale in db.scalars(stale_stmt):
                if stale.vendor_uid not in returned_uids and self._can_access_account(db, actor, stale, node, promoter, write=True):
                    stale.active = False
                    stale.account_status = "removed"
                    stale.removed_at = now()
                    stale.login_status = "已在渠道推广器移除"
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

    def list_promoter_accounts(self, actor: User) -> dict[str, Any]:
        relay_bus = getattr(self.app.state, "relay_bus", None)
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            direct_node = self.router.ensure_direct_node(db)
            self._refresh_direct_node_identity(db, direct_node)
            nodes = list(db.scalars(select(ExecutorNode)))
            nodes_map = {n.id: n for n in nodes}
            promoters = list(db.scalars(select(PromoterAccount).order_by(PromoterAccount.updated_at.desc())))
            acc_counts: dict[str, int] = {}
            for a in db.scalars(select(PlatformAccount).where(PlatformAccount.active.is_(True))):
                if a.promoter_account_id:
                    acc_counts[a.promoter_account_id] = acc_counts.get(a.promoter_account_id, 0) + 1
            promoter_by_key = self._promoter_key_map(db)
            allow_hard_delete = self._hard_delete_enabled(db)
            db.commit()

            items = []
            for pa in promoters:
                n = nodes_map.get(pa.node_id)
                if self._can_access_promoter(db, actor, pa):
                    active_poll = bool(relay_bus and n and relay_bus.is_long_polling(n.id))
                    items.append(_promoter_dict(pa, n, account_count=acc_counts.get(pa.id, 0), active_poll=active_poll))
            pending = self._pending_promoter_activations(db, actor, nodes, promoter_by_key, relay_bus=relay_bus)
            return {"items": items, "pending_activations": pending, "allow_account_hard_delete": allow_hard_delete}

    def preview_promoter_import(self, actor: User, node_id: str) -> dict[str, Any]:
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            try:
                node = self.router.resolve_node(db, node_id=node_id, actor=actor)
            except PermissionError as exc:
                raise HTTPException(403, str(exc)) from None
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from None
            if not self._can_access_node(db, actor, node, write=True):
                raise HTTPException(403, "没有此渠道推广器节点的操作权限")
            if node.transport_mode == "direct_http":
                self._refresh_direct_node_identity(db, node)
            if actor.role == "member" and node.node_scope != "client_local":
                raise HTTPException(403, "仅管理员或团队长可预览共享节点导入")
            existing = (
                find_promoter_account(
                    db,
                    provider=node.provider or "vcat",
                    external_user_id=node.active_promoter_user_id,
                    external_sub_id=node.active_promoter_sub_id,
                )
                if node.active_promoter_user_id
                else None
            )
            if existing and not self._can_manage_promoter(db, actor, existing):
                raise HTTPException(403, "该渠道推广器身份已归其他账号管理")
            matched_known = next(
                (
                    item
                    for item in (node.detected_promoter_accounts_json or [])
                    if isinstance(item, dict)
                    and str(item.get("external_user_id") or "") == (node.active_promoter_user_id or "")
                    and str(item.get("external_sub_id") or "") == (node.active_promoter_sub_id or "")
                ),
                {},
            )
            node_snapshot = {
                "node_id": node.id,
                "node_name": node.name,
                "node_scope": node.node_scope,
                "provider": node.provider or "vcat",
                "detected": bool(node.active_promoter_user_id),
                "external_user_id": node.active_promoter_user_id,
                "external_sub_id": node.active_promoter_sub_id,
                "nickname": matched_known.get("nickname") or node.active_promoter_label or "",
                "username": matched_known.get("username"),
                "masked_mobile": matched_known.get("masked_mobile"),
                "display_label": matched_known.get("display_label") or node.active_promoter_label or "",
                "already_activated": bool(existing and existing.status == "active"),
                "existing_promoter_id": existing.id if existing else None,
            }
            db.commit()

        _, remote_accounts, _ = self._fetch_all_remote_accounts(actor, node_id=node_id)
        by_platform: dict[str, int] = {}
        for raw in remote_accounts:
            pname = str(raw.get("platformName") or PLATFORM_CN_MAP.get(str(raw.get("platform") or ""), raw.get("platform") or "未知"))
            by_platform[pname] = by_platform.get(pname, 0) + 1

        post_count: int | None = None
        verify_count: int | None = None
        try:
            _, post_res = self._execute_mcp(
                actor=actor,
                node_id=node_id,
                account_id=None,
                action_type="preview_posts",
                tool_name="vcat_list_posts",
                arguments={"page": 1, "pageSize": 1},
                requires_rate_limit=False,
            )
            if post_res.ok and isinstance(post_res.payload, dict):
                if post_res.payload.get("total") is not None:
                    post_count = int(post_res.payload["total"])
                else:
                    post_count = len(post_res.payload.get("list") or [])
        except Exception:
            post_count = None

        try:
            _, verify_res = self._execute_mcp(
                actor=actor,
                node_id=node_id,
                account_id=None,
                action_type="preview_verify_results",
                tool_name="vcat_list_verify_results",
                arguments={"page": 1, "pageSize": 100},
                requires_rate_limit=False,
            )
            if verify_res.ok and isinstance(verify_res.payload, dict):
                if verify_res.payload.get("total") is not None:
                    verify_count = int(verify_res.payload["total"])
                else:
                    verify_count = len(verify_res.payload.get("list") or [])
        except Exception:
            verify_count = None

        return {
            **node_snapshot,
            "account_count": len(remote_accounts),
            "platform_breakdown": by_platform,
            "post_count": post_count,
            "verify_count": verify_count,
            "sample_accounts": [
                {
                    "uid": str(r.get("uid") or ""),
                    "nickname": str(r.get("nickname") or r.get("uid") or ""),
                    "platform_name": str(r.get("platformName") or PLATFORM_CN_MAP.get(str(r.get("platform") or ""), r.get("platform") or "")),
                    "login_status": str(r.get("loginStatus") or "未知"),
                }
                for r in remote_accounts[:20]
            ],
        }

    @staticmethod
    def _default_activate_steps(
        *,
        import_posts: bool = True,
        import_verify: bool = True,
        import_stats: bool = True,
    ) -> list[dict[str, str]]:
        return [
            {
                "key": "activate_promoter",
                "label": "校验节点并激活渠道推广器身份",
                "status": "pending",
                "detail": "等待执行",
            },
            {
                "key": "import_accounts",
                "label": "分页拉取并导入业务账号",
                "status": "pending",
                "detail": "等待执行",
            },
            {
                "key": "import_posts",
                "label": "导入历史作品快照",
                "status": "pending" if import_posts else "skipped",
                "detail": "等待执行" if import_posts else "未勾选，已跳过",
            },
            {
                "key": "import_verify",
                "label": "导入视频号诊断摘要",
                "status": "pending" if import_verify else "skipped",
                "detail": "等待执行" if import_verify else "未勾选，已跳过",
            },
            {
                "key": "import_stats",
                "label": "导入账号粉丝与趋势统计",
                "status": "pending" if import_stats else "skipped",
                "detail": "等待执行" if import_stats else "未勾选，已跳过",
            },
        ]

    def _validate_activate_inputs(
        self,
        db,
        actor: User,
        *,
        node_id: str,
        remark: str = "",
        masked_mobile: str | None = None,
        owner_scope: str | None = None,
        manual_name: str = "",
        require_activated: bool = False,
    ) -> tuple[ExecutorNode, str, str, str, str | None]:
        try:
            node = self.router.resolve_node(db, node_id=node_id, actor=actor)
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from None
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None
        if not self._can_access_node(db, actor, node, write=True):
            raise HTTPException(403, "没有此渠道推广器节点的操作权限")
        if node.transport_mode == "direct_http":
            self._refresh_direct_node_identity(db, node)
        if actor.role == "member" and node.node_scope != "client_local":
            raise HTTPException(403, "仅管理员或团队长可激活共享节点渠道推广器")

        if require_activated:
            relay_bus = getattr(self.app.state, "relay_bus", None)
            if not bool(getattr(node, "is_activated", False)):
                raise HTTPException(409, f"节点「{node.name}」尚未激活，请先点击「激活」后再导入账号数据")
            if not _is_node_agent_online(node, relay_bus=relay_bus):
                raise HTTPException(409, f"节点「{node.name}」的 Agent 当前离线，请先启动 Agent 后再导入账号数据")
            if not _is_node_mcp_online(node, relay_bus=relay_bus):
                caps = node.capabilities_json if isinstance(node.capabilities_json, dict) else {}
                mcp_err = caps.get("mcp_error") or "MCP 服务未开启或连接异常"
                raise HTTPException(409, f"节点「{node.name}」的 MCP 服务离线（{mcp_err}），请先开启 MCP 服务后再导入账号数据")

        default_scope = "personal" if node.node_scope == "client_local" else "team_shared"
        resolved_scope = owner_scope or default_scope
        if resolved_scope not in ("team_shared", "personal"):
            raise HTTPException(422, "归属范围仅支持 team_shared 或 personal")
        if actor.role == "member":
            resolved_scope = "personal"

        clean_remark = (remark or "").strip()
        clean_manual = (manual_name or "").strip()
        clean_mobile = mask_mobile_text(masked_mobile)
        if (masked_mobile or "").strip() and not clean_mobile:
            raise HTTPException(422, "手机号标识格式不正确，请输入11位手机号或脱敏格式（如 138****5678）")
        if not node.active_promoter_user_id:
            fallback_name = clean_manual or clean_remark or node.name
            if not fallback_name:
                raise HTTPException(422, "未探测到本机渠道推广器标识，请填写识别名称后激活")
        return node, resolved_scope, clean_remark, clean_manual, clean_mobile

    def activate_promoter_account(
        self,
        actor: User,
        *,
        node_id: str,
        remark: str = "",
        masked_mobile: str | None = None,
        owner_scope: str | None = None,
        manual_name: str = "",
        import_posts: bool = True,
        import_verify: bool = True,
        import_stats: bool = True,
        progress_cb: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        def _emit(
            *,
            percent: int,
            current_step: str,
            message: str,
            step_status: str | None = None,
            step_detail: str | None = None,
            counts: dict[str, int] | None = None,
            warnings_snapshot: list[str] | None = None,
        ) -> None:
            if progress_cb is None:
                return
            payload: dict[str, Any] = {
                "percent": percent,
                "current_step": current_step,
                "message": message,
            }
            if step_status is not None:
                payload["step_status"] = step_status
            if step_detail is not None:
                payload["step_detail"] = step_detail
            if counts is not None:
                payload["counts"] = counts
            if warnings_snapshot is not None:
                payload["warnings"] = list(warnings_snapshot)
            progress_cb(payload)

        _emit(
            percent=5,
            current_step="activate_promoter",
            step_status="running",
            step_detail="正在校验执行节点与推广器登录身份...",
            message="正在校验节点并激活渠道推广器账号...",
        )

        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            node, resolved_scope, clean_remark, clean_manual, clean_mobile = self._validate_activate_inputs(
                db,
                actor,
                node_id=node_id,
                remark=remark,
                masked_mobile=masked_mobile,
                owner_scope=owner_scope,
                manual_name=manual_name,
            )
            if not node.is_activated:
                node.is_activated = True
                node.updated_at = now()

            ext_uid = node.active_promoter_user_id
            ext_sub = node.active_promoter_sub_id
            provider = node.provider or "vcat"
            matched_known = next(
                (
                    item
                    for item in (node.detected_promoter_accounts_json or [])
                    if isinstance(item, dict)
                    and str(item.get("external_user_id") or "") == (ext_uid or "")
                    and str(item.get("external_sub_id") or "") == (ext_sub or "")
                ),
                {},
            )

            promoter: PromoterAccount | None = None
            if ext_uid:
                promoter = find_promoter_account(db, provider=provider, external_user_id=ext_uid, external_sub_id=ext_sub)
                if promoter:
                    if not self._can_manage_promoter(db, actor, promoter):
                        raise HTTPException(403, "该渠道推广器身份已归其他账号管理")
                    if promoter.node_id != node.id:
                        promoter.node_id = node.id
                        for existing_acc in db.scalars(select(PlatformAccount).where(PlatformAccount.promoter_account_id == promoter.id)):
                            existing_acc.node_id = node.id
                    promoter.status = "active"
                    promoter.deactivated_at = None
                    promoter.nickname = str(matched_known.get("nickname") or node.active_promoter_label or promoter.nickname or clean_manual)
                    if matched_known.get("username") is not None:
                        promoter.username = matched_known.get("username")
                    if clean_mobile:
                        promoter.masked_mobile = clean_mobile
                    elif matched_known.get("masked_mobile") and not promoter.masked_mobile:
                        promoter.masked_mobile = matched_known.get("masked_mobile")
                    if clean_remark:
                        promoter.remark = clean_remark
                    promoter.owner_scope = resolved_scope
                    promoter.owner_user_id = promoter.owner_user_id or promoter.activated_by or actor.id
                    promoter.last_seen_at = now()
                    promoter.updated_at = now()
                else:
                    promoter = PromoterAccount(
                        id=uid(),
                        provider=provider,
                        external_user_id=ext_uid,
                        external_sub_id=ext_sub,
                        nickname=str(matched_known.get("nickname") or node.active_promoter_label or clean_manual or f"渠道推广器 #{ext_uid}"),
                        username=matched_known.get("username"),
                        masked_mobile=clean_mobile or matched_known.get("masked_mobile"),
                        remark=clean_remark,
                        node_id=node.id,
                        owner_scope=resolved_scope,
                        owner_user_id=actor.id,
                        identity_source="local_probe",
                        status="active",
                        activated_by=actor.id,
                        activated_at=now(),
                        last_seen_at=now(),
                    )
                    db.add(promoter)
                    db.flush()
            else:
                fallback_name = clean_manual or clean_remark or node.name
                promoter = db.scalar(
                    select(PromoterAccount).where(
                        PromoterAccount.node_id == node.id,
                        PromoterAccount.identity_source == "manual_fallback",
                        PromoterAccount.status == "active",
                    )
                )
                if promoter:
                    if not self._can_manage_promoter(db, actor, promoter):
                        raise HTTPException(403, "该渠道推广器身份已归其他账号管理")
                    promoter.nickname = fallback_name
                    if clean_remark:
                        promoter.remark = clean_remark
                    if clean_mobile:
                        promoter.masked_mobile = clean_mobile
                    promoter.owner_scope = resolved_scope
                    promoter.owner_user_id = promoter.owner_user_id or promoter.activated_by or actor.id
                    promoter.last_seen_at = now()
                    promoter.updated_at = now()
                else:
                    promoter = PromoterAccount(
                        id=uid(),
                        provider=provider,
                        external_user_id=None,
                        external_sub_id=None,
                        nickname=fallback_name,
                        username=None,
                        masked_mobile=clean_mobile,
                        remark=clean_remark,
                        node_id=node.id,
                        owner_scope=resolved_scope,
                        owner_user_id=actor.id,
                        identity_source="manual_fallback",
                        status="active",
                        activated_by=actor.id,
                        activated_at=now(),
                        last_seen_at=now(),
                    )
                    db.add(promoter)
                    db.flush()
            promoter_id = promoter.id
            promoter_label = _promoter_display_label(promoter)
            db.commit()

        _emit(
            percent=15,
            current_step="activate_promoter",
            step_status="completed",
            step_detail=f"已激活渠道推广器「{promoter_label}」",
            message=f"已激活「{promoter_label}」，开始分页拉取业务账号...",
        )
        _emit(
            percent=18,
            current_step="import_accounts",
            step_status="running",
            step_detail="正在向执行节点请求账号列表第 1 页...",
            message="正在从渠道推广器拉取业务账号列表...",
        )

        def _on_account_page(page: int, fetched_count: int, total_remote: int | None) -> None:
            if total_remote and total_remote > 0:
                ratio = min(1.0, fetched_count / total_remote)
                pct = 18 + int(ratio * 18)
                detail = f"已拉取第 {page} 页（{fetched_count}/{total_remote} 个账号）"
            else:
                pct = min(36, 18 + page * 4)
                detail = f"已拉取第 {page} 页（累计 {fetched_count} 个账号）"
            _emit(
                percent=pct,
                current_step="import_accounts",
                step_status="running",
                step_detail=detail,
                message=f"正在拉取业务账号：{detail}",
            )

        _, items, is_complete = self._fetch_all_remote_accounts(
            actor,
            node_id=node_id,
            on_page=_on_account_page,
        )
        _emit(
            percent=38,
            current_step="import_accounts",
            step_status="running",
            step_detail=f"共拉取 {len(items)} 个业务账号，正在写入本地数据库...",
            message=f"正在导入 {len(items)} 个业务账号...",
        )

        stats_account_ids: set[str] = set()
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            node = db.get(ExecutorNode, node_id)
            promoter = db.get(PromoterAccount, promoter_id)
            synced_accounts, removed_accounts = self._upsert_platform_accounts(
                db,
                node=node,
                promoter=promoter,
                actor=actor,
                items=items,
                default_source="promoter_import",
                mark_missing=is_complete,
            )
            promoter.last_synced_at = now()
            promoter.updated_at = now()
            imported_accs = list(
                db.scalars(
                    select(PlatformAccount).where(
                        PlatformAccount.promoter_account_id == promoter.id,
                        PlatformAccount.active.is_(True),
                    )
                )
            )
            uid_to_acc = {a.vendor_uid: (a.id, a.ip_id, a.platform) for a in imported_accs}
            uid_to_name = {a.vendor_uid: a.nickname for a in imported_accs}
            today = business_today()
            if import_stats:
                for a in imported_accs:
                    if a.fans_total is not None:
                        self._upsert_account_stats_snapshot(
                            db,
                            account_id=a.id,
                            ip_id=a.ip_id,
                            today=today,
                            total={"fans": a.fans_total},
                        )
                        stats_account_ids.add(a.id)
            db.commit()

        stats_imported = len(stats_account_ids)
        acc_detail = f"已导入 {synced_accounts} 个业务账号"
        if removed_accounts:
            acc_detail += f"（标记移除 {removed_accounts} 个）"
        _emit(
            percent=45,
            current_step="import_accounts",
            step_status="completed",
            step_detail=acc_detail,
            message=acc_detail,
            counts={
                "accounts_imported": synced_accounts,
                "accounts_removed": removed_accounts,
                "posts_imported": 0,
                "verify_imported": 0,
                "stats_imported": stats_imported,
            },
        )

        warnings: list[str] = []
        posts_imported = 0
        verify_imported = 0

        if import_posts:
            _emit(
                percent=48,
                current_step="import_posts",
                step_status="running",
                step_detail="正在读取渠道推广器历史作品缓存...",
                message="正在导入历史作品快照...",
            )
            try:
                all_posts: list[dict[str, Any]] = []
                p_page = 1
                while p_page <= 20:
                    _, p_res = self._execute_mcp(
                        actor=actor,
                        node_id=node_id,
                        account_id=None,
                        action_type="import_posts",
                        tool_name="vcat_list_posts",
                        arguments={"page": p_page, "pageSize": 100},
                        requires_rate_limit=False,
                    )
                    if not p_res.ok or not isinstance(p_res.payload, dict):
                        if p_page == 1:
                            warnings.append(f"历史作品缓存导入未完成：{p_res.error_message or '读取失败'}")
                        break
                    p_batch = p_res.payload.get("list") or []
                    if not isinstance(p_batch, list) or not p_batch:
                        break
                    all_posts.extend(p_batch)
                    total_posts = p_res.payload.get("total")
                    if total_posts is not None and int(total_posts) > 0:
                        post_pct = 48 + int(min(1.0, len(all_posts) / int(total_posts)) * 16)
                        post_page_detail = f"已读取作品第 {p_page} 页（{len(all_posts)}/{int(total_posts)} 条）"
                    else:
                        post_pct = min(64, 48 + p_page * 3)
                        post_page_detail = f"已读取作品第 {p_page} 页（累计 {len(all_posts)} 条）"
                    _emit(
                        percent=post_pct,
                        current_step="import_posts",
                        step_status="running",
                        step_detail=post_page_detail,
                        message=f"正在导入历史作品快照：{post_page_detail}",
                    )
                    if len(p_batch) < 100 or (total_posts is not None and len(all_posts) >= int(total_posts)):
                        break
                    p_page += 1
                if all_posts:
                    with self.Session() as db:
                        db.connection().exec_driver_sql("BEGIN IMMEDIATE")
                        today = business_today()
                        for post_item in all_posts:
                            if not isinstance(post_item, dict):
                                continue
                            v_uid = str(post_item.get("uid") or post_item.get("accountUid") or "")
                            acc_meta = uid_to_acc.get(v_uid)
                            row = self._upsert_post_snapshot(
                                db,
                                p=post_item,
                                default_platform=acc_meta[2] if acc_meta else str(post_item.get("platform") or ""),
                                account_id=acc_meta[0] if acc_meta else None,
                                ip_id=acc_meta[1] if acc_meta else None,
                                vendor_uid=v_uid,
                                today=today,
                            )
                            if row is not None:
                                posts_imported += 1
                        db.commit()
            except Exception as exc:
                warnings.append(f"历史作品缓存导入异常：{exc}")
            _emit(
                percent=70,
                current_step="import_posts",
                step_status="completed",
                step_detail=f"已导入作品快照 {posts_imported} 条" if not warnings else f"导入作品 {posts_imported} 条（有提示）",
                message=f"历史作品快照导入完成（{posts_imported} 条）",
                counts={
                    "accounts_imported": synced_accounts,
                    "accounts_removed": removed_accounts,
                    "posts_imported": posts_imported,
                    "verify_imported": verify_imported,
                    "stats_imported": stats_imported,
                },
                warnings_snapshot=warnings,
            )
        else:
            _emit(
                percent=70,
                current_step="import_posts",
                step_status="skipped",
                step_detail="未勾选导入作品快照，已跳过",
                message="已跳过历史作品快照导入",
            )

        if import_verify:
            _emit(
                percent=72,
                current_step="import_verify",
                step_status="running",
                step_detail="正在读取视频号最近诊断结果...",
                message="正在导入视频号诊断摘要...",
            )
            try:
                _, v_res = self._execute_mcp(
                    actor=actor,
                    node_id=node_id,
                    account_id=None,
                    action_type="import_verify_results",
                    tool_name="vcat_list_verify_results",
                    arguments={"page": 1, "pageSize": 100},
                    requires_rate_limit=False,
                )
                if v_res.ok and isinstance(v_res.payload, dict):
                    v_items = v_res.payload.get("list") or []
                    with self.Session() as db:
                        db.connection().exec_driver_sql("BEGIN IMMEDIATE")
                        for vr in v_items:
                            if not isinstance(vr, dict) or not vr.get("uid"):
                                continue
                            acc_meta = uid_to_acc.get(str(vr["uid"]))
                            if not acc_meta:
                                continue
                            acc_row = db.get(PlatformAccount, acc_meta[0])
                            if acc_row:
                                acc_row.is_verified = bool(vr.get("verified", True))
                                acc_row.last_verified_at = str(vr.get("verifyTime") or vr.get("updatedAt") or now())
                                acc_row.verify_summary_json = vr
                                acc_row.updated_at = now()
                                verify_imported += 1
                        db.commit()
                else:
                    warnings.append(f"视频号诊断结果导入未完成：{v_res.error_message or '读取失败'}")
            except Exception as exc:
                warnings.append(f"视频号诊断结果导入异常：{exc}")
            _emit(
                percent=82,
                current_step="import_verify",
                step_status="completed",
                step_detail=f"已更新视频号诊断摘要 {verify_imported} 条",
                message=f"视频号诊断摘要处理完成（{verify_imported} 条）",
                counts={
                    "accounts_imported": synced_accounts,
                    "accounts_removed": removed_accounts,
                    "posts_imported": posts_imported,
                    "verify_imported": verify_imported,
                    "stats_imported": stats_imported,
                },
                warnings_snapshot=warnings,
            )
        else:
            _emit(
                percent=82,
                current_step="import_verify",
                step_status="skipped",
                step_detail="未勾选导入视频号诊断，已跳过",
                message="已跳过视频号诊断摘要导入",
            )

        if import_stats:
            total_stat_targets = len(uid_to_acc)
            if 0 < total_stat_targets <= 20:
                _emit(
                    percent=84,
                    current_step="import_stats",
                    step_status="running",
                    step_detail=f"准备逐账号拉取 {total_stat_targets} 个账号的粉丝与趋势统计...",
                    message=f"正在导入账号统计快照（0/{total_stat_targets}）...",
                )
                stat_failures = 0
                for idx, (v_uid, (acc_row_id, acc_ip_id, _)) in enumerate(uid_to_acc.items(), start=1):
                    acc_name = uid_to_name.get(v_uid) or v_uid
                    step_pct = 84 + int((idx / total_stat_targets) * 14)
                    _emit(
                        percent=min(98, step_pct),
                        current_step="import_stats",
                        step_status="running",
                        step_detail=f"正在导入账号统计 {idx}/{total_stat_targets}（{acc_name}）",
                        message=f"正在导入账号统计 {idx}/{total_stat_targets}（{acc_name}）",
                    )
                    try:
                        _, s_res = self._execute_mcp(
                            actor=actor,
                            node_id=node_id,
                            account_id=None,
                            action_type="import_account_stats",
                            tool_name="vcat_get_account_stats",
                            arguments={"uid": v_uid},
                            requires_rate_limit=False,
                        )
                        if s_res.ok and isinstance(s_res.payload, dict):
                            with self.Session() as db:
                                db.connection().exec_driver_sql("BEGIN IMMEDIATE")
                                self._upsert_account_stats_snapshot(
                                    db,
                                    account_id=acc_row_id,
                                    ip_id=acc_ip_id,
                                    today=business_today(),
                                    total=s_res.payload.get("total") or {},
                                    daily=s_res.payload.get("daily") or [],
                                )
                                db.commit()
                                stats_account_ids.add(acc_row_id)
                        else:
                            stat_failures += 1
                    except Exception:
                        stat_failures += 1
                        continue
                stats_imported = len(stats_account_ids)
                if stat_failures:
                    warnings.append(f"有 {stat_failures} 个账号的详细统计快照拉取未成功，可稍后在数据页刷新")
                stats_detail = f"已写入 {stats_imported} 个账号的统计快照"
            elif total_stat_targets > 20:
                stats_detail = f"账号数较多（{total_stat_targets} 个），已使用列表粉丝快照（{stats_imported} 个），跳过逐账号趋势查询"
            else:
                stats_detail = "暂无可导入统计的业务账号"

            _emit(
                percent=98,
                current_step="import_stats",
                step_status="completed",
                step_detail=stats_detail,
                message=stats_detail,
                counts={
                    "accounts_imported": synced_accounts,
                    "accounts_removed": removed_accounts,
                    "posts_imported": posts_imported,
                    "verify_imported": verify_imported,
                    "stats_imported": stats_imported,
                },
                warnings_snapshot=warnings,
            )
        else:
            _emit(
                percent=98,
                current_step="import_stats",
                step_status="skipped",
                step_detail="未勾选导入账号统计，已跳过",
                message="已跳过账号统计快照导入",
            )

        relay_bus = getattr(self.app.state, "relay_bus", None)
        with self.Session() as db:
            pa = db.get(PromoterAccount, promoter_id)
            node = db.get(ExecutorNode, pa.node_id) if pa else None
            cnt = db.query(PlatformAccount).filter(PlatformAccount.promoter_account_id == promoter_id, PlatformAccount.active.is_(True)).count()
            active_poll = bool(relay_bus and node and relay_bus.is_long_polling(node.id))
            promoter_view = _promoter_dict(pa, node, account_count=cnt, active_poll=active_poll)

        return {
            "promoter_account": promoter_view,
            "import_summary": {
                "accounts_imported": synced_accounts,
                "accounts_removed": removed_accounts,
                "posts_imported": posts_imported,
                "verify_imported": verify_imported,
                "stats_imported": stats_imported,
                "warnings": warnings,
            },
        }

    def _prune_activate_jobs_locked(self) -> None:
        cutoff = datetime.now(timezone.utc) - timedelta(hours=1)
        expired_ids: list[str] = []
        finished_items: list[tuple[str, str]] = []
        for jid, job in self._activate_jobs.items():
            if job.get("status") == "running":
                continue
            finished_at = job.get("finished_at") or job.get("updated_at")
            dt = _parse_iso(finished_at)
            if dt and dt < cutoff:
                expired_ids.append(jid)
            else:
                finished_items.append((jid, str(finished_at or "")))
        for jid in expired_ids:
            self._activate_jobs.pop(jid, None)
        if len(self._activate_jobs) > 100 and finished_items:
            finished_items.sort(key=lambda pair: pair[1])
            to_drop = len(self._activate_jobs) - 100
            for jid, _ in finished_items[:to_drop]:
                self._activate_jobs.pop(jid, None)

    def start_activate_promoter_job(
        self,
        actor: User,
        *,
        node_id: str,
        remark: str = "",
        masked_mobile: str | None = None,
        owner_scope: str | None = None,
        manual_name: str = "",
        import_posts: bool = True,
        import_verify: bool = True,
        import_stats: bool = True,
        require_activated: bool = False,
    ) -> dict[str, Any]:
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            node, _, _, _, _ = self._validate_activate_inputs(
                db,
                actor,
                node_id=node_id,
                remark=remark,
                masked_mobile=masked_mobile,
                owner_scope=owner_scope,
                manual_name=manual_name,
                require_activated=require_activated,
            )
            node_name = node.name
            actor_id = actor.id
            db.commit()

        job_id = uid()
        created_at = now()
        job_data: dict[str, Any] = {
            "job_id": job_id,
            "actor_id": actor_id,
            "node_id": node_id,
            "node_name": node_name,
            "status": "running",
            "percent": 5,
            "current_step": "activate_promoter",
            "message": "正在启动渠道推广器激活与导入...",
            "steps": self._default_activate_steps(
                import_posts=import_posts,
                import_verify=import_verify,
                import_stats=import_stats,
            ),
            "counts": {
                "accounts_imported": 0,
                "accounts_removed": 0,
                "posts_imported": 0,
                "verify_imported": 0,
                "stats_imported": 0,
            },
            "warnings": [],
            "result": None,
            "error": None,
            "started_at": created_at,
            "updated_at": created_at,
            "finished_at": None,
        }
        with self._activate_jobs_lock:
            self._prune_activate_jobs_locked()
            self._activate_jobs[job_id] = job_data
            initial_snapshot = copy.deepcopy(job_data)

        def _on_progress(event: dict[str, Any]) -> None:
            with self._activate_jobs_lock:
                job = self._activate_jobs.get(job_id)
                if not job or job["status"] != "running":
                    return
                if "percent" in event:
                    job["percent"] = max(int(job.get("percent") or 0), int(event["percent"]))
                step_key = event.get("current_step")
                if step_key:
                    job["current_step"] = step_key
                    for step in job["steps"]:
                        if step["key"] == step_key:
                            if event.get("step_status"):
                                step["status"] = str(event["step_status"])
                            if event.get("step_detail"):
                                step["detail"] = str(event["step_detail"])
                            break
                if event.get("message"):
                    job["message"] = str(event["message"])
                if isinstance(event.get("counts"), dict):
                    job["counts"].update(event["counts"])
                if isinstance(event.get("warnings"), list):
                    job["warnings"] = list(event["warnings"])
                job["updated_at"] = now()

        def _worker() -> None:
            try:
                with self.Session() as db:
                    thread_actor = db.get(User, actor_id)
                if thread_actor is None:
                    raise HTTPException(401, "当前操作用户不存在，请重新登录")
                res = self.activate_promoter_account(
                    thread_actor,
                    node_id=node_id,
                    remark=remark,
                    masked_mobile=masked_mobile,
                    owner_scope=owner_scope,
                    manual_name=manual_name,
                    import_posts=import_posts,
                    import_verify=import_verify,
                    import_stats=import_stats,
                    progress_cb=_on_progress,
                )
                imp = res.get("import_summary") or {}
                label = (res.get("promoter_account") or {}).get("display_label") or node_name
                finished_at = now()
                with self._activate_jobs_lock:
                    job = self._activate_jobs.get(job_id)
                    if job is not None:
                        job["status"] = "completed"
                        job["percent"] = 100
                        job["message"] = (
                            f"已激活渠道推广器「{label}」，共导入 {imp.get('accounts_imported', 0)} 个业务账号"
                        )
                        job["counts"] = {
                            "accounts_imported": int(imp.get("accounts_imported") or 0),
                            "accounts_removed": int(imp.get("accounts_removed") or 0),
                            "posts_imported": int(imp.get("posts_imported") or 0),
                            "verify_imported": int(imp.get("verify_imported") or 0),
                            "stats_imported": int(imp.get("stats_imported") or 0),
                        }
                        job["warnings"] = list(imp.get("warnings") or [])
                        job["result"] = res
                        job["error"] = None
                        job["updated_at"] = finished_at
                        job["finished_at"] = finished_at
            except HTTPException as exc:
                err_msg = str(exc.detail or "激活与导入失败")
                finished_at = now()
                with self._activate_jobs_lock:
                    job = self._activate_jobs.get(job_id)
                    if job is not None:
                        cur_key = job.get("current_step")
                        for step in job["steps"]:
                            if step["key"] == cur_key or step["status"] == "running":
                                step["status"] = "failed"
                                step["detail"] = err_msg
                        job["status"] = "failed"
                        job["error"] = err_msg
                        job["message"] = f"导入失败：{err_msg}"
                        job["updated_at"] = finished_at
                        job["finished_at"] = finished_at
            except Exception as exc:
                err_msg = str(exc) or "激活与导入发生未知错误"
                finished_at = now()
                with self._activate_jobs_lock:
                    job = self._activate_jobs.get(job_id)
                    if job is not None:
                        cur_key = job.get("current_step")
                        for step in job["steps"]:
                            if step["key"] == cur_key or step["status"] == "running":
                                step["status"] = "failed"
                                step["detail"] = err_msg
                        job["status"] = "failed"
                        job["error"] = err_msg
                        job["message"] = f"导入失败：{err_msg}"
                        job["updated_at"] = finished_at
                        job["finished_at"] = finished_at

        threading.Thread(
            target=_worker,
            name=f"activate-promoter-{job_id[:8]}",
            daemon=True,
        ).start()
        return initial_snapshot

    def get_activate_promoter_job(self, actor: User, job_id: str) -> dict[str, Any]:
        with self._activate_jobs_lock:
            job = self._activate_jobs.get(job_id)
            if not job:
                raise HTTPException(404, "导入进度任务不存在或已过期")
            if actor.role != "admin" and job.get("actor_id") != actor.id:
                raise HTTPException(403, "无权查看其他用户的导入进度任务")
            return copy.deepcopy(job)

    def update_promoter_account(
        self,
        actor: User,
        promoter_account_id: str,
        *,
        remark: str | None = None,
        masked_mobile: str | None = None,
        owner_scope: str | None = None,
        status: str | None = None,
        fields_set: set[str] | None = None,
    ) -> dict[str, Any]:
        fields = fields_set or set()
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            pa = db.get(PromoterAccount, promoter_account_id)
            if not pa:
                raise HTTPException(404, "渠道推广器账号不存在")
            node = db.get(ExecutorNode, pa.node_id)
            if not self._can_manage_promoter(db, actor, pa):
                raise HTTPException(403, "仅管理员或账号所有者可修改该渠道推广器账号")
            if "remark" in fields:
                pa.remark = (remark or "").strip()
            if "masked_mobile" in fields:
                raw_m = (masked_mobile or "").strip()
                if not raw_m:
                    pa.masked_mobile = None
                else:
                    clean_m = mask_mobile_text(raw_m)
                    if not clean_m:
                        raise HTTPException(422, "手机号标识格式不正确，请输入11位手机号或脱敏格式（如 138****5678）")
                    pa.masked_mobile = clean_m
            if "owner_scope" in fields and owner_scope is not None:
                if owner_scope not in ("team_shared", "personal"):
                    raise HTTPException(422, "归属范围仅支持 team_shared 或 personal")
                if actor.role != "admin" and owner_scope == "team_shared":
                    raise HTTPException(403, "仅管理员可设为团队共享渠道推广器")
                pa.owner_scope = owner_scope
                pa.owner_user_id = pa.owner_user_id or pa.activated_by or actor.id
            if "status" in fields and status is not None:
                if status not in ("active", "disabled"):
                    raise HTTPException(422, "状态仅支持 active 或 disabled")
                pa.status = status
                pa.deactivated_at = now() if status == "disabled" else None
            pa.updated_at = now()
            cnt = db.query(PlatformAccount).filter(PlatformAccount.promoter_account_id == pa.id, PlatformAccount.active.is_(True)).count()
            db.commit()
            return _promoter_dict(pa, node, account_count=cnt)

    def offline_promoter_account(self, actor: User, promoter_account_id: str) -> dict[str, Any]:
        """Reverse operation of promoter activation: mark promoter disabled without deleting business accounts."""
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            pa = db.get(PromoterAccount, promoter_account_id)
            if not pa:
                raise HTTPException(404, "渠道推广器账号不存在")
            node = db.get(ExecutorNode, pa.node_id)
            if not self._can_manage_promoter(db, actor, pa):
                raise HTTPException(403, "仅管理员或账号所有者可下线该渠道推广器账号")

            ts = now()
            pa.status = "disabled"
            pa.deactivated_at = pa.deactivated_at or ts
            pa.updated_at = ts

            accs = list(
                db.scalars(
                    select(PlatformAccount).where(
                        PlatformAccount.promoter_account_id == pa.id,
                        PlatformAccount.active.is_(True),
                    )
                )
            )
            acc_ids = [a.id for a in accs]
            paused_attempts = 0
            expired_challenges = 0
            if acc_ids:
                target_ids = [t.id for t in db.scalars(select(PublishTarget).where(PublishTarget.account_id.in_(acc_ids)))]
                if target_ids:
                    for att in db.scalars(
                        select(PublishAttempt).where(
                            PublishAttempt.target_id.in_(target_ids),
                            PublishAttempt.state == "QUEUED",
                        )
                    ):
                        att.state = "WAITING_CLIENT_ONLINE"
                        att.error_class = "PROMOTER_OFFLINE"
                        att.error_message = "所属渠道推广器已下线失效，请重新激活或转移业务账号"
                        att.updated_at = ts
                        t = db.get(PublishTarget, att.target_id)
                        if t:
                            t.status = "WAITING_CLIENT_ONLINE"
                        paused_attempts += 1
                for ch in db.scalars(
                    select(AuthChallenge).where(
                        AuthChallenge.account_id.in_(acc_ids),
                        AuthChallenge.status.in_(("WAITING_SCAN", "WAITING_AUTH", "WAITING_CLIENT_ONLINE")),
                    )
                ):
                    ch.status = "EXPIRED"
                    ch.updated_at = ts
                    expired_challenges += 1

            self._log_action(
                db,
                actor_id=actor.id,
                node_id=pa.node_id,
                account_id=None,
                action_type="offline_promoter_account",
                tool_name="local_promoter_offline",
                arguments={
                    "promoter_account_id": pa.id,
                    "affected_accounts": len(accs),
                    "paused_attempts": paused_attempts,
                    "expired_challenges": expired_challenges,
                },
                res=VcatActionResult(action_id=uid(), ok=True, status="SUCCEEDED", payload={"status": "disabled"}),
                duration_ms=0,
            )
            db.commit()
            return {
                "promoter_account": _promoter_dict(pa, node, account_count=len(accs)),
                "affected_accounts": len(accs),
                "paused_attempts": paused_attempts,
                "expired_challenges": expired_challenges,
            }

    def delete_promoter_account(self, actor: User, promoter_account_id: str, *, confirm: bool = False) -> dict[str, Any]:
        """Physically delete a PromoterAccount while preserving, unlinking, and disabling its PlatformAccounts."""
        if not confirm:
            raise HTTPException(422, "物理删除渠道推广器账号必须显式确认 confirm=true")
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            pa = db.get(PromoterAccount, promoter_account_id)
            if not pa:
                raise HTTPException(404, "渠道推广器账号不存在")
            node = db.get(ExecutorNode, pa.node_id)
            if not self._can_manage_promoter(db, actor, pa):
                raise HTTPException(403, "仅管理员或账号所有者可物理删除该渠道推广器账号")

            ts = now()
            linked_accs = list(db.scalars(select(PlatformAccount).where(PlatformAccount.promoter_account_id == pa.id)))
            disabled_acc_ids: list[str] = []
            for acc in linked_accs:
                acc.promoter_account_id = None
                if acc.active:
                    acc.account_status = "disabled"
                    acc.disabled_at = acc.disabled_at or ts
                    disabled_acc_ids.append(acc.id)
                acc.updated_at = ts

            paused_attempts = 0
            expired_challenges = 0
            if disabled_acc_ids:
                target_ids = [t.id for t in db.scalars(select(PublishTarget).where(PublishTarget.account_id.in_(disabled_acc_ids)))]
                if target_ids:
                    for att in db.scalars(
                        select(PublishAttempt).where(
                            PublishAttempt.target_id.in_(target_ids),
                            PublishAttempt.state == "QUEUED",
                        )
                    ):
                        att.state = "WAITING_CLIENT_ONLINE"
                        att.error_class = "PROMOTER_DELETED"
                        att.error_message = "原所属渠道推广器已物理删除，业务账号已自动标记为下线禁用"
                        att.updated_at = ts
                        t = db.get(PublishTarget, att.target_id)
                        if t:
                            t.status = "WAITING_CLIENT_ONLINE"
                        paused_attempts += 1
                for ch in db.scalars(
                    select(AuthChallenge).where(
                        AuthChallenge.account_id.in_(disabled_acc_ids),
                        AuthChallenge.status.in_(("WAITING_SCAN", "WAITING_AUTH", "WAITING_CLIENT_ONLINE")),
                    )
                ):
                    ch.status = "EXPIRED"
                    ch.updated_at = ts
                    expired_challenges += 1

            label = _promoter_display_label(pa)
            self._log_action(
                db,
                actor_id=actor.id,
                node_id=pa.node_id,
                account_id=None,
                action_type="delete_promoter_account",
                tool_name="local_promoter_delete",
                arguments={
                    "promoter_account_id": pa.id,
                    "display_label": label,
                    "unlinked_accounts": len(linked_accs),
                    "disabled_accounts": len(disabled_acc_ids),
                    "paused_attempts": paused_attempts,
                    "expired_challenges": expired_challenges,
                },
                res=VcatActionResult(action_id=uid(), ok=True, status="SUCCEEDED", payload={"deleted": True}),
                duration_ms=0,
            )
            db.delete(pa)
            db.commit()
            return {
                "ok": True,
                "deleted_promoter_id": promoter_account_id,
                "unlinked_accounts": len(linked_accs),
                "disabled_accounts": len(disabled_acc_ids),
            }

    def sync_promoter_account(self, actor: User, promoter_account_id: str) -> dict[str, Any]:
        relay_bus = getattr(self.app.state, "relay_bus", None)
        with self.Session() as db:
            pa = db.get(PromoterAccount, promoter_account_id)
            if not pa:
                raise HTTPException(404, "渠道推广器账号不存在")
            node = db.get(ExecutorNode, pa.node_id)
            if not self._can_access_promoter(db, actor, pa, write=True):
                raise HTTPException(403, "无权同步该渠道推广器账号")
            if node and node.transport_mode == "direct_http":
                db.connection().exec_driver_sql("BEGIN IMMEDIATE")
                self._refresh_direct_node_identity(db, node)
                db.commit()
                pa = db.get(PromoterAccount, promoter_account_id)
                node = db.get(ExecutorNode, pa.node_id)
            active_poll = bool(relay_bus and node and relay_bus.is_long_polling(node.id))
            rt, reason = _promoter_runtime_status(pa, node, active_poll=active_poll)
            if rt == "switched_away":
                raise HTTPException(409, reason)
            target_node_id = pa.node_id

        node, items, is_complete = self._fetch_all_remote_accounts(actor, node_id=target_node_id)
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            pa = db.get(PromoterAccount, promoter_account_id)
            node = db.get(ExecutorNode, pa.node_id)
            synced, removed_count = self._upsert_platform_accounts(
                db,
                node=node,
                promoter=pa,
                actor=actor,
                items=items,
                default_source="promoter_import",
                mark_missing=is_complete,
            )
            pa.last_synced_at = now()
            pa.updated_at = now()
            db.commit()
        return {"synced": synced, "removed_count": removed_count, "accounts": self.list_accounts(actor, promoter_account_id=promoter_account_id)}

    def list_accounts(
        self,
        actor: User,
        ip_id: str = "",
        include_removed: bool = False,
        promoter_account_id: str = "",
        availability_status: str = "",
        unbound_only: bool = False,
    ) -> list[dict[str, Any]]:
        relay_bus = getattr(self.app.state, "relay_bus", None)
        with self.Session() as db:
            if ip_id:
                require_ip(db, actor, ip_id)
            nodes = {n.id: n for n in db.scalars(select(ExecutorNode))}
            promoters = {p.id: p for p in db.scalars(select(PromoterAccount))}
            stmt = select(PlatformAccount)
            if not include_removed:
                stmt = stmt.where(PlatformAccount.active.is_(True))
            if promoter_account_id:
                stmt = stmt.where(PlatformAccount.promoter_account_id == promoter_account_id)
            if unbound_only:
                stmt = stmt.where(PlatformAccount.ip_id.is_(None))
            rows = list(db.scalars(stmt.order_by(PlatformAccount.updated_at.desc())))
            result = []
            for a in rows:
                if ip_id and a.ip_id != ip_id:
                    continue
                node = nodes.get(a.node_id)
                promoter = promoters.get(a.promoter_account_id) if a.promoter_account_id else None
                if self._can_access_account(db, actor, a, node, promoter):
                    active_poll = bool(relay_bus and node and relay_bus.is_long_polling(node.id))
                    item = _account_dict(a, node, promoter, active_poll=active_poll)
                    if availability_status and item["availability_status"] != availability_status:
                        continue
                    result.append(item)
            return result

    def _schedule_account_error(self, db, actor, account, node, ip_id, platform_code):
        if not account or not account.active:
            return 404, "发布账号已移除或不存在"
        promoter = db.get(PromoterAccount, account.promoter_account_id) if account.promoter_account_id else None
        if not self._can_access_account(db, actor, account, node, promoter, write=True):
            return 403, "没有此平台账号的操作权限"
        if ip_id and account.ip_id and account.ip_id != ip_id:
            return 403, "该账号不可用于当前稿件所属 IP"
        if node and node.node_scope == "client_local" and actor.role != "admin" and node.owner_user_id != actor.id:
            return 403, "只能使用配对到本人的渠道推广器本机节点"
        if account.platform != platform_code:
            return 422, "所选账号与发布平台不一致"
        relay_bus = getattr(self.app.state, "relay_bus", None)
        active_poll = bool(relay_bus and node and relay_bus.is_long_polling(node.id))
        availability, reason = _account_availability(account, promoter, node, active_poll=active_poll)
        if availability != "ready":
            return 409, reason
        return None

    def list_schedule_accounts(self, actor: User, ip_id: str | None, platform: str) -> list[dict[str, Any]]:
        with self.Session() as db:
            if ip_id:
                require_ip(db, actor, ip_id)
            platform_code = PLATFORM_CODE_MAP.get(platform)
            if not platform_code:
                raise HTTPException(422, "不支持的发布平台")
            accounts = db.execute(
                select(PlatformAccount, ExecutorNode)
                .join(ExecutorNode, PlatformAccount.node_id == ExecutorNode.id)
                .where(PlatformAccount.platform == platform_code, PlatformAccount.active.is_(True))
                .order_by(PlatformAccount.nickname, PlatformAccount.vendor_uid, PlatformAccount.id)
            )
            return [
                {"id": account.id, "nickname": account.nickname, "vendor_uid": account.vendor_uid, "node_name": node.name}
                for account, node in accounts
                if not self._schedule_account_error(db, actor, account, node, ip_id, platform_code)
            ]

    def require_schedule_account(self, db, actor: User, account_id: str, ip_id: str | None, platform: str) -> PlatformAccount:
        account = db.get(PlatformAccount, account_id)
        node = db.get(ExecutorNode, account.node_id) if account else None
        error = self._schedule_account_error(db, actor, account, node, ip_id, PLATFORM_CODE_MAP.get(platform))
        if error:
            raise HTTPException(*error)
        return account

    def sync_accounts(self, actor: User, node_id: str | None = None, *, default_source: str = "promoter_import") -> dict[str, Any]:
        if actor.role != "admin":
            node_id = self._owned_operation_node(actor, node_id)
            if not node_id:
                raise HTTPException(403, "请先配对本人渠道推广器节点")
        node, items, is_complete = self._fetch_all_remote_accounts(actor, node_id=node_id)
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            node_row = db.get(ExecutorNode, node.id)
            if node_row.transport_mode == "direct_http":
                self._refresh_direct_node_identity(db, node_row)
            promoter = (
                find_promoter_account(
                    db,
                    provider=node_row.provider or "vcat",
                    external_user_id=node_row.active_promoter_user_id,
                    external_sub_id=node_row.active_promoter_sub_id,
                )
                if node_row.active_promoter_user_id
                else None
            )
            if promoter and not self._can_manage_promoter(db, actor, promoter):
                raise HTTPException(403, "无权同步该渠道推广器账号")
            synced, removed_count = self._upsert_platform_accounts(
                db,
                node=node_row,
                promoter=promoter,
                actor=actor,
                items=items,
                default_source=default_source,
                mark_missing=is_complete,
            )
            if promoter:
                promoter.last_synced_at = now()
                promoter.updated_at = now()
            db.commit()
        return {"synced": synced, "removed_count": removed_count, "accounts": self.list_accounts(actor)}

    def bind_account(self, actor: User, account_id: str, ip_id: str) -> dict[str, Any]:
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            acc = db.get(PlatformAccount, account_id)
            if not acc or not acc.active:
                raise HTTPException(404, "平台账号不存在")
            node = db.get(ExecutorNode, acc.node_id)
            promoter = db.get(PromoterAccount, acc.promoter_account_id) if acc.promoter_account_id else None
            if actor.role not in ("admin", "leader") and not (node and node.node_scope == "client_local" and node.owner_user_id == actor.id):
                raise HTTPException(403, "仅管理员、团队长或本机节点所有者可绑定账号归属")
            if not self._can_access_account(db, actor, acc, node, promoter, write=True):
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
            return _account_dict(acc, node, promoter)

    def unbind_account(self, actor: User, account_id: str) -> dict[str, Any]:
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            acc = db.get(PlatformAccount, account_id)
            if not acc or not acc.active:
                raise HTTPException(404, "平台账号不存在")
            node = db.get(ExecutorNode, acc.node_id)
            promoter = db.get(PromoterAccount, acc.promoter_account_id) if acc.promoter_account_id else None
            if actor.role not in ("admin", "leader") and not (node and node.node_scope == "client_local" and node.owner_user_id == actor.id):
                raise HTTPException(403, "仅管理员、团队长或本机节点所有者可解绑账号归属")
            if not self._can_access_account(db, actor, acc, node, promoter, write=True):
                raise HTTPException(403, "没有此平台账号的操作权限")
            acc.ip_id = None
            acc.team_id = None
            acc.updated_at = now()
            self._log_action(
                db,
                actor_id=actor.id,
                node_id=acc.node_id,
                account_id=acc.id,
                action_type="unbind_account",
                tool_name="local_account_unbind",
                arguments={"account_id": acc.id},
                res=VcatActionResult(action_id=uid(), ok=True, status="SUCCEEDED", payload={"unbound": True}),
                duration_ms=0,
            )
            db.commit()
            return _account_dict(acc, node, promoter)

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
            raise HTTPException(422, "从渠道推广器移除账号必须显式确认 confirm=true")
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            acc = db.get(PlatformAccount, account_id)
            if not acc:
                raise HTTPException(404, "平台账号不存在")
            node = db.get(ExecutorNode, acc.node_id)
            if actor.role != "admin" and not (node and node.node_scope == "client_local" and node.owner_user_id == actor.id):
                raise HTTPException(403, "仅管理员或本机节点所有者可从渠道推广器移除账号")
            if not acc.active:
                raise HTTPException(409, "该账号已从渠道推广器移除")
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
                    a.error_message = "从渠道推广器移除账号时联动取消待发任务"
                    a.updated_at = now()
                    t = db.get(PublishTarget, a.target_id)
                    if t:
                        t.status = "CANCELLED"
            vendor_uid = acc.vendor_uid
            node_id = acc.node_id
            db.commit()

        _, res = self._execute_mcp(
            actor=actor,
            node_id=node_id,
            account_id=account_id,
            action_type="remove_account",
            tool_name="vcat_remove_account",
            arguments={"uid": vendor_uid, "onlyRemoveFromSubUser": False},
            requires_rate_limit=True,
        )
        if not res.ok:
            raise HTTPException(502, res.error_message or "从渠道推广器移除账号失败")

        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            acc = db.get(PlatformAccount, account_id)
            node = db.get(ExecutorNode, acc.node_id)
            promoter = db.get(PromoterAccount, acc.promoter_account_id) if acc.promoter_account_id else None
            acc.active = False
            acc.account_status = "removed"
            acc.removed_at = now()
            acc.login_status = "已从渠道推广器移除"
            acc.ip_id = None
            acc.team_id = None
            acc.updated_at = now()
            db.commit()
            return _account_dict(acc, node, promoter)

    def _can_manage_account(
        self,
        actor: User,
        acc: PlatformAccount,
        node: ExecutorNode | None,
        promoter: PromoterAccount | None,
    ) -> bool:
        if actor.role in ("admin", "leader"):
            return True
        if node and node.node_scope == "client_local" and node.owner_user_id == actor.id:
            return True
        if promoter and promoter.owner_scope == "personal" and promoter.owner_user_id == actor.id:
            return True
        if acc.bound_by == actor.id and (node is None or node.node_scope == "client_local"):
            return True
        return False

    def transfer_account_promoter(
        self,
        actor: User,
        account_id: str,
        promoter_account_id: str | None = None,
    ) -> dict[str, Any]:
        """Reassign or unlink a business account's PromoterAccount (loose binding)."""
        relay_bus = getattr(self.app.state, "relay_bus", None)
        target_pa_id = (promoter_account_id or "").strip() or None
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            acc = db.get(PlatformAccount, account_id)
            if not acc or not acc.active:
                raise HTTPException(404, "平台账号不存在")
            node = db.get(ExecutorNode, acc.node_id)
            cur_pa = db.get(PromoterAccount, acc.promoter_account_id) if acc.promoter_account_id else None
            if not self._can_manage_account(actor, acc, node, cur_pa):
                raise HTTPException(403, "仅管理员、团队长或个人节点所有者可转移业务账号归属")

            new_pa: PromoterAccount | None = None
            new_node: ExecutorNode | None = node
            if target_pa_id is not None:
                new_pa = db.get(PromoterAccount, target_pa_id)
                if not new_pa:
                    raise HTTPException(404, "目标渠道推广器账号不存在")
                if new_pa.status != "active":
                    raise HTTPException(409, "目标渠道推广器已下线失效，请先激活后再转移")
                new_node = db.get(ExecutorNode, new_pa.node_id)
                if not self._can_access_promoter(db, actor, new_pa):
                    raise HTTPException(403, "无权将业务账号转移至该渠道推广器")
                conflict = db.scalar(
                    select(PlatformAccount).where(
                        PlatformAccount.promoter_account_id == new_pa.id,
                        PlatformAccount.vendor_uid == acc.vendor_uid,
                        PlatformAccount.id != acc.id,
                    )
                )
                if conflict:
                    raise HTTPException(409, "目标渠道推广器下已存在相同 UID 的业务账号，无法重复绑定")
                acc.promoter_account_id = new_pa.id
                acc.node_id = new_pa.node_id
            else:
                acc.promoter_account_id = None

            acc.updated_at = now()
            self._log_action(
                db,
                actor_id=actor.id,
                node_id=acc.node_id,
                account_id=acc.id,
                action_type="transfer_account_promoter",
                tool_name="local_account_transfer_promoter",
                arguments={"account_id": acc.id, "from_promoter_id": cur_pa.id if cur_pa else None, "to_promoter_id": target_pa_id},
                res=VcatActionResult(action_id=uid(), ok=True, status="SUCCEEDED", payload={"transferred": True}),
                duration_ms=0,
            )
            db.commit()
            active_poll = bool(relay_bus and new_node and relay_bus.is_long_polling(new_node.id))
            return _account_dict(acc, new_node, new_pa, active_poll=active_poll)

    def set_account_offline(self, actor: User, account_id: str, *, offline: bool) -> dict[str, Any]:
        """Disable (offline) or re-enable (online) a business account locally in acquisition-space."""
        relay_bus = getattr(self.app.state, "relay_bus", None)
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            acc = db.get(PlatformAccount, account_id)
            if not acc or not acc.active:
                raise HTTPException(404, "平台账号不存在")
            node = db.get(ExecutorNode, acc.node_id)
            promoter = db.get(PromoterAccount, acc.promoter_account_id) if acc.promoter_account_id else None
            if not self._can_manage_account(actor, acc, node, promoter):
                raise HTTPException(403, "仅管理员、团队长或个人节点所有者可操作业务账号上下线")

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
            return _account_dict(acc, node, promoter, active_poll=active_poll)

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
            node = db.get(ExecutorNode, acc.node_id)
            promoter = db.get(PromoterAccount, acc.promoter_account_id) if acc.promoter_account_id else None
            if not self._can_manage_account(actor, acc, node, promoter):
                raise HTTPException(403, "仅管理员、团队长或个人节点所有者可逻辑删除业务账号")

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
            return _account_dict(acc, node, None)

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

        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            acc = db.get(PlatformAccount, account_id) if account_id else None
            ch = AuthChallenge(
                id=uid(),
                node_id=node.id,
                account_id=account_id,
                platform=plat_code,
                challenge_type=challenge_type,
                status="WAITING_SCAN",
                vendor_link_id=str(chosen.get("id") or ""),
                encrypted_url=self.app.state.secrets.encrypt(str(chosen["url"])),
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
    ) -> dict[str, Any]:
        with self.Session() as db:
            acc = db.get(PlatformAccount, account_id)
            if not acc or not acc.active:
                raise HTTPException(404, "平台账号不存在")
            node = db.get(ExecutorNode, acc.node_id)
            if not self._can_access_account(db, actor, acc, node, write=True):
                raise HTTPException(403, "没有此账号的访问权限")
            if acc.platform == "GongZhongHao":
                raise HTTPException(422, "公众号暂不支持渠道推广器上号链接，请使用公众号草稿流程")
            plat_cn = PLATFORM_CN_MAP.get(acc.platform, acc.platform_name or acc.platform)
            node_id = acc.node_id
            acc_id = acc.id
        return self.create_login_link_challenge(
            actor,
            plat_cn,
            node_id=node_id,
            sub_type=sub_type,
            account_id=acc_id,
            challenge_type="account_relogin",
        )

    def create_verify_link_challenge(self, actor: User, account_id: str, target_id: str | None = None) -> dict[str, Any]:
        with self.Session() as db:
            acc = db.get(PlatformAccount, account_id)
            if not acc or not acc.active:
                raise HTTPException(404, "平台账号不存在")
            node = db.get(ExecutorNode, acc.node_id)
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
            node_id = acc.node_id

        _, res = self._execute_mcp(
            actor=actor,
            node_id=node_id,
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
                node_id=node_id,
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
            _, res = self._execute_mcp(
                actor=actor,
                node_id=c.node_id,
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
            node = db.get(ExecutorNode, acc.node_id)
            if not self._can_access_account(db, actor, acc, node, write=True):
                raise HTTPException(403, "没有此账号的访问权限")
            if acc.platform != "Channels":
                raise HTTPException(422, f"{acc.platform_name} 暂不支持账号诊断，当前仅视频号支持")
            vendor_uid = acc.vendor_uid
            node_id = acc.node_id

        _, res = self._execute_mcp(
            actor=actor,
            node_id=node_id,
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
            return _account_dict(acc, db.get(ExecutorNode, acc.node_id))

    # ---------- Publish Options, Dispatch & Attempts ----------

    def get_publish_options(self, actor: User, platform: str) -> dict[str, Any]:
        plat_code = PLATFORM_CODE_MAP.get(platform, platform)
        if plat_code == "GongZhongHao":
            return {
                "platform": "GongZhongHao",
                "platformName": "公众号",
                "mcp_supported": False,
                "first_phase_mode": "draft_box_only",
                "fields": [
                    {"name": "title", "description": "文章/草稿标题（最多64字）"},
                    {"name": "content", "description": "正文内容（将推送至公众号草稿箱，状态标记为草稿态）"},
                ],
                "notes": [
                    "当前渠道推广器服务暂不支持公众号发布。",
                    "首期仅推送到公众号草稿箱并标为 DRAFT_PUSHED，由人工在微信公众平台后台群发并回填公开链接。",
                ],
            }
        _, res = self._execute_mcp(
            actor=actor,
            node_id=None,
            account_id=None,
            action_type="get_publish_options",
            tool_name="vcat_get_publish_options",
            arguments={"platform": platform},
            requires_rate_limit=False,
        )
        if not res.ok:
            raise HTTPException(502, res.error_message or "查询平台发布参数失败")
        return {"mcp_supported": True, **(res.payload if isinstance(res.payload, dict) else {"raw": res.payload})}

    def ensure_publish_removable(self, db, *criteria):
        settled = ("PUBLISHED", "CANCELLED", "REJECTED", "MISSED", "RETRYABLE_FAILED", "DRAFT_PUSHED")
        blocking = (
            select(PublishAttempt.id)
            .join(PublishTarget, PublishAttempt.target_id == PublishTarget.id)
            .where(*criteria, PublishAttempt.state.not_in(settled))
        )
        if db.scalar(blocking.limit(1)):
            raise HTTPException(409, "请先在发布任务中取消未执行的任务，或核对平台发布结果")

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
        for src_id in set(p.get("source_ids", [])) | {x["id"] for x in p.get("sources", [])}:
            src = db.get(Record, src_id)
            if not verified_document(src):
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

    def schedule_media(self, db, actor: User, draft: Record) -> dict[str, Record]:
        if package := package_for(db, draft):
            return package_assets(db, self.app, actor, draft, package)
        assets = {}
        candidates = db.scalars(select(Record).where(Record.kind == "assets", Record.ip_id == draft.ip_id)
                                .order_by(Record.created_at.desc(), Record.id.desc()))
        for row in candidates:
            p = row.payload
            if (live_record(row, "assets") and p.get("draft_id") == draft.id
                    and p.get("draft_version") == draft.payload["version"] and can_record(db, actor, row)):
                assets.setdefault(p["type"], row)
        return assets

    def _ensure_account_usable_for_publish(self, db, acc: PlatformAccount) -> None:
        if not acc.active:
            if (acc.account_status or "") == "deleted" or acc.deleted_at:
                raise HTTPException(409, "目标业务账号已逻辑删除，不可执行发布")
            raise HTTPException(409, "目标平台账号已从渠道推广器移除")
        if (acc.account_status or "active") == "disabled":
            raise HTTPException(409, "目标业务账号已下线禁用，请先上线启用或改派账号")
        if acc.promoter_account_id:
            pa_row = db.get(PromoterAccount, acc.promoter_account_id)
            if pa_row and pa_row.status != "active":
                raise HTTPException(409, "目标业务账号所属渠道推广器已下线失效，请先重新激活或转移归属")

    def dispatch_schedule(
        self,
        actor: User,
        schedule_id: str,
        *,
        account_id: str,
        mode: str = "publish",
        content_type: str = "video",
        schedule_owner: str = "server",
        platform_options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            result, created = self.queue_schedule(
                db, actor, db.get(Record, schedule_id), account_id=account_id, mode=mode,
                content_type=content_type, schedule_owner=schedule_owner, platform_options=platform_options,
            )
            db.commit()
        if created and (result["platform"] == "GongZhongHao" or mode == "draft" or schedule_owner == "platform"
                        or result["planned_at_utc"] <= now()):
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
        content_type: str = "video",
        schedule_owner: str = "server",
        platform_options: dict[str, Any] | None = None,
        schedule_mode: str | None = None,
        prepublish_lead_minutes: int | None = None,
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

        acc = db.get(PlatformAccount, account_id)
        if not acc or not acc.active:
            raise HTTPException(404, "目标平台账号不存在")
        node = db.get(ExecutorNode, acc.node_id)
        if not self._can_access_account(db, actor, acc, node, write=True):
            raise HTTPException(403, "没有此平台账号的操作权限")
        self._ensure_account_usable_for_publish(db, acc)
        if acc.ip_id and sched.ip_id and acc.ip_id != sched.ip_id:
            raise HTTPException(403, "平台账号与排期所属 IP 不一致")
        if PLATFORM_CODE_MAP.get(sp.get("platform")) != acc.platform:
            raise HTTPException(422, "平台账号与排期的发布平台不一致")

        draft = db.get(Record, sp["draft_id"])
        if live_record(draft, "drafts"):
            require_record(db, actor, draft)
        err = self._validate_draft_ready(db, draft, int(sp["version"]))
        if err:
            raise HTTPException(409, err)

        asset = db.get(Record, sp.get("asset_id") or "")
        if not live_record(asset, "assets"):
            asset = None
        if asset:
            require_record(db, actor, asset)
        if acc.platform != "GongZhongHao" and (not asset or asset.payload.get("draft_version") != draft.payload["version"]):
            raise HTTPException(409, "排期对应的视频资产缺失或版本不匹配")

        if "cover_asset_id" in sp:
            cover_asset = db.get(Record, sp["cover_asset_id"]) if sp["cover_asset_id"] else None
            if cover_asset:
                require_record(db, actor, cover_asset)
        else:
            cover_asset = self.schedule_media(db, actor, draft).get("cover")

        if acc.platform != "GongZhongHao":
            needed_assets = [a.id for a in (asset, cover_asset) if a]
            self._require_publish_node_available(db, acc, actor=actor, asset_ids=needed_assets)

        planned_utc = datetime.fromisoformat(sp["planned_at"]).astimezone(timezone.utc).isoformat()
        is_wechat = acc.platform == "GongZhongHao"
        if is_wechat:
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
        if resolved_schedule_mode == "auto_publish" and effective_owner == "server" and planned_dt is not None:
            prepublish_at_utc = (planned_dt - timedelta(minutes=lead_minutes)).isoformat()
        elif resolved_schedule_mode == "scheduled_draft":
            prepublish_at_utc = planned_utc

        snapshot = {
            "title": draft.payload.get("title", ""),
            "desc": draft.payload.get("body", "") if is_wechat else video_publish_copy(draft.payload),
            "video_asset_id": asset.id if asset else None,
            "video_hash": asset.payload.get("hash") if asset else None,
            "video_filename": asset.payload.get("filename") if asset else None,
            "cover_asset_id": cover_asset.id if cover_asset else None,
            "cover_hash": cover_asset.payload.get("hash") if cover_asset else None,
            "cover_filename": cover_asset.payload.get("filename") if cover_asset else None,
            "platform_options": platform_options or {},
        }
        snap_hash = _publish_snapshot_hash(snapshot)
        idem_mode = effective_mode if schedule_mode is None else f"{effective_mode}:{resolved_schedule_mode}"
        idem_key = hashlib.sha256(f"{schedule_id}|{acc.id}|{snap_hash}|{idem_mode}".encode()).hexdigest()

        idempotency_keys = [idem_key]
        # Older clients hashed the full script in desc. Honor their original dispatch key.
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
            content_type="wechat_draft" if acc.platform == "GongZhongHao" else content_type,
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
            node_id=acc.node_id,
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
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            att = db.get(PublishAttempt, attempt_id)
            if not att:
                raise HTTPException(404, "执行记录不存在")
            target = db.get(PublishTarget, att.target_id)
            acc = db.get(PlatformAccount, target.account_id)
            node = db.get(ExecutorNode, acc.node_id)
            if actor and not self._can_access_target(db, actor, target, write=True):
                raise HTTPException(403, "无权执行该发布任务")
            if att.state != "QUEUED":
                return _attempt_dict(att, target, acc)

            schedule = db.get(Record, target.schedule_id)
            owner_id = target.created_by or (schedule.owner_id if schedule else None)
            owner = db.get(User, owner_id) if owner_id else None
            draft = db.get(Record, target.draft_id)
            try:
                self._require_live_publish_schedule(db, target)
                if (
                    not owner
                    or not owner.active
                    or not (has_feature(db, owner, 'ops-tasks') or has_feature(db, owner, 'ops-calendar'))
                    or not self._can_access_account(db, owner, acc, node, write=True)
                ):
                    raise HTTPException(403, "提交者的发布账号权限已变更")
                if not live_record(schedule, "schedules"):
                    raise HTTPException(409, "发布排期不存在")
                require_record(db, owner, schedule, write=True)
                if schedule.payload.get("status") in ("cancelled", "needs_review", "unknown", "published"):
                    raise HTTPException(409, "当前排期状态不允许执行")
                if live_record(draft, "drafts"):
                    require_record(db, owner, draft)
                for field in ("video_asset_id", "cover_asset_id"):
                    key = (target.approved_snapshot_json or {}).get(field)
                    if key:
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
                return _attempt_dict(att, target, acc)

            if target.platform == "GongZhongHao":
                wechat_cfg = self._settings(db).get("wechat", {})
                app_id = wechat_cfg.get("app_id", "")
                app_secret = self.app.state.secrets.decrypt(wechat_cfg.get("app_secret_encrypted", ""))
                snap = target.approved_snapshot_json or {}
                cover_path = None
                temp_cover_path = None
                if snap.get("cover_asset_id"):
                    cov_row = db.get(Record, snap["cover_asset_id"])
                    if cov_row and (cov_row.payload or {}).get("storage_mode") == "agent":
                        media_svc = getattr(self.app.state, "media_storage", None)
                        raw_cov = media_svc.fetch_cover_bytes_from_replica(db, cov_row) if media_svc else None
                        if raw_cov:
                            ext = os.path.splitext(cov_row.payload.get("filename") or "cover.png")[1] or ".png"
                            tmp_dir = self.app.state.data_dir / "vcat_staging"
                            tmp_dir.mkdir(parents=True, exist_ok=True)
                            temp_cover_path = tmp_dir / f"wechat_{cov_row.id}{ext}"
                            temp_cover_path.write_bytes(raw_cov)
                            cover_path = temp_cover_path
                    else:
                        cover_path = self.app.state.data_dir / "assets" / snap["cover_asset_id"]
                att.state = "SUBMITTING"
                att.submit_started_at = current_utc
                db.commit()
                try:
                    wres = push_official_account_draft(
                        app_id=app_id,
                        app_secret=app_secret,
                        title=snap.get("title", ""),
                        body=snap.get("desc", ""),
                        cover_path=cover_path,
                    )
                finally:
                    if temp_cover_path and temp_cover_path.is_file():
                        try:
                            temp_cover_path.unlink()
                        except OSError:
                            pass
                with self.Session() as db2:
                    db2.connection().exec_driver_sql("BEGIN IMMEDIATE")
                    a2 = db2.get(PublishAttempt, attempt_id)
                    t2 = db2.get(PublishTarget, a2.target_id)
                    if wres.ok:
                        a2.state = "DRAFT_PUSHED"
                        a2.vendor_draft_id = wres.media_id or f"manual-{a2.id[:8]}"
                        a2.error_message = None if wres.mode == "official_api" else "已登记为公众号草稿待人工后台群发（未配置公众号API密钥）"
                        a2.verification_status = "confirmed_success"
                        a2.verification_detail = (
                            "已推送至公众号草稿箱，待人工后台群发并回填链接"
                            if wres.mode == "official_api"
                            else "已登记为公众号草稿待人工后台群发（未配置公众号API密钥）"
                        )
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
                            detail={"vcat_draft_id": a2.vendor_draft_id, "mode": wres.mode},
                        )
                    else:
                        a2.state = "RETRYABLE_FAILED"
                        a2.error_class = "WECHAT_DRAFT_ERROR"
                        a2.error_message = wres.error_message
                        a2.verification_status = "confirmed_failed"
                        a2.verification_detail = f"公众号草稿推送失败：{wres.error_message}"
                        a2.last_verified_at = now()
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

            # Data-locality-first execution routing: prefer eligible node in E ∩ R that already holds local asset replica
            media_svc = getattr(self.app.state, "media_storage", None)
            snap = target.approved_snapshot_json or {}
            asset_ids_needed = [snap[k] for k in ("video_asset_id", "cover_asset_id") if snap.get(k)]
            exec_node = node
            exec_acc = acc
            if media_svc and asset_ids_needed:
                choice = media_svc.resolve_execution_node_for_assets(
                    db,
                    primary_account=acc,
                    asset_ids=asset_ids_needed,
                    actor=owner,
                )
                if choice.node:
                    exec_node = choice.node
                    exec_acc = choice.account

            # Check node availability before SUBMITTING (background worker fallback -> WAITING_CLIENT_ONLINE)
            is_draft_call = force_prepublish_draft or target.execution_mode == "draft"
            relay_bus = getattr(self.app.state, "relay_bus", None)
            node_unusable = bool(
                exec_node
                and (
                    not bool(getattr(exec_node, "is_activated", False))
                    or not _is_node_mcp_online(exec_node, relay_bus=relay_bus)
                )
            )
            if node_unusable and (actor is None or exec_node.node_scope == "client_local"):
                if not bool(getattr(exec_node, "is_activated", False)):
                    wait_msg = f"执行节点「{exec_node.name}」尚未激活，已挂起等待激活后继续"
                elif not _is_node_agent_online(exec_node, relay_bus=relay_bus):
                    wait_msg = f"执行节点「{exec_node.name}」的 Agent 当前离线，已挂起等待上线后一键继续"
                else:
                    wait_msg = f"执行节点「{exec_node.name}」的 MCP 服务未开启，已挂起等待 MCP 就绪后继续"
                att.state = "WAITING_CLIENT_ONLINE"
                att.error_class = "CLIENT_OFFLINE"
                att.error_message = wait_msg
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
                return _attempt_dict(att, target, acc)

            description = video_publish_copy(draft.payload)
            if snap.get("desc") != description:
                snap = {**snap, "desc": description}
                target.approved_snapshot_json = snap
                target.snapshot_hash = _publish_snapshot_hash(snap)

            media_refs: list[MediaRef] = []
            pre_pushes: list[dict[str, Any]] = []
            missing_sources: list[str] = []
            for field, fallback_name in (("video_asset_id", "video.mp4"), ("cover_asset_id", "cover.png")):
                aid = snap.get(field)
                if not aid:
                    continue
                asset_row = db.get(Record, aid)
                if media_svc and asset_row and exec_node:
                    ref, info = media_svc.build_media_ref_for_node(db, asset=asset_row, target_node=exec_node)
                    if info.get("mode") == "source_offline":
                        missing_sources.extend(info.get("missing_sources") or [])
                    elif info.get("mode") == "needs_pre_push":
                        pre_pushes.append(info["pre_push"])
                    elif ref is not None:
                        media_refs.append(ref)
                else:
                    hash_field = "video_hash" if field == "video_asset_id" else "cover_hash"
                    name_field = "video_filename" if field == "video_asset_id" else "cover_filename"
                    media_refs.append(
                        MediaRef(
                            asset_id=aid,
                            sha256=snap[hash_field],
                            filename=snap.get(name_field) or fallback_name,
                            local_server_path=str(self.app.state.data_dir / "assets" / aid),
                        )
                    )

            if missing_sources:
                src_names = "、".join(sorted(set(missing_sources))) or "未知副本节点"
                att.state = "WAITING_MEDIA_SOURCE_ONLINE"
                att.error_class = "MEDIA_SOURCE_OFFLINE"
                att.error_message = f"该视频存放于节点 [{src_names}]，当前均离线或跨网不可直连，请任一副本节点上线后点击重试"
                att.verification_status = "confirmed_failed"
                att.verification_detail = att.error_message
                target.status = "WAITING_MEDIA_SOURCE_ONLINE"
                target.last_error_stage = "draft" if is_draft_call else "publish"
                _record_publish_event(
                    db,
                    target=target,
                    attempt_id=att.id,
                    event_type="DRAFT_FAILED" if is_draft_call else "PUBLISH_FAILED",
                    status_after="failed",
                    actor=actor_label,
                    created_at=current_utc,
                    detail={"error_class": "MEDIA_SOURCE_OFFLINE", "error_message": att.error_message},
                )
                db.commit()
                return _attempt_dict(att, target, acc)

            exec_node_id = exec_node.id if exec_node else acc.node_id
            exec_acc_id = exec_acc.id if exec_acc else acc.id
            att.node_id = exec_node_id
            att.state = "SUBMITTING"
            att.submit_started_at = current_utc
            att.lease_until = (datetime.now(timezone.utc) + timedelta(minutes=3)).isoformat()
            att.updated_at = current_utc

            args: dict[str, Any] = {
                "uid": exec_acc.vendor_uid,
                "title": snap.get("title", ""),
                "desc": description,
            }
            if snap.get("video_asset_id"):
                args["videoPath"] = f"$ASSET:{snap['video_asset_id']}"
            if snap.get("cover_asset_id"):
                args["cover"] = f"$ASSET:{snap['cover_asset_id']}"
            if snap.get("platform_options"):
                args["platformOptions"] = snap["platform_options"]
            if not is_draft_call and target.schedule_owner == "platform":
                args["scheduleType"] = "timing"
                args["scheduleTime"] = _to_shanghai_schedule(target.planned_at_utc)
            else:
                args["scheduleType"] = "now"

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
                    detail={"schedule_mode": target.schedule_mode or "auto_publish", "node_id": exec_node_id},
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
                    detail={"mode": target.execution_mode, "node_id": exec_node_id},
                )
            attempt_no = att.attempt_no
            db.commit()

        # Execute synchronous Agent->Agent Push pre-staging if target node needed push from NAT source
        if pre_pushes and media_svc:
            push_err = None
            for pp in pre_pushes:
                _, pres = self._execute_mcp(
                    actor=actor,
                    node_id=pp["source_node_id"],
                    account_id=None,
                    action_type="pre_push_replica",
                    tool_name="internal_push_replica",
                    arguments=pp,
                    media_refs=[],
                    requires_rate_limit=False,
                    sync_wait_sec=60.0,
                    timeout_sec=120,
                    action_id=f"prepush-{attempt_id}-{attempt_no}-{pp['asset_id'][:8]}",
                )
                if not pres.ok:
                    push_err = pres.error_message or "跨节点直连同步视频失败"
                    break
            if push_err:
                with self.Session() as db:
                    db.connection().exec_driver_sql("BEGIN IMMEDIATE")
                    att = db.get(PublishAttempt, attempt_id)
                    target = db.get(PublishTarget, att.target_id)
                    acc = db.get(PlatformAccount, target.account_id)
                    att.lease_until = None
                    att.state = "RETRYABLE_FAILED"
                    att.error_class = "MEDIA_PREPUSH_FAILED"
                    att.error_message = push_err
                    att.verification_status = "confirmed_failed"
                    att.verification_detail = push_err
                    target.status = "RETRYABLE_FAILED"
                    att.updated_at = now()
                    db.commit()
                    return _attempt_dict(att, target, acc)
            # Rebuild media_refs now that target node holds local replica!
            with self.Session() as db:
                en = db.get(ExecutorNode, exec_node_id)
                for pp in pre_pushes:
                    arow = db.get(Record, pp["asset_id"])
                    if arow and en:
                        ref, _ = media_svc.build_media_ref_for_node(db, asset=arow, target_node=en)
                        if ref is not None:
                            media_refs.append(ref)

        _, res = self._execute_mcp(
            actor=actor,
            node_id=exec_node_id,
            account_id=exec_acc_id,
            action_type="execute_publish",
            tool_name=tool_name,
            arguments=args,
            media_refs=media_refs,
            requires_rate_limit=True,
            sync_wait_sec=45.0,
            timeout_sec=120,
            action_id=f"attempt-{attempt_id}-{attempt_no}",
        )

        verify_kind: str | None = None
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            att = db.get(PublishAttempt, attempt_id)
            target = db.get(PublishTarget, att.target_id)
            acc = db.get(PlatformAccount, target.account_id)
            node = db.get(ExecutorNode, acc.node_id)
            att.lease_until = None
            att.updated_at = current_utc
            if res.ok:
                payload = res.payload if isinstance(res.payload, dict) else {}
                if tool_name == "vcat_create_draft":
                    draft_id_val = str(payload.get("draftId") or payload.get("id") or "")
                    att.state = "DRAFT_PUSHED"
                    att.vendor_draft_id = draft_id_val
                    att.verification_status = "verifying"
                    att.verification_detail = "草稿已提交渠道推广器，正在回读草稿箱确认..."
                    target.status = "DRAFT_PUSHED"
                    target.vcat_draft_id = draft_id_val
                    target.draft_pushed_at_utc = current_utc
                    target.draft_retry_count = 0
                    target.next_draft_retry_at_utc = None
                    target.last_error_stage = None
                    verify_kind = "draft"
                else:
                    att.vendor_local_id = _extract_remote_local_id(res.payload)
                    att.state = "PLATFORM_SCHEDULED" if target.schedule_owner == "platform" else "PUBLISHING"
                    att.verification_status = "verifying"
                    att.verification_detail = "已提交渠道推广器，正在查询确认平台发布结果..."
                    target.status = att.state
                    verify_kind = "publish"
            elif res.status == "NODE_OFFLINE" and node and node.node_scope == "client_local":
                att.state = "WAITING_CLIENT_ONLINE"
                att.error_class = "NODE_OFFLINE"
                att.error_message = res.error_message
                att.verification_status = "confirmed_failed"
                att.verification_detail = res.error_message
                target.status = att.state
                target.last_error_stage = "draft" if tool_name == "vcat_create_draft" else "publish"
            elif res.status in ("TIMEOUT", "UNKNOWN"):
                att.state = "UNKNOWN"
                att.error_class = res.status
                att.error_message = res.error_message or "提交响应超时，结果未知，请先核对任务列表，禁止直接重发"
                att.verification_status = "verifying"
                att.verification_detail = "提交超时，系统将自动核对渠道推广器任务列表确认结果"
                target.status = "UNKNOWN"
                target.last_error_stage = "draft" if tool_name == "vcat_create_draft" else "publish"
            elif force_prepublish_draft:
                self._apply_draft_retry_or_fail(
                    db,
                    att,
                    target,
                    error_class="NODE_OFFLINE" if res.status == "NODE_OFFLINE" else "DRAFT_REJECTED",
                    error_message=res.error_message or "草稿提交失败",
                    actor_label=actor_label,
                    now_dt=current_dt,
                )
            elif res.status == "NODE_OFFLINE":
                att.state = "RETRYABLE_FAILED"
                att.error_class = "NODE_OFFLINE"
                att.error_message = res.error_message
                att.verification_status = "confirmed_failed"
                att.verification_detail = res.error_message
                target.status = att.state
                target.last_error_stage = "draft" if tool_name == "vcat_create_draft" else "publish"
            else:
                att.state = "REJECTED"
                target.status = "REJECTED"
                target.last_error_stage = "draft" if tool_name == "vcat_create_draft" else "publish"
                att.error_class = "DRAFT_REJECTED" if tool_name == "vcat_create_draft" else "PLATFORM_REJECTED"
                att.error_message = res.error_message or "提交被平台或渠道推广器拒绝"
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
                if ip_id and (not t or t.ip_id != ip_id):
                    continue
                if self._can_access_target(db, actor, t):
                    reason = self._publish_removal_reason(db, t) if t else None
                    out.append({**_attempt_dict(att, t, acc), "removal_reason": reason,
                                "read_only": not self._can_access_target(db, actor, t, write=True)})
            return out

    def get_attempt(self, actor: User, attempt_id: str) -> dict[str, Any]:
        with self.Session() as db:
            att = db.get(PublishAttempt, attempt_id)
            if not att:
                raise HTTPException(404, "任务不存在")
            t = db.get(PublishTarget, att.target_id)
            acc = db.get(PlatformAccount, t.account_id) if t else None
            node = db.get(ExecutorNode, acc.node_id) if acc else None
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
            node = db.get(ExecutorNode, acc.node_id)
            if actor is not None and not self._can_access_account(db, actor, acc, node):
                raise HTTPException(403, "没有此账号的操作权限")
            if target.platform == "GongZhongHao":
                return _attempt_dict(att, target, acc)
            draft_id_str = str(att.vendor_draft_id or "").strip()
            node_id = att.node_id or acc.node_id
            account_id = acc.id

        args: dict[str, Any] = {"draftId": int(draft_id_str)} if draft_id_str.isdigit() else {"page": 1, "pageSize": 50}
        _, res = self._execute_mcp(
            actor=actor,
            node_id=node_id,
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

    def _reconcile_publish_attempt_internal(
        self,
        attempt_id: str,
        *,
        actor: User | None = None,
        raise_on_error: bool = True,
    ) -> dict[str, Any]:
        with self.Session() as db:
            att = db.get(PublishAttempt, attempt_id)
            if not att:
                raise HTTPException(404, "发布任务不存在")
            target = db.get(PublishTarget, att.target_id)
            if actor is not None and not self._can_access_target(db, actor, target, write=True):
                raise HTTPException(403, "没有此发布任务的操作权限")
            acc = db.get(PlatformAccount, target.account_id)
            node = db.get(ExecutorNode, acc.node_id)
            if actor is not None and not self._can_access_account(db, actor, acc, node):
                raise HTTPException(403, "没有此账号的操作权限")
            if (att.state == "DRAFT_PUSHED" or target.execution_mode == "draft") and att.vendor_draft_id and not att.vendor_local_id:
                is_draft_only = True
            else:
                is_draft_only = False
            vendor_uid = acc.vendor_uid
            node_id = att.node_id or acc.node_id
            account_id = acc.id

        if is_draft_only:
            return self._verify_draft_attempt(attempt_id, actor=actor, raise_on_error=raise_on_error)

        _, res = self._execute_mcp(
            actor=actor,
            node_id=node_id,
            account_id=account_id,
            action_type="reconcile_publish",
            tool_name="vcat_list_publish_tasks",
            arguments={"uid": vendor_uid, "page": 1, "pageSize": 50},
            requires_rate_limit=False,
        )
        if not res.ok or not isinstance(res.payload, dict):
            if raise_on_error:
                raise HTTPException(502, res.error_message or "查询渠道推广器发布任务列表失败")
            with self.Session() as db:
                db.connection().exec_driver_sql("BEGIN IMMEDIATE")
                att = db.get(PublishAttempt, attempt_id)
                target = db.get(PublishTarget, att.target_id)
                acc = db.get(PlatformAccount, target.account_id)
                att.verification_status = "unverified"
                att.last_verified_at = now()
                att.verify_attempts = (att.verify_attempts or 0) + 1
                att.verification_detail = f"暂无法连接执行节点核对状态：{res.error_message or '网络异常'}"
                att.updated_at = now()
                db.commit()
                return _attempt_dict(att, target, acc)

        tasks = res.payload.get("list") or res.payload.get("tasks") or res.payload.get("items") or []
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            att = db.get(PublishAttempt, attempt_id)
            target = db.get(PublishTarget, att.target_id)
            acc = db.get(PlatformAccount, target.account_id)
            prev_state = att.state
            matched = _match_remote_publish_task(tasks if isinstance(tasks, list) else [], att, target)
            if matched:
                _apply_remote_publish_task(att, target, matched)
                actor_label = (actor.username or actor.id) if actor else "system:publish-service"
                if prev_state != "PUBLISHED" and att.state == "PUBLISHED":
                    pub_ts = now()
                    target.published_at_utc = target.published_at_utc or pub_ts
                    target.last_error_stage = None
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
            else:
                att.last_verified_at = now()
                att.verify_attempts = (att.verify_attempts or 0) + 1
                if att.state in ("PUBLISHING", "ACCEPTED") and att.verify_attempts <= 3:
                    att.verification_status = "verifying"
                else:
                    att.verification_status = "unverified"
                att.verification_detail = "暂未在渠道推广器发布任务列表中查到该任务，请稍后再次核对"
            att.updated_at = now()
            db.commit()
            return _attempt_dict(att, target, acc)

    def reconcile_attempt(self, actor: User, attempt_id: str) -> dict[str, Any]:
        return self._reconcile_publish_attempt_internal(attempt_id, actor=actor, raise_on_error=True)

    def reconcile_active_attempts(
        self,
        actor: User | None = None,
        *,
        ip_id: str = "",
        min_interval_sec: float = 2.0,
        limit: int = 5,
    ) -> dict[str, Any]:
        with self.Session() as db:
            if actor is not None and ip_id:
                require_ip(db, actor, ip_id)
            targets = {t.id: t for t in db.scalars(select(PublishTarget))}
            accounts = {a.id: a for a in db.scalars(select(PlatformAccount))}
            nodes = {n.id: n for n in db.scalars(select(ExecutorNode))}
            candidates = list(
                db.scalars(
                    select(PublishAttempt)
                    .where(
                        PublishAttempt.state.in_(
                            ("ACCEPTED", "PUBLISHING", "REVIEWING", "UNKNOWN", "PLATFORM_SCHEDULED")
                        )
                    )
                    .order_by(PublishAttempt.updated_at.asc())
                )
            )
            now_dt = datetime.now(timezone.utc)
            picked_ids: list[str] = []
            for att in candidates:
                t = targets.get(att.target_id)
                if not t or t.platform == "GongZhongHao":
                    continue
                if att.state == "PLATFORM_SCHEDULED" and (att.verification_status or "pending") not in ("pending", "verifying"):
                    continue
                anchor_dt = _parse_iso(att.submit_started_at) or _parse_iso(att.created_at)
                age_sec = (now_dt - anchor_dt).total_seconds() if anchor_dt else 0.0
                if (att.verify_attempts or 0) >= 120 and age_sec > 86400:
                    continue
                if actor is not None and ip_id and t.ip_id != ip_id:
                    continue
                if actor is not None and not self._can_access_target(db, actor, t, write=True):
                    continue
                last_dt = _parse_iso(att.last_verified_at)
                if last_dt is not None:
                    attempts_cnt = att.verify_attempts or 0
                    if actor is not None:
                        if attempts_cnt >= 100:
                            wait_sec = max(min_interval_sec, 30.0)
                        elif attempts_cnt >= 30:
                            wait_sec = max(min_interval_sec, 10.0)
                        else:
                            wait_sec = min_interval_sec
                    else:
                        wait_sec = min(30.0, max(min_interval_sec, 3.0 * (attempts_cnt + 1)))
                    if (now_dt - last_dt).total_seconds() < wait_sec:
                        continue
                picked_ids.append(att.id)
                if len(picked_ids) >= limit:
                    break

        reconciled = 0
        for att_id in picked_ids:
            try:
                self._reconcile_publish_attempt_internal(att_id, actor=actor, raise_on_error=False)
                reconciled += 1
            except Exception:
                pass
        return {
            "reconciled": reconciled,
            "items": self.list_attempts(actor, ip_id=ip_id) if actor is not None else [],
        }

    def republish_attempt(
        self,
        actor: User,
        attempt_id: str,
        *,
        mode: str | None = None,
        schedule_owner: str | None = None,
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
            node = db.get(ExecutorNode, acc.node_id)
            if not self._can_access_account(db, actor, acc, node):
                raise HTTPException(403, "没有此账号的操作权限")
            self._require_live_publish_schedule(db, target)
            self._ensure_account_usable_for_publish(db, acc)
            if src.state not in ("REJECTED", "RETRYABLE_FAILED", "WAITING_CLIENT_ONLINE", "WAITING_MEDIA_SOURCE_ONLINE", "MISSED", "CANCELLED"):
                raise HTTPException(409, f"当前状态 {src.state} 不允许再次发布（结果未知请先核对状态）")
            old_snap_check = target.approved_snapshot_json or {}
            needed_check = [old_snap_check[k] for k in ("video_asset_id", "cover_asset_id") if old_snap_check.get(k)]
            self._require_publish_node_available(db, acc, actor=actor, target_node_id=src.node_id or acc.node_id, asset_ids=needed_check)

            draft = db.get(Record, target.draft_id)
            if not draft or draft.kind != "drafts":
                raise HTTPException(404, "关联稿件不存在")
            cur_ver = int(draft.payload["version"])
            err = self._validate_draft_ready(db, draft, cur_ver)
            if err:
                raise HTTPException(409, err)

            old_snap = target.approved_snapshot_json or {}
            video_asset: Record | None = None
            cover_asset: Record | None = None
            if target.platform != "GongZhongHao":
                assets = self.schedule_media(db, actor, draft)
                packaged = package_for(db, draft) is not None
                video_asset = assets.get("video")
                if not video_asset and not packaged and old_snap.get("video_asset_id"):
                    cand = db.get(Record, old_snap["video_asset_id"])
                    media_svc = getattr(self.app.state, "media_storage", None)
                    has_file = (
                        media_svc.has_available_asset_file(db, cand)
                        if media_svc
                        else (cand is not None and (self.app.state.data_dir / "assets" / cand.id).is_file())
                    )
                    if (
                        live_record(cand, "assets")
                        and cand.payload.get("type") == "video"
                        and has_file
                    ):
                        video_asset = cand
                if not video_asset:
                    raise HTTPException(409, "未找到可用视频资产，请先前往「待发布任务」上传视频")

                cover_asset = assets.get("cover")
                if not cover_asset and not packaged and old_snap.get("cover_asset_id"):
                    cand_cov = db.get(Record, old_snap["cover_asset_id"])
                    media_svc = getattr(self.app.state, "media_storage", None)
                    has_cov_file = (
                        media_svc.has_available_asset_file(db, cand_cov)
                        if media_svc
                        else (cand_cov is not None and (self.app.state.data_dir / "assets" / cand_cov.id).is_file())
                    )
                    if (
                        live_record(cand_cov, "assets")
                        and cand_cov.payload.get("type") == "cover"
                        and has_cov_file
                    ):
                        cover_asset = cand_cov

            next_mode = "draft" if target.platform == "GongZhongHao" else (mode or target.execution_mode)
            next_owner = schedule_owner or target.schedule_owner
            planned_utc = target.planned_at_utc
            if next_owner == "server" and planned_utc < now():
                planned_utc = now()
            self._check_daily_limit(db, acc.id, planned_utc, exclude_attempt_id=src.id)

            fresh_snapshot = {
                "title": draft.payload.get("title", ""),
                "desc": draft.payload.get("body", "") if target.platform == "GongZhongHao" else video_publish_copy(draft.payload),
                "video_asset_id": video_asset.id if video_asset else None,
                "video_hash": video_asset.payload.get("hash") if video_asset else None,
                "video_filename": video_asset.payload.get("filename") if video_asset else None,
                "cover_asset_id": cover_asset.id if cover_asset else None,
                "cover_hash": cover_asset.payload.get("hash") if cover_asset else None,
                "cover_filename": cover_asset.payload.get("filename") if cover_asset else None,
                "platform_options": old_snap.get("platform_options") or {},
            }
            fresh_hash = _publish_snapshot_hash(fresh_snapshot)

            target.draft_version = cur_ver
            target.approved_snapshot_json = fresh_snapshot
            target.snapshot_hash = fresh_hash
            target.execution_mode = next_mode
            target.schedule_owner = next_owner
            target.planned_at_utc = planned_utc
            target.status = "QUEUED"
            target.updated_at = now()

            sched = db.get(Record, target.schedule_id)
            if sched and sched.kind == "schedules":
                sp = dict(sched.payload or {})
                changed = (
                    sp.get("status") == "needs_review"
                    or sp.get("version") != cur_ver
                    or sp.get("title") != draft.payload.get("title", "")
                    or (video_asset and sp.get("asset_id") != video_asset.id)
                )
                if changed:
                    if sp.get("status") == "needs_review":
                        sp["status"] = "planned"
                    sp["version"] = cur_ver
                    sp["title"] = draft.payload.get("title", "")
                    if video_asset:
                        sp["asset_id"] = video_asset.id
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
                node_id=acc.node_id,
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
            node = db.get(ExecutorNode, acc.node_id)
            if not self._can_access_account(db, actor, acc, node):
                raise HTTPException(403, "没有此账号的操作权限")
            self._require_live_publish_schedule(db, target)
            if att.state in ("QUEUED", "WAITING_CLIENT_ONLINE", "WAITING_MEDIA_SOURCE_ONLINE", "RETRYABLE_FAILED", "MISSED", "DRAFT_PUSHED"):
                att.state = "CANCELLED"
                target.status = "CANCELLED"
                att.updated_at = now()
                db.commit()
                return _attempt_dict(att, target, acc)
            if att.state == "PUBLISHED":
                raise HTTPException(409, "已发表作品不能通过取消任务撤回")
            if not att.vendor_local_id:
                raise HTTPException(409, "未知远端任务ID，请先核对任务状态")
            local_id = att.vendor_local_id
            node_id = att.node_id or acc.node_id
            account_id = acc.id
            db.commit()

        _, res = self._execute_mcp(
            actor=actor,
            node_id=node_id,
            account_id=account_id,
            action_type="cancel_publish",
            tool_name="vcat_cancel_publish_task",
            arguments={"localId": local_id},
            requires_rate_limit=True,
        )
        if not res.ok:
            raise HTTPException(502, res.error_message or "取消远端任务失败")
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            att = db.get(PublishAttempt, attempt_id)
            target = db.get(PublishTarget, att.target_id)
            att.state = "CANCELLED"
            target.status = "CANCELLED"
            att.updated_at = now()
            db.commit()
            return _attempt_dict(att, target, db.get(PlatformAccount, target.account_id))

    def retry_attempt(self, actor: User, attempt_id: str) -> dict[str, Any]:
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            att = db.get(PublishAttempt, attempt_id)
            if not att:
                raise HTTPException(404, "发布任务不存在")
            target = db.get(PublishTarget, att.target_id)
            if actor is not None and not self._can_access_target(db, actor, target, write=True):
                raise HTTPException(403, "没有此发布任务的操作权限")
            acc = db.get(PlatformAccount, target.account_id)
            node = db.get(ExecutorNode, acc.node_id)
            if not self._can_access_account(db, actor, acc, node):
                raise HTTPException(403, "没有此账号的操作权限")
            self._require_live_publish_schedule(db, target)
            if att.state not in ("RETRYABLE_FAILED", "WAITING_CLIENT_ONLINE", "WAITING_MEDIA_SOURCE_ONLINE"):
                raise HTTPException(409, f"状态 {att.state} 禁止重试（结果未知或已提交任务须先核对）")
            snap_retry = target.approved_snapshot_json or {}
            needed_retry = [snap_retry[k] for k in ("video_asset_id", "cover_asset_id") if snap_retry.get(k)]
            self._require_publish_node_available(db, acc, actor=actor, target_node_id=att.node_id or acc.node_id, asset_ids=needed_retry)
            att.attempt_no += 1
            att.state = "QUEUED"
            att.error_class = None
            att.error_message = None
            att.updated_at = now()
            db.commit()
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
            node = db.get(ExecutorNode, acc.node_id)
            if not self._can_access_account(db, actor, acc, node):
                raise HTTPException(403, "没有此账号的操作权限")
            self._require_live_publish_schedule(db, target)
            if att.state != "DRAFT_PUSHED":
                raise HTTPException(409, "仅草稿态记录可确认群发")
            att.state = "PUBLISHED"
            att.evidence_url = evidence_url.strip()
            pub_ts = now()
            target.status = "PUBLISHED"
            target.published_at_utc = target.published_at_utc or pub_ts
            target.last_error_stage = None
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

        actor_label = (actor.username or actor.id) if actor else "system:publish-service"
        current_dt = now_dt or datetime.now(timezone.utc)
        current_utc = current_dt.isoformat()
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
            node = db.get(ExecutorNode, acc.node_id)
            schedule = db.get(Record, target.schedule_id)
            owner = actor
            if owner is None:
                owner_id = target.created_by or (schedule.owner_id if schedule else None)
                owner = db.get(User, owner_id) if owner_id else None
            if not owner or not owner.active or not self._can_access_account(db, owner, acc, node, write=actor is None):
                raise HTTPException(403, "没有此账号的操作权限")
            self._require_live_publish_schedule(db, target)
            self._ensure_account_usable_for_publish(db, acc)
            if target.platform == "GongZhongHao":
                raise HTTPException(422, "公众号不支持经渠道推广器转正式群发，请在微信公众平台后台群发后登记公开链接")
            if actor is not None:
                self._require_publish_node_available(db, acc, actor=actor, target_node_id=src.node_id or acc.node_id)
            draft_ref = str(src.vendor_draft_id or target.vcat_draft_id or "").strip()
            if src.state != "DRAFT_PUSHED" or not draft_ref:
                raise HTTPException(409, "仅带有远端草稿 ID 的草稿态记录可转正式发布")
            existing_promo = db.scalar(select(PublishAttempt).where(PublishAttempt.idempotency_key == promo_key))
            if existing_promo:
                raise HTTPException(409, "该草稿已发起过转正式发布，请在任务列表查看或核对结果")

            draft = db.get(Record, target.draft_id)
            err = self._validate_draft_ready(db, draft, target.draft_version)
            if err:
                raise HTTPException(409, err)
            if (target.approved_snapshot_json or {}).get("desc", "") != video_publish_copy(draft.payload):
                raise HTTPException(409, "渠道推广器旧草稿的描述与当前简述不一致，请取消旧排期，重新排期并推送草稿")

            planned_utc = target.planned_at_utc
            if planned_at:
                planned_utc = datetime.fromisoformat(planned_at).astimezone(timezone.utc).isoformat()
            self._check_daily_limit(db, acc.id, planned_utc, exclude_attempt_id=attempt_id)

            max_no = max((a.attempt_no for a in db.scalars(select(PublishAttempt).where(PublishAttempt.target_id == target.id))), default=1)
            promo_id = uid()
            promo_no = max_no + 1
            batch_name = f"acq-draft-{promo_id[:8]}-{promo_no}"
            exec_node_id = src.node_id or acc.node_id
            promo = PublishAttempt(
                id=promo_id,
                target_id=target.id,
                attempt_no=promo_no,
                idempotency_key=promo_key,
                state="SUBMITTING",
                node_id=exec_node_id,
                vendor_draft_id=draft_ref,
                vendor_batch_name=batch_name,
                verification_status="verifying",
                submit_started_at=current_utc,
                lease_until=(datetime.now(timezone.utc) + timedelta(minutes=3)).isoformat(),
            )
            target.execution_mode = "publish"
            target.schedule_owner = schedule_owner
            target.planned_at_utc = planned_utc
            target.status = "SUBMITTING"
            target.last_error_stage = None
            db.add(promo)
            _record_publish_event(
                db,
                target=target,
                attempt_id=promo_id,
                event_type="PUBLISH_STARTED",
                status_after="pending",
                actor=actor_label,
                created_at=current_utc,
                detail={"draft_id": draft_ref, "batch_name": batch_name},
            )
            db.commit()
            draft_id_arg: Any = int(draft_ref) if draft_ref.isdigit() else draft_ref
            args: dict[str, Any] = {
                "draftId": draft_id_arg,
                "uid": acc.vendor_uid,
                "batchName": batch_name,
                "start": True,
            }
            if platform_options:
                args["platformOptions"] = platform_options
            node_id = exec_node_id
            acc_id = acc.id

        _, res = self._execute_mcp(
            actor=actor,
            node_id=node_id,
            account_id=acc_id,
            action_type="publish_draft",
            tool_name="vcat_publish_draft",
            arguments=args,
            requires_rate_limit=True,
            sync_wait_sec=45.0,
            timeout_sec=120,
            action_id=f"attempt-{promo_id}",
        )

        should_verify = False
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            promo = db.get(PublishAttempt, promo_id)
            target = db.get(PublishTarget, promo.target_id)
            acc = db.get(PlatformAccount, target.account_id)
            node = db.get(ExecutorNode, acc.node_id)
            promo.lease_until = None
            promo.updated_at = current_utc
            if res.ok:
                promo.vendor_local_id = _extract_remote_local_id(res.payload)
                promo.state = "PLATFORM_SCHEDULED" if schedule_owner == "platform" else "PUBLISHING"
                promo.verification_status = "verifying"
                promo.verification_detail = "草稿已转为发布任务，正在查询确认平台结果..."
                target.status = promo.state
                should_verify = True
            elif res.status == "NODE_OFFLINE":
                promo.state = "WAITING_CLIENT_ONLINE" if (node and node.node_scope == "client_local") else "RETRYABLE_FAILED"
                promo.error_class = "NODE_OFFLINE"
                promo.error_message = res.error_message
                promo.verification_status = "confirmed_failed"
                promo.verification_detail = res.error_message
                target.status = promo.state
                target.last_error_stage = "publish"
                _record_publish_event(
                    db,
                    target=target,
                    attempt_id=promo.id,
                    event_type="PUBLISH_FAILED",
                    status_after="failed",
                    actor=actor_label,
                    created_at=current_utc,
                    detail={"error_class": "NODE_OFFLINE", "error_message": res.error_message},
                )
            elif res.status in ("TIMEOUT", "UNKNOWN"):
                promo.state = "UNKNOWN"
                promo.error_class = res.status
                promo.error_message = res.error_message or "草稿转正式发布状态未知，请核对任务列表"
                promo.verification_status = "verifying"
                promo.verification_detail = "草稿转正式发布超时，系统将自动核对渠道推广器任务列表确认结果"
                target.status = "UNKNOWN"
                target.last_error_stage = "publish"
            else:
                promo.state = "REJECTED"
                target.status = "REJECTED"
                target.last_error_stage = "publish"
                promo.error_class = "PLATFORM_REJECTED"
                promo.error_message = res.error_message or "草稿发布被拒绝"
                promo.verification_status = "confirmed_failed"
                promo.last_verified_at = current_utc
                promo.verification_detail = f"草稿发布失败：{promo.error_message}"
                _record_publish_event(
                    db,
                    target=target,
                    attempt_id=promo.id,
                    event_type="PUBLISH_FAILED",
                    status_after="failed",
                    actor=actor_label,
                    created_at=current_utc,
                    detail={"error_class": promo.error_class, "error_message": promo.error_message},
                )
            db.commit()
            result_dict = _attempt_dict(promo, target, acc)

        if should_verify:
            return self._reconcile_publish_attempt_internal(promo_id, actor=actor, raise_on_error=False)
        return result_dict

    # ---------- Posts, Stats, Comments, Messages, Monitors ----------

    def refresh_account_stats(self, actor: User, account_id: str) -> dict[str, Any]:
        with self.Session() as db:
            acc = db.get(PlatformAccount, account_id)
            if not acc:
                raise HTTPException(404, "账号不存在")
            node = db.get(ExecutorNode, acc.node_id)
            if not self._can_access_account(db, actor, acc, node, write=True):
                raise HTTPException(403, "无权刷新该账号")
            vendor_uid, node_id, ip_id = acc.vendor_uid, acc.node_id, acc.ip_id

        _, ref_res = self._execute_mcp(
            actor=actor,
            node_id=node_id,
            account_id=account_id,
            action_type="refresh_account_stats",
            tool_name="vcat_refresh_account_stats",
            arguments={"uids": [vendor_uid]},
            requires_rate_limit=True,
        )
        if not ref_res.ok:
            raise HTTPException(502, ref_res.error_message or "刷新账号统计失败")

        _, get_res = self._execute_mcp(
            actor=actor,
            node_id=node_id,
            account_id=account_id,
            action_type="get_account_stats",
            tool_name="vcat_get_account_stats",
            arguments={"uid": vendor_uid},
            requires_rate_limit=False,
        )
        if not get_res.ok or not isinstance(get_res.payload, dict):
            raise HTTPException(502, get_res.error_message or "读取账号统计失败")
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
            node = db.get(ExecutorNode, acc.node_id)
            if not self._can_access_account(db, actor, acc, node, write=True):
                raise HTTPException(403, "无权同步该账号作品")
            vendor_uid, node_id, ip_id = acc.vendor_uid, acc.node_id, acc.ip_id

        _, start_res = self._execute_mcp(
            actor=actor,
            node_id=node_id,
            account_id=account_id,
            action_type="start_post_sync",
            tool_name="vcat_start_post_sync",
            arguments={"uids": [vendor_uid], "postRangeType": "latest", "limit": 20, "daily": True, "maxRun": 1, "errorNotice": False},
            requires_rate_limit=True,
        )
        if not start_res.ok:
            raise HTTPException(502, start_res.error_message or "启动作品同步失败")

        for _ in range(8):
            _, st_res = self._execute_mcp(
                actor=actor,
                node_id=node_id,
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
            node_id=node_id,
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
        with self.Session() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            today = business_today()
            for p in items:
                if not isinstance(p, dict) or not p.get("postId"):
                    continue
                plat = str(p.get("platform") or acc.platform)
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
                if self._can_access_post(db, actor, p, acc, nodes.get(acc.node_id) if acc else None):
                    s = snaps.get(p.id)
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
            node = db.get(ExecutorNode, acc.node_id)
            if not self._can_access_account(db, actor, acc, node, write=write):
                raise HTTPException(403, "没有此账号的操作权限")
            return acc, node

    def list_comments(self, actor: User, account_id: str | None = None) -> dict[str, Any]:
        with self.Session() as db:
            allow_write = bool(self._settings(db).get("executor", {}).get("allow_interaction_write", False))
        accs = self.list_accounts(actor)
        if account_id:
            accs = [a for a in accs if a["id"] == account_id]
        if not accs:
            return {"list": [], "total": 0, "allow_interaction_write": allow_write}
        uid_to_acc = {a["vendor_uid"]: a["id"] for a in accs}
        by_node: dict[str, list[str]] = {}
        for a in accs:
            by_node.setdefault(a["node_id"], []).append(a["vendor_uid"])
        items: list[dict[str, Any]] = []
        for nid, uids in by_node.items():
            _, res = self._execute_mcp(
                actor=actor,
                node_id=nid,
                account_id=account_id,
                action_type="list_comments",
                tool_name="vcat_list_comments",
                arguments={"uids": uids[:20], "page": 1, "pageSize": 30},
                requires_rate_limit=False,
            )
            if res.ok and isinstance(res.payload, dict):
                for raw in res.payload.get("list") or []:
                    if isinstance(raw, dict):
                        v_uid = str(raw.get("uid") or raw.get("accountUid") or "")
                        local_id = uid_to_acc.get(v_uid) if v_uid else None
                        if not v_uid and len(uids) == 1:
                            local_id = uid_to_acc[uids[0]]
                        if local_id and (not v_uid or v_uid in uids):
                            items.append({**raw, "account_id": local_id})
        return {"list": items, "total": len(items), "allow_interaction_write": allow_write}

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
            raise HTTPException(502, res.error_message or "获取评论概况失败")
        return res.payload if isinstance(res.payload, dict) else {"raw": res.payload}

    def list_message_sessions(self, actor: User, account_id: str | None = None) -> dict[str, Any]:
        with self.Session() as db:
            allow_write = bool(self._settings(db).get("executor", {}).get("allow_interaction_write", False))
        accs = self.list_accounts(actor)
        if account_id:
            accs = [a for a in accs if a["id"] == account_id]
        if not accs:
            return {"list": [], "total": 0, "allow_interaction_write": allow_write}
        uid_to_acc = {a["vendor_uid"]: a["id"] for a in accs}
        by_node: dict[str, list[str]] = {}
        for a in accs:
            by_node.setdefault(a["node_id"], []).append(a["vendor_uid"])
        items: list[dict[str, Any]] = []
        for nid, uids in by_node.items():
            _, res = self._execute_mcp(
                actor=actor,
                node_id=nid,
                account_id=account_id,
                action_type="list_message_sessions",
                tool_name="vcat_list_message_sessions",
                arguments={"uids": uids[:20], "page": 1, "pageSize": 30},
                requires_rate_limit=False,
            )
            if res.ok and isinstance(res.payload, dict):
                for raw in res.payload.get("list") or []:
                    if isinstance(raw, dict):
                        v_uid = str(raw.get("uid") or raw.get("accountUid") or "")
                        local_id = uid_to_acc.get(v_uid) if v_uid else None
                        if not v_uid and len(uids) == 1:
                            local_id = uid_to_acc[uids[0]]
                        if local_id and (not v_uid or v_uid in uids):
                            items.append({**raw, "account_id": local_id})
        return {"list": items, "total": len(items), "allow_interaction_write": allow_write}

    def get_session_messages(self, actor: User, session_id: str, account_id: str, refresh: bool = False) -> dict[str, Any]:
        acc, _ = self._resolve_accessible_account(actor, account_id, write=refresh)
        _, res = self._execute_mcp(
            actor=actor,
            node_id=acc.node_id,
            account_id=acc.id,
            action_type="get_session_messages",
            tool_name="vcat_get_session_messages",
            arguments={"sessionId": session_id, "uid": acc.vendor_uid, "limit": 50, "refresh": refresh},
            requires_rate_limit=False,
        )
        if not res.ok:
            raise HTTPException(502, res.error_message or "获取私信聊天记录失败")
        return res.payload if isinstance(res.payload, dict) else {"list": []}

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
        if requirement:
            args["requirement"] = requirement
        _, res = self._execute_mcp(
            actor=actor,
            node_id=acc.node_id,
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
        _, res = self._execute_mcp(
            actor=actor,
            node_id=acc.node_id,
            account_id=acc.id,
            action_type="reply_comment",
            tool_name="vcat_reply_comment",
            arguments={"commentId": comment_id, "content": content.strip(), "uid": acc.vendor_uid},
            requires_rate_limit=True,
        )
        if not res.ok:
            raise HTTPException(502, res.error_message or "回复评论失败")
        return res.payload if isinstance(res.payload, dict) else {"ok": True}

    def like_comment(self, actor: User, comment_id: str, account_id: str, cancel: bool = False) -> dict[str, Any]:
        with self.Session() as db:
            self._require_interaction_write(db)
        acc, _ = self._resolve_accessible_account(actor, account_id, write=True)
        _, res = self._execute_mcp(
            actor=actor,
            node_id=acc.node_id,
            account_id=acc.id,
            action_type="like_comment",
            tool_name="vcat_like_comment",
            arguments={"commentId": comment_id, "uid": acc.vendor_uid, "cancel": cancel},
            requires_rate_limit=True,
        )
        if not res.ok:
            raise HTTPException(502, res.error_message or "评论点赞失败")
        return res.payload if isinstance(res.payload, dict) else {"ok": True}

    def top_comment(self, actor: User, comment_id: str, account_id: str) -> dict[str, Any]:
        with self.Session() as db:
            self._require_interaction_write(db)
        acc, _ = self._resolve_accessible_account(actor, account_id, write=True)
        _, res = self._execute_mcp(
            actor=actor,
            node_id=acc.node_id,
            account_id=acc.id,
            action_type="top_comment",
            tool_name="vcat_set_top_comment",
            arguments={"commentId": comment_id, "uid": acc.vendor_uid},
            requires_rate_limit=True,
        )
        if not res.ok:
            raise HTTPException(502, res.error_message or "评论置顶失败")
        return res.payload if isinstance(res.payload, dict) else {"ok": True}

    def send_session_message(self, actor: User, session_id: str, account_id: str, text: str) -> dict[str, Any]:
        with self.Session() as db:
            self._require_interaction_write(db)
        acc, _ = self._resolve_accessible_account(actor, account_id, write=True)
        _, res = self._execute_mcp(
            actor=actor,
            node_id=acc.node_id,
            account_id=acc.id,
            action_type="send_message",
            tool_name="vcat_send_message",
            arguments={"sessionId": session_id, "text": text.strip(), "uid": acc.vendor_uid},
            requires_rate_limit=True,
        )
        if not res.ok:
            raise HTTPException(502, res.error_message or "发送私信失败")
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
            target_node = target_node or acc.node_id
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
        accs = self.list_accounts(actor)
        if account_id:
            accs = [a for a in accs if a["id"] == account_id]
        if not accs:
            return {"list": [], "total": 0}
        uid_to_acc = {a["vendor_uid"]: a["id"] for a in accs}
        by_node: dict[str, list[str]] = {}
        for a in accs:
            by_node.setdefault(a["node_id"], []).append(a["vendor_uid"])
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
        return {"list": items, "total": len(items)}

    def hide_punish_post(self, actor: User, account_id: str, export_id: str, confirm: bool = False) -> dict[str, Any]:
        if not confirm:
            raise HTTPException(422, "隐藏异常作品必须二次确认 confirm=true")
        acc, _ = self._resolve_accessible_account(actor, account_id, write=True)
        _, res = self._execute_mcp(
            actor=actor,
            node_id=acc.node_id,
            account_id=acc.id,
            action_type="hide_punish_post",
            tool_name="vcat_hide_punish_post",
            arguments={"uid": acc.vendor_uid, "exportId": export_id},
            requires_rate_limit=True,
        )
        if not res.ok:
            raise HTTPException(502, res.error_message or "隐藏异常作品失败")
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
            node_id = acc.node_id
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
    ) -> dict[str, Any]:
        with self.Session() as db:
            p = db.get(PublishedPost, post_id)
            if not p:
                raise HTTPException(404, "作品不存在")
            acc = db.get(PlatformAccount, p.account_id) if p.account_id else None
            node = db.get(ExecutorNode, acc.node_id) if acc else None
            if not self._can_access_post(db, actor, p, acc, node):
                raise HTTPException(403, "无权查看该作品分日数据")
            args: dict[str, Any] = {"postId": p.vendor_post_id, "uid": p.vendor_uid}
            if start_date:
                args["startDate"] = start_date
            if end_date:
                args["endDate"] = end_date
            node_id = acc.node_id if acc else None
            account_id = p.account_id
        _, res = self._execute_mcp(
            actor=actor,
            node_id=node_id,
            account_id=account_id,
            action_type="post_daily",
            tool_name="vcat_get_post_daily",
            arguments=args,
            requires_rate_limit=False,
        )
        if not res.ok:
            raise HTTPException(502, res.error_message or "读取作品分日数据失败")
        payload = res.payload if isinstance(res.payload, dict) else {"list": []}
        rows = []
        for item in payload.get("list") or payload.get("daily") or []:
            if isinstance(item, dict):
                r = dict(item)
                for k in ("view", "views", "like", "likes", "comment", "comments", "forward", "forwards", "favorite", "favorites", "fansAdd"):
                    if k in r:
                        r[k] = clean_metric_number(r[k])
                rows.append(r)
        return {**payload, "list": rows}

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
            node = db.get(ExecutorNode, acc.node_id) if acc else None
            if not self._can_access_post(db, actor, p, acc, node, write=True):
                raise HTTPException(403, "无权修改该作品可见性")
            vendor_post_id = p.vendor_post_id
            vendor_uid = p.vendor_uid
            node_id = acc.node_id if acc else None
            account_id = p.account_id
        _, res = self._execute_mcp(
            actor=actor,
            node_id=node_id,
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
            node_id=acc.node_id,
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
        promoter: PromoterAccount | None,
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
            "account_id": t.account_id,
            "account_nickname": acc.nickname if acc else "",
            "promoter_account_id": acc.promoter_account_id if acc else None,
            "promoter_label": _promoter_display_label(promoter) if promoter else "未归组账号",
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
        promoter: PromoterAccount | None,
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
            "source_label": "渠道导入",
            "target_id": None,
            "schedule_id": None,
            "attempt_id": None,
            "post_id": p.id,
            "draft_id": p.draft_id,
            "ip_id": p.ip_id or (acc.ip_id if acc else None),
            "title": p.title or p.vendor_post_id or "导入作品",
            "platform": p.platform,
            "platform_name": PLATFORM_CN_MAP.get(p.platform, p.platform),
            "account_id": p.account_id,
            "account_nickname": acc.nickname if acc else p.vendor_uid,
            "promoter_account_id": acc.promoter_account_id if acc else None,
            "promoter_label": _promoter_display_label(promoter) if promoter else "未归组账号",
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
            "verification_detail": f"从渠道推广器同步导入作品（{p.publish_status or 'published'}）",
            "metrics": metrics,
            "can_reschedule": False,
            "can_retry_draft": False,
            "created_at": p.created_at,
        }

    def get_calendar_filters(self, actor: User, ip_id: str = "") -> dict[str, Any]:
        with self.Session() as db:
            if ip_id:
                require_ip(db, actor, ip_id)
            promoters = list(db.scalars(select(PromoterAccount).order_by(PromoterAccount.created_at.desc())))
            promoter_map = {p.id: p for p in promoters}
            visible_promoters = [p for p in promoters if self._can_access_promoter(db, actor, p)]
            all_accounts = list(db.scalars(select(PlatformAccount).where(PlatformAccount.active == True).order_by(PlatformAccount.created_at.desc())))
            nodes = {n.id: n for n in db.scalars(select(ExecutorNode))}
            visible_accounts = []
            counts_by_promoter: dict[str, int] = {}
            for acc in all_accounts:
                if ip_id and acc.ip_id != ip_id:
                    continue
                node = nodes.get(acc.node_id)
                promoter = promoter_map.get(acc.promoter_account_id) if acc.promoter_account_id else None
                if not self._can_access_account(db, actor, acc, node, promoter):
                    continue
                if acc.promoter_account_id:
                    counts_by_promoter[acc.promoter_account_id] = counts_by_promoter.get(acc.promoter_account_id, 0) + 1
                visible_accounts.append({
                    "id": acc.id,
                    "nickname": acc.nickname,
                    "vendor_uid": acc.vendor_uid,
                    "platform": acc.platform,
                    "platform_name": PLATFORM_CN_MAP.get(acc.platform, acc.platform),
                    "ip_id": acc.ip_id,
                    "promoter_account_id": acc.promoter_account_id,
                    "promoter_label": _promoter_display_label(promoter) if promoter else "未归组账号",
                    "account_status": acc.account_status or "active",
                    "login_status": _clean_legacy_login_status(acc.login_status),
                })
            return {
                "promoter_accounts": [
                    {
                        "id": p.id,
                        "label": _promoter_display_label(p),
                        "status": p.status,
                        "remark": p.remark,
                        "nickname": p.nickname,
                        "account_count": counts_by_promoter.get(p.id, 0),
                    }
                    for p in visible_promoters
                ],
                "accounts": visible_accounts,
            }

    def list_calendar_items(
        self,
        actor: User,
        *,
        start_date: str,
        end_date: str,
        ip_id: str = "",
        promoter_account_id: str = "",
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
            promoters = {p.id: p for p in db.scalars(select(PromoterAccount))}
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
                if promoter_account_id and (not acc or acc.promoter_account_id != promoter_account_id):
                    continue
                date_bj, _, _ = self._to_bj_parts(t.planned_at_utc)
                if not date_bj or date_bj < start_date or date_bj > end_date:
                    continue
                promoter = promoters.get(acc.promoter_account_id) if (acc and acc.promoter_account_id) else None
                post_snap = post_snaps.get(matched_post.id) if matched_post else None
                all_items.append(
                    self._build_target_calendar_item(db, actor, t, atts, acc, promoter, sched, matched_post, post_snap)
                )

            for p in posts:
                if p.id in matched_post_ids:
                    continue
                acc = accounts.get(p.account_id) if p.account_id else None
                node = nodes.get(acc.node_id) if acc else None
                if not self._can_access_post(db, actor, p, acc, node):
                    continue
                eff_ip_id = p.ip_id or (acc.ip_id if acc else None)
                if ip_id and eff_ip_id != ip_id:
                    continue
                if account_id and p.account_id != account_id:
                    continue
                if promoter_account_id and (not acc or acc.promoter_account_id != promoter_account_id):
                    continue
                dt_utc = _parse_post_time_utc(p.post_time_utc, p.created_at)
                if dt_utc is None:
                    continue
                date_bj = dt_utc.astimezone(SHANGHAI_TZ).date().isoformat()
                if date_bj < start_date or date_bj > end_date:
                    continue
                promoter = promoters.get(acc.promoter_account_id) if (acc and acc.promoter_account_id) else None
                all_items.append(
                    self._build_imported_post_calendar_item(p, acc, promoter, post_snaps.get(p.id), dt_utc)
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
                # DRAFT_PUSHED keeps existing vcat_draft_id untouched so no re-upload is needed.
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
            promoter = db.get(PromoterAccount, acc.promoter_account_id) if acc.promoter_account_id else None
            return self._build_target_calendar_item(db, actor, target, attempts, acc, promoter, sched, None, None)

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
            snap_rd = target.approved_snapshot_json or {}
            needed_rd = [snap_rd[k] for k in ("video_asset_id", "cover_asset_id") if snap_rd.get(k)]
            self._require_publish_node_available(db, acc, actor=actor, target_node_id=latest.node_id or acc.node_id, asset_ids=needed_rd)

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
                new_att = PublishAttempt(
                    id=uid(),
                    target_id=target.id,
                    attempt_no=new_no,
                    idempotency_key=f"retry-draft:{target.id}:{new_no}:{uid()[:8]}",
                    state="QUEUED",
                    node_id=acc.node_id,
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
            promoter = db.get(PromoterAccount, acc.promoter_account_id) if (acc and acc.promoter_account_id) else None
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
            item = self._build_target_calendar_item(db, actor, target, attempts, acc, promoter, sched, matched_post, post_snap)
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
                # Fallback synthesis for historical targets created before publish_events existed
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
                    "title": snap.get("title") or (draft.payload.get("title") if live_record(draft, "drafts") else "") or "",
                    "desc": snap.get("desc") or "",
                    "video_asset_id": snap.get("video_asset_id"),
                    "video_filename": snap.get("video_filename"),
                    "cover_asset_id": snap.get("cover_asset_id"),
                    "cover_filename": snap.get("cover_filename"),
                },
                "events": events,
            }

    def get_post_timeline(self, actor: User, post_id: str) -> dict[str, Any]:
        with self.Session() as db:
            p = db.get(PublishedPost, post_id)
            if not p:
                raise HTTPException(404, "导入作品不存在")
            acc = db.get(PlatformAccount, p.account_id) if p.account_id else None
            node = db.get(ExecutorNode, acc.node_id) if acc else None
            if not self._can_access_post(db, actor, p, acc, node):
                raise HTTPException(403, "无权查看该作品时间流程")
            if p.target_id:
                return self.get_target_timeline(actor, p.target_id)
            promoter = db.get(PromoterAccount, acc.promoter_account_id) if (acc and acc.promoter_account_id) else None
            post_snap = db.scalar(
                select(MetricSnapshot)
                .where(MetricSnapshot.subject_type == "post", MetricSnapshot.subject_id == p.id)
                .order_by(MetricSnapshot.observed_date.desc())
            )
            dt_utc = _parse_post_time_utc(p.post_time_utc, p.created_at) or datetime.now(timezone.utc)
            item = self._build_imported_post_calendar_item(p, acc, promoter, post_snap, dt_utc)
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

