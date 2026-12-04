#!/usr/bin/env python3
"""Unified channel-promoter execution agent for both server_managed and client_local modes.

Runs on the machine where the local channel promoter desktop client is installed,
polls outbound commands from acquisition-space, downloads and SHA-256 verifies
media assets, invokes local http://127.0.0.1:3199/mcp with rate limiting,
and posts results back.
"""
from __future__ import annotations

import argparse
import base64
from datetime import datetime, timezone
import hashlib
import hmac
import html
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import ipaddress
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import platform
import re
import secrets
import shutil
import socket
import sqlite3
import ssl
import subprocess
import sys
import threading
import time
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlparse
import zipfile

import httpx

ALLOWED_AGENT_TOOLS = {
    "vcat_list_accounts",
    "vcat_get_account_stats",
    "vcat_get_publish_options",
    "vcat_list_publish_tasks",
    "vcat_list_drafts",
    "vcat_list_posts",
    "vcat_get_post_trend",
    "vcat_get_post_daily",
    "vcat_list_comments",
    "vcat_get_comment_summary",
    "vcat_list_message_sessions",
    "vcat_get_session_messages",
    "vcat_draft_reply",
    "vcat_list_monitor_tasks",
    "vcat_get_flow_report",
    "vcat_list_punish_feeds",
    "vcat_list_verify_results",
    "vcat_list_login_links",
    "vcat_get_verify_links",
    "vcat_list_duplicate_accounts",
    "vcat_create_login_link",
    "vcat_delete_login_link",
    "vcat_remove_account",
    "vcat_set_account_remark",
    "vcat_dedupe_accounts",
    "vcat_verify_account",
    "vcat_refresh_account_stats",
    "vcat_start_post_sync",
    "vcat_get_post_sync",
    "vcat_create_draft",
    "vcat_create_publish_task",
    "vcat_publish_draft",
    "vcat_cancel_publish_task",
    "vcat_reply_comment",
    "vcat_like_comment",
    "vcat_set_top_comment",
    "vcat_send_message",
    "vcat_set_monitor_status",
    "vcat_run_monitor_task",
    "vcat_hide_punish_post",
    "vcat_create_update_visible_single_task",
}

AGENT_VERSION = "2.1.0"

INTERNAL_MEDIA_TOOLS = {
    "internal_push_replica",
    "internal_pull_replica",
    "internal_probe_peers",
    "internal_update_storage_config",
    "internal_update_network_config",
    "internal_self_upgrade",
}

_PROXY_FORWARD_HEADERS = (
    "x-forwarded-for",
    "x-real-ip",
    "forwarded",
    "cf-connecting-ip",
    "true-client-ip",
    "via",
)
_DEFAULT_INVALID_TICKET_RATE_LIMIT = 60
_INVALID_TICKET_WINDOW_SEC = 60.0
CPOLAR_VERSION = "3.3.12"
_CPOLAR_TUNNEL_URL_RE = re.compile(r"Tunnel established at (https://[^\s]+)")
_CPOLAR_SUBDOMAIN_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
_CPOLAR_REGION_RE = re.compile(r"^[a-z0-9_]{1,32}$")

_SAFE_RELATIVE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,180}$")
_CHUNK_BYTES = 1024 * 1024  # 1 MiB streaming chunk
_FORBIDDEN_POSIX_DIRS = {"/", "/bin", "/sbin", "/usr", "/etc", "/var", "/dev", "/proc", "/sys", "/boot", "/root", "/System", "/Library", "/Applications"}


def _probe_tcp_port(host: str, port: int, timeout: float = 0.6) -> bool:
    sock = None
    try:
        sock = socket.create_connection((host, port), timeout=timeout)
        return True
    except OSError:
        return False
    finally:
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass


def validate_storage_dir_path(raw_path: str) -> Path:
    text = (raw_path or "").strip()
    if not text:
        raise ValueError("保存路径不能为空")
    if "\x00" in text or "\n" in text or "\r" in text:
        raise ValueError("保存路径包含非法控制字符")
    expanded = Path(text).expanduser()
    if not expanded.is_absolute():
        raise ValueError("保存路径必须是本机绝对路径（例如 /Users/xxx/videos 或 D:\\videos）")
    resolved = expanded.resolve()
    norm_str = str(resolved)
    if norm_str in _FORBIDDEN_POSIX_DIRS:
        raise ValueError(f"不允许使用系统根目录作为媒体保存路径: {norm_str}")
    low = norm_str.lower().rstrip("\\/")
    if re.fullmatch(r"[a-z]:", low) or low in ("c:\\windows", "c:\\program files", "c:\\program files (x86)"):
        raise ValueError(f"不允许使用系统根目录作为媒体保存路径: {norm_str}")
    return resolved


def validate_public_advertise_url(raw_url: str) -> str:
    """Validate and normalize a public HTTPS tunnel / advertise origin URL."""
    text = (raw_url or "").strip()
    if not text:
        raise ValueError("公网地址不能为空")
    if any(ch in text for ch in ("\r", "\n", "\x00", " ", "\t")):
        raise ValueError(f"公网地址包含非法空白或控制字符: {text[:80]}")
    parsed = urlparse(text)
    if parsed.scheme.lower() != "https":
        raise ValueError(f"公网直连地址必须使用 https:// 协议: {text}")
    if parsed.username or parsed.password:
        raise ValueError("公网直连地址不允许包含用户名或密码")
    if parsed.query or parsed.fragment:
        raise ValueError("公网直连地址不允许包含查询参数或锚点")
    if parsed.path not in ("", "/"):
        raise ValueError("公网直连地址只需填写协议、域名和可选端口，不要包含路径")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise ValueError("公网直连地址缺少有效主机名")
    if host in ("localhost", "localhost.localdomain") or host.endswith(".localhost") or host.endswith(".local"):
        raise ValueError(f"公网直连地址不允许使用本机回环或局域网域名: {host}")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"公网直连地址端口无效: {text}") from exc
    if port is not None and not (1 <= port <= 65535):
        raise ValueError(f"公网直连地址端口超出合法范围: {port}")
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
            raise ValueError(f"公网直连地址不允许使用内网或回环 IP: {host}")
        host_fmt = f"[{host}]" if ip_obj.version == 6 else host
    else:
        if "." not in host or not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+", host):
            raise ValueError(f"公网直连地址域名格式无效: {host}")
        host_fmt = host
    port_suffix = f":{port}" if (port is not None and port != 443) else ""
    return f"https://{host_fmt}{port_suffix}"


def validate_cpolar_api_url(raw_url: str) -> str:
    """Validate optional local cpolar status API URL (strictly loopback-only to prevent SSRF)."""
    text = (raw_url or "").strip()
    if not text:
        return ""
    if any(ch in text for ch in ("\r", "\n", "\x00", " ", "\t")):
        raise ValueError("cpolar 本机接口地址包含非法字符")
    parsed = urlparse(text)
    if parsed.scheme.lower() not in ("http", "https"):
        raise ValueError("cpolar 本机接口地址必须以 http:// 或 https:// 开头")
    host = (parsed.hostname or "").strip().lower()
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("cpolar 状态接口仅允许指向本机回环地址 (127.0.0.1 / localhost)")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("cpolar 状态接口端口无效") from exc
    if port is not None and not (1 <= port <= 65535):
        raise ValueError("cpolar 状态接口端口超出合法范围")
    return text.rstrip("/")


def default_cpolar_download_url() -> str:
    override = (os.environ.get("VCAT_CPOLAR_DOWNLOAD_URL") or "").strip()
    if override:
        return override
    sys_name = platform.system().lower()
    arch = platform.machine().lower()
    if sys_name == "darwin":
        target = "darwin-arm64" if arch in ("arm64", "aarch64") else "darwin-amd64"
    elif sys_name.startswith("win"):
        target = "windows-amd64"
    else:
        target = "linux-arm64" if arch in ("arm64", "aarch64") else "linux-amd64"
    return f"https://www.cpolar.com/static/downloads/releases/{CPOLAR_VERSION}/cpolar-stable-{target}.zip"


def resolve_cpolar_binary(state_dir: Path, custom_bin: str = "") -> Path | None:
    if custom_bin:
        p = Path(custom_bin).expanduser()
        if p.is_file():
            return p.resolve()
    exe_name = "cpolar.exe" if platform.system().lower().startswith("win") else "cpolar"
    local_bin = (Path(state_dir).expanduser() / "bin" / exe_name).resolve()
    if local_bin.is_file():
        return local_bin
    found = shutil.which(exe_name) or shutil.which("cpolar")
    if found:
        return Path(found).resolve()
    return None


def detect_cpolar_version(bin_path: Path) -> str | None:
    try:
        out = subprocess.run([str(bin_path), "version"], capture_output=True, text=True, timeout=3.0, check=False)
        txt = ((out.stdout or "") + " " + (out.stderr or "")).strip()
        m = re.search(r"(\d+\.\d+(?:\.\d+)*)", txt)
        return m.group(1) if m else (txt[:40] or None)
    except Exception:
        return None


def ensure_cpolar_binary(
    state_dir: Path,
    *,
    download_url: str = "",
    custom_bin: str = "",
    http_client: httpx.Client | None = None,
) -> tuple[Path, bool]:
    """Ensure the standalone cpolar binary is installed under <state_dir>/bin (no Homebrew/sudo)."""
    existing = resolve_cpolar_binary(state_dir, custom_bin=custom_bin)
    if existing is not None:
        return existing, False

    url = (download_url or "").strip() or default_cpolar_download_url()
    bin_dir = (Path(state_dir).expanduser().resolve() / "bin")
    bin_dir.mkdir(parents=True, exist_ok=True)
    is_win = platform.system().lower().startswith("win")
    exe_name = "cpolar.exe" if is_win else "cpolar"
    target_bin = bin_dir / exe_name

    if http_client is not None:
        resp = http_client.get(url)
        resp.raise_for_status()
        zip_bytes = resp.content
    else:
        with httpx.Client(timeout=90.0, follow_redirects=True, trust_env=False) as client:
            resp = client.get(url)
            resp.raise_for_status()
            zip_bytes = resp.content

    if len(zip_bytes) < 1024:
        raise RuntimeError("下载的 cpolar 安装包内容过短，已中止安装")

    extracted: bytes | None = None
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        for info in zf.infolist():
            base = Path(info.filename).name.lower()
            if base in ("cpolar", "cpolar.exe") and not info.is_dir():
                extracted = zf.read(info)
                break
    if not extracted:
        raise RuntimeError("cpolar 压缩包中未找到可执行文件")

    tmp_path = bin_dir / f".{exe_name}.{secrets.token_hex(4)}.tmp"
    tmp_path.write_bytes(extracted)
    if not is_win:
        os.chmod(tmp_path, 0o755)
    os.replace(tmp_path, target_bin)
    return target_bin, True


def _b64e(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64d(text: str) -> bytes:
    pad = "=" * ((4 - len(text) % 4) % 4)
    return base64.urlsafe_b64decode((text + pad).encode("ascii"))


def _canonical_json(obj: dict[str, Any]) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def verify_media_ticket(
    upload_key: str,
    token: str,
    *,
    expected_purpose: str | tuple[str, ...] | None = None,
    expected_node_id: str | None = None,
) -> dict[str, Any]:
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
    if float(payload.get("exp") or 0) <= time.time():
        raise ValueError("媒体访问票据已过期")
    if expected_purpose:
        allowed = (expected_purpose,) if isinstance(expected_purpose, str) else expected_purpose
        if payload.get("purpose") not in allowed:
            raise ValueError("媒体访问票据用途不匹配")
    if expected_node_id and payload.get("node_id") != expected_node_id:
        raise ValueError("媒体访问票据与目标节点不匹配")
    return payload


def sign_commit_receipt(upload_key: str, receipt_body: dict[str, Any]) -> dict[str, Any]:
    clean = {k: v for k, v in receipt_body.items() if k != "sig"}
    raw = _canonical_json(clean)
    sig = hmac.new(upload_key.encode("utf-8"), raw, hashlib.sha256).hexdigest()
    return {**clean, "sig": sig}


def is_safe_relative_path(relative_path: str) -> bool:
    if not relative_path or not isinstance(relative_path, str):
        return False
    if "/" in relative_path or "\\" in relative_path or ".." in relative_path:
        return False
    return bool(_SAFE_RELATIVE_NAME_RE.fullmatch(relative_path))


def validate_media_magic(header: bytes, ext: str) -> bool:
    clean_ext = (ext or "").lower()
    if clean_ext in (".mp4", ".mov"):
        return b"ftyp" in header[:32]
    if clean_ext in (".jpg", ".jpeg"):
        return header.startswith(b"\xff\xd8\xff")
    if clean_ext == ".png":
        return header.startswith(b"\x89PNG\r\n\x1a\n")
    return False


def _detect_lan_ips(server_url: str = "") -> list[str]:
    """Discover reachable local IPv4 addresses, prioritizing physical LAN interfaces before VPN/tunnel IPs."""
    ips: list[str] = []

    def _add(ip_str: str) -> None:
        try:
            ip_obj = ipaddress.ip_address(ip_str)
        except ValueError:
            return
        if ip_obj.version != 4 or ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_multicast:
            return
        if ip_str not in ips:
            ips.append(ip_str)

    # 1. Physical default-route LAN IP first (avoids VPN-only route shadowing Wi-Fi/Ethernet LAN IP)
    targets: list[tuple[str, int]] = [("8.8.8.8", 80), ("1.1.1.1", 80)]
    if server_url:
        parsed = urlparse(server_url)
        if parsed.hostname and parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
            targets.append((parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80)))
    for host, port in targets:
        sock = None
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.settimeout(0.5)
            sock.connect((host, port))
            _add(sock.getsockname()[0])
        except Exception:
            continue
        finally:
            if sock is not None:
                try:
                    sock.close()
                except Exception:
                    pass

    # 2. Additional physical interface IPs (e.g. en0/eth0 on macOS/Linux when full-tunnel VPN captures 8.8.8.8)
    sys_name = platform.system().lower()
    if sys_name == "darwin":
        for iface in ("en0", "en1", "en2", "en3"):
            try:
                out = subprocess.run(["ipconfig", "getifaddr", iface], capture_output=True, text=True, timeout=0.5, check=False)
                if out.returncode == 0 and out.stdout.strip():
                    _add(out.stdout.strip())
            except Exception:
                continue
    else:
        try:
            for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
                _add(info[4][0])
        except Exception:
            pass

    return ips


def _detect_primary_lan_ip(server_url: str = "") -> str | None:
    ips = _detect_lan_ips(server_url)
    return ips[0] if ips else None


def _parse_advertise_endpoint(raw_entry: str) -> dict[str, Any] | None:
    text = raw_entry.strip()
    if not text:
        return None
    explicit_kind: str | None = None
    if "|" in text and not text.startswith("http"):
        prefix, rest = text.split("|", 1)
        if prefix.strip().lower() in ("lan", "lan_http", "lan_https", "wan", "loopback"):
            explicit_kind = prefix.strip().lower()
            text = rest.strip()
    parsed = urlparse(text)
    if parsed.scheme not in ("http", "https") or not parsed.netloc or not parsed.hostname:
        return None
    host = parsed.hostname
    url = text.rstrip("/")
    cidr: str | None = None
    ip_obj = None
    try:
        ip_obj = ipaddress.ip_address(host)
    except ValueError:
        try:
            infos = socket.getaddrinfo(host, parsed.port or 80, socket.AF_INET)
            if infos:
                ip_obj = ipaddress.ip_address(infos[0][4][0])
        except Exception:
            ip_obj = None
    if ip_obj is not None and ip_obj.version == 4 and ip_obj.is_private and not ip_obj.is_loopback:
        cidr = str(ipaddress.ip_network(f"{ip_obj}/24", strict=False))
    if explicit_kind == "lan":
        kind = "lan_https" if parsed.scheme == "https" else "lan_http"
    elif explicit_kind:
        kind = explicit_kind
    elif host in ("127.0.0.1", "localhost", "::1") or (ip_obj is not None and ip_obj.is_loopback):
        kind = "loopback"
    elif ip_obj is not None and ip_obj.is_private:
        kind = "lan_https" if parsed.scheme == "https" else "lan_http"
    else:
        kind = "wan"
    ep: dict[str, Any] = {"url": url, "kind": kind, "scheme": parsed.scheme}
    if cidr:
        ep["cidr"] = cidr
    return ep


def _sha256_file_stream(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(_CHUNK_BYTES)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


class _AgentMediaHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

_RAW_MOBILE_RE = re.compile(r"(?<!\d)(1[3-9]\d)(\d{4})(\d{4})(?!\d)")
_MASKED_MOBILE_RE = re.compile(r"(?<!\d)(1[3-9]\d\*{4}\d{4})(?!\d)")


def mask_mobile_text(raw: Any) -> str | None:
    if raw is None or isinstance(raw, bool):
        return None
    text = str(raw).strip()
    if not text:
        return None
    m_raw = _RAW_MOBILE_RE.search(text)
    if m_raw:
        return f"{m_raw.group(1)}****{m_raw.group(3)}"
    m_masked = _MASKED_MOBILE_RE.search(text)
    if m_masked:
        return m_masked.group(1)
    return None


def _sanitize_username_or_mobile(raw: Any) -> tuple[str | None, str | None]:
    if raw is None or isinstance(raw, bool):
        return None, None
    text = str(raw).strip()
    if not text:
        return None, None
    masked = mask_mobile_text(text)
    if masked and _RAW_MOBILE_RE.fullmatch(text):
        return None, masked
    if masked:
        return _RAW_MOBILE_RE.sub(lambda m: f"{m.group(1)}****{m.group(3)}", text), masked
    return text, None


def build_promoter_display_label(
    *,
    remark: str | None = "",
    nickname: str | None = "",
    username: str | None = "",
    masked_mobile: str | None = "",
    external_user_id: str | None = "",
) -> str:
    clean_remark = (remark or "").strip()
    if clean_remark:
        return clean_remark
    clean_nick = _RAW_MOBILE_RE.sub(lambda m: f"{m.group(1)}****{m.group(3)}", (nickname or "").strip())
    clean_user, extracted_mobile = _sanitize_username_or_mobile(username)
    clean_mobile = mask_mobile_text(masked_mobile) or extracted_mobile
    if clean_nick:
        if clean_mobile and clean_mobile not in clean_nick:
            return f"{clean_nick}（{clean_mobile}）"
        return clean_nick
    if clean_user:
        if clean_mobile and clean_mobile not in clean_user:
            return f"{clean_user}（{clean_mobile}）"
        return clean_user
    if clean_mobile:
        return clean_mobile
    ext = (external_user_id or "").strip()
    return f"渠道推广器 #{ext}" if ext else "未命名渠道推广器"


def _read_local_user_db(db_path: Path) -> dict[str, Any] | None:
    try:
        con = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=1.0)
    except Exception:
        return None
    try:
        cur = con.cursor()
        cols = {str(r[1]) for r in cur.execute("PRAGMA table_info(user)").fetchall()}
        if not cols or "user_id" not in cols:
            return None
        want = [c for c in ("user_id", "sub_id", "name", "nickname", "avatar", "lastLogin", "phone", "mobile") if c in cols]
        row = cur.execute(f"SELECT {', '.join(want)} FROM user LIMIT 1").fetchone()
        if not row:
            return None
        data = dict(zip(want, row))
        ext_uid = str(data.get("user_id") or "").strip()
        if not ext_uid:
            return None
        sub_val = data.get("sub_id")
        ext_sub = str(sub_val).strip() if sub_val not in (None, "") else None
        raw_nick = str(data.get("nickname") or "").strip()
        safe_nick = _RAW_MOBILE_RE.sub(lambda m: f"{m.group(1)}****{m.group(3)}", raw_nick)
        safe_username, mobile_from_name = _sanitize_username_or_mobile(data.get("name"))
        masked_mobile = (
            mask_mobile_text(data.get("phone"))
            or mask_mobile_text(data.get("mobile"))
            or mask_mobile_text(raw_nick)
            or mobile_from_name
        )
        display_label = build_promoter_display_label(
            nickname=safe_nick,
            username=safe_username,
            masked_mobile=masked_mobile,
            external_user_id=ext_uid,
        )
        return {
            "external_user_id": ext_uid,
            "external_sub_id": ext_sub,
            "nickname": safe_nick or safe_username or f"渠道推广器 #{ext_uid}",
            "username": safe_username,
            "masked_mobile": masked_mobile,
            "display_label": display_label,
            "avatar": str(data.get("avatar") or "") or None,
            "last_login": str(data.get("lastLogin") or "") or None,
        }
    except Exception:
        return None
    finally:
        try:
            con.close()
        except Exception:
            pass


def detect_local_promoter_state(provider: str = "vcat", data_home: Path | str | None = None) -> dict[str, Any]:
    clean_provider = (provider or "vcat").strip().lower() or "vcat"
    empty = {"detected": False, "provider": clean_provider, "active_account": None, "known_accounts": []}
    if clean_provider != "vcat":
        return empty
    raw_home = data_home or os.environ.get("PROMOTER_DATA_HOME") or os.environ.get("VCAT_HOME")
    base = Path(raw_home).expanduser() if raw_home else (Path.home() / ".vcat")
    if not base.is_dir():
        return empty

    cfg: dict[str, Any] = {}
    cfg_path = base / "local.config"
    if cfg_path.is_file():
        try:
            parsed = json.loads(cfg_path.read_text(encoding="utf-8", errors="replace"))
            if isinstance(parsed, dict):
                cfg = parsed
        except Exception:
            cfg = {}

    mcp_setting = cfg.get("mcp-setting") if isinstance(cfg.get("mcp-setting"), dict) else {}
    active_uid_raw = mcp_setting.get("userId") or cfg.get("Login_default_id")
    active_uid = str(active_uid_raw).strip() if active_uid_raw not in (None, "") else None
    write_modules = mcp_setting.get("writeModules") if isinstance(mcp_setting.get("writeModules"), dict) else {}
    service_enabled = bool(mcp_setting.get("enabled", False))
    service_port = int(mcp_setting.get("port") or 3199) if str(mcp_setting.get("port") or "").isdigit() else 3199

    known_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    try:
        entries = sorted(base.iterdir(), key=lambda p: p.name)
    except OSError:
        entries = []
    for child in entries:
        if not child.is_dir():
            continue
        db_file = child / "vcat.db"
        if not db_file.is_file():
            continue
        info = _read_local_user_db(db_file)
        if info:
            known_by_key[(info["external_user_id"], info.get("external_sub_id") or "")] = info

    if not known_by_key and not active_uid:
        return empty

    known_accounts: list[dict[str, Any]] = []
    active_account: dict[str, Any] | None = None
    for info in known_by_key.values():
        is_active = bool(active_uid and info["external_user_id"] == active_uid)
        known_accounts.append(
            {
                "external_user_id": info["external_user_id"],
                "external_sub_id": info.get("external_sub_id"),
                "nickname": info["nickname"],
                "username": info.get("username"),
                "masked_mobile": info.get("masked_mobile"),
                "display_label": info["display_label"],
                "is_active": is_active,
            }
        )
        if is_active and active_account is None:
            active_account = {
                **info,
                "service_enabled": service_enabled,
                "service_port": service_port,
                "write_modules": {str(k): bool(v) for k, v in write_modules.items()},
            }

    if active_account is None and active_uid:
        label = build_promoter_display_label(external_user_id=active_uid)
        active_account = {
            "external_user_id": active_uid,
            "external_sub_id": None,
            "nickname": label,
            "username": None,
            "masked_mobile": None,
            "display_label": label,
            "avatar": None,
            "last_login": None,
            "service_enabled": service_enabled,
            "service_port": service_port,
            "write_modules": {str(k): bool(v) for k, v in write_modules.items()},
        }
        known_accounts.insert(
            0,
            {
                "external_user_id": active_uid,
                "external_sub_id": None,
                "nickname": label,
                "username": None,
                "masked_mobile": None,
                "display_label": label,
                "is_active": True,
            },
        )

    known_accounts.sort(key=lambda x: (not x["is_active"], str(x.get("display_label") or ""), str(x["external_user_id"])))
    return {
        "detected": bool(active_account or known_accounts),
        "provider": clean_provider,
        "active_account": active_account,
        "known_accounts": known_accounts,
    }


def _parse_mcp_response(content_type: str, text: str) -> dict[str, Any]:
    if not text.strip():
        return {}
    if "text/event-stream" in (content_type or ""):
        objs = []
        for line in text.splitlines():
            if line.startswith("data:"):
                raw = line[5:].strip()
                if raw:
                    objs.append(json.loads(raw))
        return objs[-1] if objs else {}
    return json.loads(text)


def _extract_mcp_payload(result: dict[str, Any]) -> Any:
    if result.get("structuredContent") is not None:
        return result["structuredContent"]
    out: list[Any] = []
    for item in result.get("content") or []:
        if isinstance(item, dict) and item.get("type") == "text":
            txt = item.get("text", "")
            try:
                out.append(json.loads(txt))
            except Exception:
                out.append(txt)
        else:
            out.append(item)
    return out[0] if len(out) == 1 else out


def _replace_placeholders(obj: Any, mapping: dict[str, str]) -> Any:
    if isinstance(obj, dict):
        return {k: _replace_placeholders(v, mapping) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_replace_placeholders(x, mapping) for x in obj]
    if isinstance(obj, str) and obj in mapping:
        return mapping[obj]
    return obj


class VcatAgentRunner:
    """Reusable outbound runner usable from CLI or automated integration tests."""

    def __init__(
        self,
        *,
        server_url: str,
        mcp_url: str,
        mcp_token: str,
        state_dir: Path,
        mode: str = "client_local",
        node_secret: str = "",
        node_id: str = "",
        node_name: str = "",
        explicit_node_name: bool = False,
        min_interval_sec: float = 3.2,
        poll_wait: float | None = None,
        provider: str = "vcat",
        data_home: Path | str | None = None,
        server_http_client: httpx.Client | None = None,
        mcp_http_client: httpx.Client | None = None,
        asset_dir: Path | str | None = None,
        storage_pool_id: str = "",
        lan_zone: str | None = None,
        upload_enabled: bool | None = None,
        upload_bind: str | None = None,
        upload_port: int | None = None,
        upload_loopback_port: int | None = None,
        upload_tls_cert: str | None = None,
        upload_tls_key: str | None = None,
        upload_advertise_urls: str | None = None,
        cpolar_api_url: str | None = None,
        cpolar_enabled: bool | None = None,
        cpolar_authtoken: str | None = None,
        cpolar_subdomain: str | None = None,
        cpolar_region: str | None = None,
        cpolar_bin: str | None = None,
        upload_key: str = "",
        max_concurrent_uploads: int | None = None,
        peer_ca_bundle: str | None = None,
        invalid_ticket_rate_limit: int | None = None,
        invalid_ticket_window_sec: float = _INVALID_TICKET_WINDOW_SEC,
    ) -> None:
        self.server_url = server_url.rstrip("/")
        self.mcp_url = mcp_url
        self.mcp_token = mcp_token
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        # Separate temporary server_pull cache (7-day TTL) from managed_assets (server-driven GC only)
        self.cache_dir = self.state_dir / "media_cache"
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        raw_asset_dir = asset_dir or os.environ.get("VCAT_ASSET_STORAGE_DIR") or ""
        self.asset_dir = (Path(raw_asset_dir).expanduser() if raw_asset_dir else (self.state_dir / "managed_assets")).resolve()
        self.asset_dir.mkdir(parents=True, exist_ok=True)
        self.upload_tmp_dir = self.asset_dir / ".upload_tmp"
        self.upload_tmp_dir.mkdir(parents=True, exist_ok=True)

        self.receipts_path = self.state_dir / "receipts.json"
        self.creds_path = self.state_dir / "node_credentials.json"
        self.mode = mode
        self.node_secret = node_secret
        self.node_id = node_id
        self.min_interval_sec = min_interval_sec
        self.poll_wait = (0.0 if server_http_client is not None else 25.0) if poll_wait is None else max(0.0, float(poll_wait))
        self.provider = (provider or "vcat").strip().lower() or "vcat"
        self.data_home = Path(data_home).expanduser() if data_home else None
        self._last_mcp_ts = 0.0
        self._mcp_session_id: str | None = None
        self._req_id = 0
        self._server_client = server_http_client
        self._mcp_client = mcp_http_client
        self.last_mcp_ready = False
        self.last_mcp_port_open: bool | None = None
        self.last_mcp_error: str | None = None
        self.last_mcp_tool_count: int = 0
        self.upgrade_target_path: Path | None = None
        self.last_promoter_identity: dict[str, Any] = {"detected": False, "provider": self.provider, "active_account": None, "known_accounts": []}
        self.promoter_activated: bool = False
        self.promoter_account_id: str | None = None
        self.promoter_account_label: str | None = None
        self.activation_url: str | None = None
        self._last_logged_promoter_sig: tuple[Any, ...] | None = None

        # Agent direct media upload & distributed storage config
        raw_up_enabled = os.environ.get("VCAT_UPLOAD_ENABLED", "1").strip().lower()
        self.upload_enabled = (raw_up_enabled not in ("0", "false", "no", "off")) if upload_enabled is None else bool(upload_enabled)
        self.upload_bind = (upload_bind if upload_bind is not None else os.environ.get("VCAT_UPLOAD_BIND", "0.0.0.0")).strip() or "0.0.0.0"
        self.upload_port = int(upload_port if upload_port is not None else os.environ.get("VCAT_UPLOAD_PORT", "18900"))
        self.upload_loopback_port = int(
            upload_loopback_port if upload_loopback_port is not None else os.environ.get("VCAT_UPLOAD_LOOPBACK_PORT", "0")
        )
        self.upload_tls_cert = (upload_tls_cert if upload_tls_cert is not None else os.environ.get("VCAT_UPLOAD_TLS_CERT", "")).strip()
        self.upload_tls_key = (upload_tls_key if upload_tls_key is not None else os.environ.get("VCAT_UPLOAD_TLS_KEY", "")).strip()
        self.upload_advertise_urls_raw = (
            upload_advertise_urls if upload_advertise_urls is not None else os.environ.get("VCAT_UPLOAD_ADVERTISE_URLS", "")
        ).strip()
        self.cpolar_api_url = (
            cpolar_api_url if cpolar_api_url is not None else os.environ.get("VCAT_CPOLAR_API_URL", "")
        ).strip()
        raw_cp_enabled = os.environ.get("VCAT_CPOLAR_ENABLED", "0").strip().lower()
        self.cpolar_enabled = (raw_cp_enabled in ("1", "true", "yes", "on")) if cpolar_enabled is None else bool(cpolar_enabled)
        self.cpolar_authtoken = (
            cpolar_authtoken if cpolar_authtoken is not None else os.environ.get("VCAT_CPOLAR_AUTHTOKEN", "")
        ).strip()
        self.cpolar_subdomain = (
            cpolar_subdomain if cpolar_subdomain is not None else os.environ.get("VCAT_CPOLAR_SUBDOMAIN", "")
        ).strip()
        self.cpolar_region = (
            cpolar_region if cpolar_region is not None else os.environ.get("VCAT_CPOLAR_REGION", "")
        ).strip()
        self.cpolar_bin = (
            cpolar_bin if cpolar_bin is not None else os.environ.get("VCAT_CPOLAR_BIN", "")
        ).strip()
        self._cpolar_lock = threading.Lock()
        self._cpolar_stop_ev = threading.Event()
        self._cpolar_ready_ev = threading.Event()
        self._cpolar_proc: subprocess.Popen[str] | None = None
        self._cpolar_thread: threading.Thread | None = None
        self._cpolar_live_url: str | None = None
        self._cpolar_last_error: str | None = None
        self._cpolar_version_cache: tuple[str, str | None] | None = None
        self._cpolar_download_client: httpx.Client | None = None
        self.storage_pool_id = (storage_pool_id or os.environ.get("VCAT_STORAGE_POOL_ID") or "").strip()
        self.storage_pool_type = "shared" if self.storage_pool_id else "local"
        raw_zone = lan_zone if lan_zone is not None else os.environ.get("VCAT_LAN_ZONE", "")
        self.lan_zone = raw_zone.strip() or None
        self.max_concurrent_uploads = max(
            1,
            int(max_concurrent_uploads if max_concurrent_uploads is not None else os.environ.get("VCAT_MAX_CONCURRENT_UPLOADS", "4")),
        )
        self.peer_ca_bundle = (
            peer_ca_bundle if peer_ca_bundle is not None else (os.environ.get("VCAT_UPLOAD_CA_BUNDLE") or os.environ.get("VCAT_CA_BUNDLE") or "")
        ).strip()
        self.invalid_ticket_rate_limit = max(
            1,
            int(
                invalid_ticket_rate_limit
                if invalid_ticket_rate_limit is not None
                else os.environ.get("VCAT_INVALID_TICKET_RATE_LIMIT", str(_DEFAULT_INVALID_TICKET_RATE_LIMIT))
            ),
        )
        self.invalid_ticket_window_sec = max(1.0, float(invalid_ticket_window_sec))
        self._invalid_ticket_lock = threading.Lock()
        self._invalid_ticket_hits: dict[str, list[float]] = {}

        self._active_uploads = 0
        self._upload_lock = threading.Lock()
        self._upload_sem = threading.BoundedSemaphore(self.max_concurrent_uploads)
        self._sha_cache: dict[str, tuple[int, int, str]] = {}
        self._pending_gc_deleted: list[str] = []
        self._media_servers: list[ThreadingHTTPServer] = []
        self._actual_upload_port: int = self.upload_port
        self._actual_loopback_port: int = 0
        self.media_server_running: bool = False
        self.local_direct_hits: int = 0
        self.server_pull_downloads: int = 0
        self.peer_pull_downloads: int = 0

        saved: dict[str, Any] = {}
        if self.creds_path.is_file():
            try:
                saved = json.loads(self.creds_path.read_text(encoding="utf-8"))
            except Exception:
                saved = {}
        if not self.node_secret and saved:
            self.node_secret = saved.get("node_secret", "")
            self.node_id = saved.get("node_id", "")
        self.upload_key = upload_key or str(saved.get("upload_key") or "").strip()

        saved_name = str(saved.get("node_name") or "").strip()
        saved_configured = str(saved.get("configured_node_name") or "").strip()
        configured = str(node_name or "").strip()
        self.configured_node_name = configured or saved_configured
        if configured and (explicit_node_name or configured != saved_configured):
            self.node_name = configured
            self._pending_name_sync = True
        else:
            self.node_name = saved_name or configured
            self._pending_name_sync = False

    @property
    def effective_storage_pool_id(self) -> str:
        if self.storage_pool_id:
            return self.storage_pool_id
        return f"local:{self.node_id}" if self.node_id else ""

    @property
    def tls_enabled(self) -> bool:
        return bool(self.upload_tls_cert and self.upload_tls_key and Path(self.upload_tls_cert).is_file() and Path(self.upload_tls_key).is_file())

    def _ssl_verify(self) -> bool | ssl.SSLContext:
        if os.environ.get("VCAT_UPLOAD_TLS_INSECURE", "").strip() == "1":
            return False
        if self.peer_ca_bundle and Path(self.peer_ca_bundle).is_file():
            return ssl.create_default_context(cafile=self.peer_ca_bundle)
        env_ca = os.environ.get("SSL_CERT_FILE", "").strip()
        if env_ca and Path(env_ca).is_file():
            return ssl.create_default_context(cafile=env_ca)
        return True

    def _allowed_origin(self) -> str:
        parsed = urlparse(self.server_url)
        if parsed.scheme and parsed.netloc:
            return f"{parsed.scheme}://{parsed.netloc}"
        return ""

    def _check_mount_healthy(self) -> bool:
        try:
            self.asset_dir.mkdir(parents=True, exist_ok=True)
            probe = self.asset_dir / f".health_{os.getpid()}"
            probe.write_bytes(b"ok")
            probe.unlink(missing_ok=True)
            return True
        except OSError:
            return False

    def _disk_free_bytes(self) -> int:
        try:
            return int(shutil.disk_usage(self.asset_dir).free)
        except OSError:
            return 0

    def _is_invalid_ticket_rate_limited(self, client_key: str) -> bool:
        now = time.monotonic()
        cutoff = now - self.invalid_ticket_window_sec
        with self._invalid_ticket_lock:
            hits = self._invalid_ticket_hits.get(client_key)
            if not hits:
                return False
            fresh = [ts for ts in hits if ts >= cutoff]
            if fresh:
                self._invalid_ticket_hits[client_key] = fresh
            else:
                self._invalid_ticket_hits.pop(client_key, None)
            return len(fresh) >= self.invalid_ticket_rate_limit

    def _record_invalid_ticket(self, client_key: str) -> bool:
        """Record a failed ticket attempt and return True when the rate limit is exceeded."""
        now = time.monotonic()
        cutoff = now - self.invalid_ticket_window_sec
        with self._invalid_ticket_lock:
            # Bound memory footprint against spoofed X-Forwarded-For scanners
            if len(self._invalid_ticket_hits) > 1024:
                stale_keys = [
                    k for k, vals in self._invalid_ticket_hits.items() if not vals or vals[-1] < cutoff
                ]
                for k in stale_keys:
                    self._invalid_ticket_hits.pop(k, None)
                if len(self._invalid_ticket_hits) > 1024:
                    oldest_key = min(self._invalid_ticket_hits, key=lambda k: self._invalid_ticket_hits[k][-1])
                    self._invalid_ticket_hits.pop(oldest_key, None)
            hits = [ts for ts in self._invalid_ticket_hits.get(client_key, []) if ts >= cutoff]
            hits.append(now)
            self._invalid_ticket_hits[client_key] = hits
            return len(hits) > self.invalid_ticket_rate_limit

    def _discover_cpolar_https_urls(self, target_port: int) -> list[str]:
        api_url = (self.cpolar_api_url or "").strip()
        if not api_url:
            return []
        try:
            clean_api = validate_cpolar_api_url(api_url)
        except ValueError:
            return []
        try:
            with httpx.Client(timeout=0.8, follow_redirects=False, trust_env=False) as client:
                resp = client.get(clean_api)
            if resp.status_code != 200:
                return []
            payload = resp.json()
        except Exception:
            return []

        raw_tunnels: list[Any] = []
        if isinstance(payload, list):
            raw_tunnels = payload
        elif isinstance(payload, dict):
            for key in ("tunnels", "items"):
                if isinstance(payload.get(key), list):
                    raw_tunnels = payload[key]
                    break
            if not raw_tunnels and isinstance(payload.get("data"), dict):
                data_obj = payload["data"]
                for key in ("tunnels", "items"):
                    if isinstance(data_obj.get(key), list):
                        raw_tunnels = data_obj[key]
                        break
            elif not raw_tunnels and isinstance(payload.get("data"), list):
                raw_tunnels = payload["data"]

        discovered: list[str] = []
        port_token = str(target_port)
        for item in raw_tunnels:
            if not isinstance(item, dict):
                continue
            pub_raw = str(item.get("public_url") or item.get("publicUrl") or item.get("url") or "").strip()
            if not pub_raw.lower().startswith("https://"):
                continue
            cfg = item.get("config") if isinstance(item.get("config"), dict) else {}
            local_addr = str(cfg.get("addr") or item.get("addr") or item.get("local_addr") or item.get("localAddr") or "").strip()
            if local_addr and target_port > 0:
                # Match "...:18900" or exact "18900"
                addr_port = local_addr.rsplit(":", 1)[-1].rstrip("/")
                if addr_port.isdigit() and addr_port != port_token:
                    continue
            try:
                norm_url = validate_public_advertise_url(pub_raw)
            except ValueError:
                continue
            if norm_url not in discovered:
                discovered.append(norm_url)
        return discovered

    def _configured_advertise_urls(self) -> list[str]:
        if not self.upload_advertise_urls_raw:
            return []
        out: list[str] = []
        for raw_item in self.upload_advertise_urls_raw.split(","):
            item = raw_item.strip()
            if item and item not in out:
                out.append(item)
        return out

    def _resolve_cpolar_bin(self) -> Path | None:
        return resolve_cpolar_binary(self.state_dir, custom_bin=self.cpolar_bin)

    def _resolve_cpolar_config_path(self) -> Path | None:
        local_cfg = self.state_dir / "cpolar.yml"
        if self.cpolar_authtoken:
            return local_cfg
        if local_cfg.is_file():
            return local_cfg
        if os.environ.get("VCAT_CPOLAR_ISOLATED_CONFIG", "").strip() != "1":
            home_cfg = Path.home() / ".cpolar" / "cpolar.yml"
            if home_cfg.is_file():
                return home_cfg
        return None

    def _is_cpolar_running(self) -> bool:
        with self._cpolar_lock:
            proc = self._cpolar_proc
            return bool(proc is not None and proc.poll() is None)

    def get_cpolar_status(self) -> dict[str, Any]:
        bin_path = self._resolve_cpolar_bin()
        version: str | None = None
        if bin_path is not None:
            key = str(bin_path)
            if self._cpolar_version_cache and self._cpolar_version_cache[0] == key:
                version = self._cpolar_version_cache[1]
            else:
                version = detect_cpolar_version(bin_path)
                self._cpolar_version_cache = (key, version)
        return {
            "installed": bin_path is not None,
            "binary_path": str(bin_path) if bin_path else None,
            "version": version,
            "enabled": bool(self.cpolar_enabled),
            "running": self._is_cpolar_running(),
            "token_configured": self._resolve_cpolar_config_path() is not None,
            "subdomain": self.cpolar_subdomain or None,
            "region": self.cpolar_region or None,
            "public_url": self._cpolar_live_url,
            "last_error": self._cpolar_last_error,
        }

    def install_cpolar_binary(self, *, download_url: str = "") -> tuple[Path, bool]:
        bin_path, newly = ensure_cpolar_binary(
            self.state_dir,
            download_url=download_url,
            custom_bin=self.cpolar_bin,
            http_client=self._cpolar_download_client,
        )
        self._cpolar_version_cache = None
        return bin_path, newly

    def _prepare_cpolar_config_file(self) -> Path:
        if self.cpolar_authtoken:
            cfg_path = self.state_dir / "cpolar.yml"
            cfg_path.write_text(f"authtoken: {self.cpolar_authtoken}\n", encoding="utf-8")
            try:
                os.chmod(cfg_path, 0o600)
            except OSError:
                pass
            return cfg_path
        existing = self._resolve_cpolar_config_path()
        if existing is not None:
            return existing
        raise ValueError("尚未配置 cpolar Authtoken，请先填写 cpolar Authtoken 后再启动隧道")

    def stop_cpolar_tunnel(self) -> None:
        self._cpolar_stop_ev.set()
        with self._cpolar_lock:
            proc = self._cpolar_proc
            thread = self._cpolar_thread
            self._cpolar_proc = None
            self._cpolar_thread = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=3.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=3.0)
        self._cpolar_live_url = None
        self._cpolar_ready_ev.clear()

    def start_cpolar_tunnel(self, *, wait_sec: float = 0.0, download_url: str = "") -> dict[str, Any]:
        self.stop_cpolar_tunnel()
        bin_path, _ = self.install_cpolar_binary(download_url=download_url)
        cfg_path = self._prepare_cpolar_config_file()
        target_port = self._actual_upload_port or self.upload_port or 18900

        cmd = [
            str(bin_path),
            "http",
            "-config",
            str(cfg_path),
            "-inspect-addr=false",
            "-log=stdout",
            "-log-level=info",
        ]
        if self.cpolar_region:
            cmd.extend(["-region", self.cpolar_region])
        if self.cpolar_subdomain:
            cmd.extend(["-subdomain", self.cpolar_subdomain])
        cmd.append(f"127.0.0.1:{target_port}")

        self._cpolar_stop_ev.clear()
        self._cpolar_ready_ev.clear()
        self._cpolar_live_url = None
        self._cpolar_last_error = None

        def _supervise() -> None:
            backoff = 2.0
            while not self._cpolar_stop_ev.is_set():
                try:
                    proc = subprocess.Popen(
                        cmd,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        bufsize=1,
                    )
                except Exception as exc:
                    self._cpolar_last_error = f"启动 cpolar 失败: {exc}"
                    self._cpolar_ready_ev.set()
                    return

                with self._cpolar_lock:
                    self._cpolar_proc = proc

                if proc.stdout is not None:
                    for raw_line in proc.stdout:
                        if self._cpolar_stop_ev.is_set():
                            break
                        line = raw_line.strip()
                        if not line:
                            continue
                        m = _CPOLAR_TUNNEL_URL_RE.search(line)
                        if m:
                            cand_url = m.group(1).strip()
                            try:
                                clean_url = validate_public_advertise_url(cand_url)
                            except ValueError:
                                continue
                            changed = clean_url != self._cpolar_live_url
                            self._cpolar_live_url = clean_url
                            self._cpolar_last_error = None
                            backoff = 2.0
                            self._cpolar_ready_ev.set()
                            if changed and self.node_secret:
                                def _sync_hb() -> None:
                                    try:
                                        self.heartbeat_once()
                                    except Exception:
                                        pass
                                threading.Thread(target=_sync_hb, daemon=True, name="cpolar-hb-sync").start()
                        elif "invalid authtoken" in line.lower() or "authentication failed" in line.lower():
                            self._cpolar_last_error = "cpolar Authtoken 认证失败，请核对后台「验证」页面的 Token"
                            self._cpolar_ready_ev.set()
                        elif line.startswith("ERRO[") and not self._cpolar_live_url:
                            safe_msg = line
                            if self.cpolar_authtoken:
                                safe_msg = safe_msg.replace(self.cpolar_authtoken, "<REDACTED>")
                            self._cpolar_last_error = safe_msg[:180]

                rc = proc.wait()
                with self._cpolar_lock:
                    if self._cpolar_proc is proc:
                        self._cpolar_proc = None
                if self._cpolar_stop_ev.is_set():
                    break
                if not self._cpolar_last_error:
                    self._cpolar_last_error = f"cpolar 隧道进程退出 (code={rc})，正在自动重连"
                self._cpolar_live_url = None
                self._cpolar_ready_ev.set()
                if self._cpolar_stop_ev.wait(backoff):
                    break
                backoff = min(15.0, backoff * 2.0)

        t = threading.Thread(target=_supervise, daemon=True, name="agent-cpolar-tunnel")
        with self._cpolar_lock:
            self._cpolar_thread = t
        t.start()

        if wait_sec > 0:
            self._cpolar_ready_ev.wait(timeout=wait_sec)
        return self.get_cpolar_status()

    def collect_network_profile(self) -> dict[str, Any]:
        endpoints: list[dict[str, Any]] = []
        seen_urls: set[str] = set()

        def _add_ep(ep: dict[str, Any] | None) -> None:
            if not ep or not ep.get("url"):
                return
            u = str(ep["url"]).rstrip("/")
            if u in seen_urls:
                return
            seen_urls.add(u)
            endpoints.append({**ep, "url": u})

        if self.upload_enabled:
            port = self._actual_upload_port or self.upload_port
            scheme = "https" if self.tls_enabled else "http"
            # Loopback endpoint (always HTTP on loopback for zero-cert same-host upload & HTTPS jump)
            if self.tls_enabled:
                if self._actual_loopback_port > 0:
                    _add_ep({"url": f"http://127.0.0.1:{self._actual_loopback_port}", "kind": "loopback", "scheme": "http"})
            elif port > 0:
                _add_ep({"url": f"http://127.0.0.1:{port}", "kind": "loopback", "scheme": "http"})

            if self._cpolar_live_url:
                _add_ep({"url": self._cpolar_live_url, "kind": "wan", "scheme": "https", "source": "cpolar_managed"})

            if self.upload_advertise_urls_raw:
                for raw_item in self.upload_advertise_urls_raw.split(","):
                    _add_ep(_parse_advertise_endpoint(raw_item))

            for cp_url in self._discover_cpolar_https_urls(port):
                _add_ep({"url": cp_url, "kind": "wan", "scheme": "https", "source": "cpolar_api"})

            if self.upload_bind not in ("127.0.0.1", "localhost", "::1") and port > 0:
                for lan_ip in _detect_lan_ips(self.server_url):
                    try:
                        net = str(ipaddress.ip_network(f"{lan_ip}/24", strict=False))
                    except ValueError:
                        net = ""
                    ep_data: dict[str, Any] = {
                        "url": f"{scheme}://{lan_ip}:{port}",
                        "kind": "lan_https" if scheme == "https" else "lan_http",
                        "scheme": scheme,
                    }
                    if net:
                        ep_data["cidr"] = net
                    _add_ep(ep_data)

        has_https_ep = any(ep.get("scheme") == "https" for ep in endpoints)
        cpolar_status = self.get_cpolar_status()
        return {
            "upload_enabled": self.upload_enabled,
            "upload_port": self._actual_upload_port or self.upload_port,
            "supports_tls": bool(self.tls_enabled or has_https_ep),
            "endpoints": endpoints,
            "advertise_urls": self._configured_advertise_urls(),
            "cpolar_api_url": self.cpolar_api_url or None,
            "cpolar": cpolar_status,
            "disk_free_bytes": self._disk_free_bytes(),
            "active_uploads": self._active_uploads,
            "max_concurrent_uploads": self.max_concurrent_uploads,
            "lan_zone": self.lan_zone,
            "mount_root": str(self.asset_dir),
            "mount_healthy": self._check_mount_healthy(),
            "storage_pool_id": self.effective_storage_pool_id,
            "storage_pool_type": self.storage_pool_type,
        }

    def _save_credentials(self) -> None:
        if not self.node_id and not self.node_secret:
            return
        self.creds_path.write_text(
            json.dumps(
                {
                    "node_id": self.node_id,
                    "node_secret": self.node_secret,
                    "node_name": self.node_name,
                    "configured_node_name": self.configured_node_name,
                    "upload_key": self.upload_key,
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        os.chmod(self.creds_path, 0o600)

    def _srv_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.node_secret}"}

    def _post_server(
        self,
        path: str,
        json_body: dict[str, Any],
        *,
        params: dict[str, Any] | None = None,
        timeout: float = 20.0,
    ) -> httpx.Response:
        if self._server_client is not None:
            return self._server_client.post(path, headers=self._srv_headers(), json=json_body, params=params)
        with httpx.Client(base_url=self.server_url, timeout=timeout, follow_redirects=False, trust_env=False, verify=self._ssl_verify()) as c:
            return c.post(path, headers=self._srv_headers(), json=json_body, params=params)

    def _get_server(self, path: str, params: dict[str, Any] | None = None) -> httpx.Response:
        if self._server_client is not None:
            return self._server_client.get(path, headers=self._srv_headers(), params=params)
        with httpx.Client(base_url=self.server_url, timeout=60, follow_redirects=False, trust_env=False, verify=self._ssl_verify()) as c:
            return c.get(path, headers=self._srv_headers(), params=params)

    def _verify_file_sha256(self, path: Path, expected_sha: str) -> bool:
        try:
            st = path.stat()
        except OSError:
            return False
        key = str(path)
        cached = self._sha_cache.get(key)
        if cached and cached[0] == st.st_size and cached[1] == st.st_mtime_ns:
            return cached[2] == expected_sha
        digest = _sha256_file_stream(path)
        self._sha_cache[key] = (st.st_size, st.st_mtime_ns, digest)
        return digest == expected_sha

    def _commit_part_to_asset_dir(self, part_path: Path, *, asset_id: str, digest: str, ext: str) -> tuple[str, Path]:
        clean_ext = (ext or ".bin").lower()
        rel_path = f"{asset_id}_{digest[:12]}{clean_ext}"
        if not is_safe_relative_path(rel_path):
            raise ValueError(f"非法相对文件名: {rel_path}")
        root = self.asset_dir.resolve()
        final_path = (root / rel_path).resolve()
        if not final_path.is_relative_to(root):
            raise ValueError("目标存储路径越界")

        # Same-SHA-256 hardlink dedup within managed_assets
        part_size = part_path.stat().st_size
        deduped = False
        suffix_pat = f"_{digest[:12]}{clean_ext}"
        for existing in root.iterdir():
            if existing == final_path or not existing.is_file() or not existing.name.endswith(suffix_pat):
                continue
            try:
                if existing.stat().st_size == part_size and self._verify_file_sha256(existing, digest):
                    tmp_link = self.upload_tmp_dir / f".hl_{asset_id}_{secrets.token_hex(4)}"
                    os.link(existing, tmp_link)
                    os.replace(tmp_link, final_path)
                    part_path.unlink(missing_ok=True)
                    deduped = True
                    break
            except OSError:
                continue

        if not deduped:
            os.replace(part_path, final_path)

        st = final_path.stat()
        self._sha_cache[str(final_path)] = (st.st_size, st.st_mtime_ns, digest)
        return rel_path, final_path

    def _execute_gc_tasks(self, gc_tasks: list[dict[str, Any]]) -> None:
        if not gc_tasks:
            return
        root = self.asset_dir.resolve()
        for task in gc_tasks:
            if not isinstance(task, dict):
                continue
            rid = str(task.get("replica_id") or "").strip()
            rel = str(task.get("relative_path") or "").strip()
            unlink_file = bool(task.get("unlink_file", True))
            if unlink_file and is_safe_relative_path(rel):
                target = (root / rel).resolve()
                if target.is_relative_to(root):
                    try:
                        target.unlink(missing_ok=True)
                        self._sha_cache.pop(str(target), None)
                    except OSError:
                        continue
            if rid and rid not in self._pending_gc_deleted:
                self._pending_gc_deleted.append(rid)

    def probe_promoter_identity(self) -> dict[str, Any]:
        identity = detect_local_promoter_state(provider=self.provider, data_home=self.data_home)
        self.last_promoter_identity = identity
        return identity

    def _sync_promoter_response(self, data: dict[str, Any], logger: logging.Logger | None = None) -> None:
        self.promoter_activated = bool(data.get("promoter_activated", False))
        self.promoter_account_id = data.get("promoter_account_id")
        self.promoter_account_label = data.get("promoter_account_label")
        self.activation_url = data.get("activation_url")
        active = self.last_promoter_identity.get("active_account") if isinstance(self.last_promoter_identity, dict) else None
        ext_uid = active.get("external_user_id") if isinstance(active, dict) else None
        label = self.promoter_account_label or (active.get("display_label") if isinstance(active, dict) else None)
        sig = (ext_uid, label, self.promoter_activated)
        if ext_uid and sig != self._last_logged_promoter_sig:
            self._last_logged_promoter_sig = sig
            msg = (
                f"当前渠道推广器账号：{label}（ID: {ext_uid}）· "
                + ("已激活" if self.promoter_activated else f"尚未在获客空间激活，请前往 {self.server_url}{self.activation_url or '/#ops-accounts'} 点击激活并导入")
            )
            if logger:
                logger.info(msg)
            else:
                print(msg, flush=True)

    def register(self, pair_code: str, node_name: str) -> dict[str, Any]:
        identity = self.probe_promoter_identity()
        net_profile = self.collect_network_profile()
        reg_body: dict[str, Any] = {
            "pair_code": pair_code,
            "node_name": node_name,
            "vcat_version": "3.1.0",
            "promoter_identity": identity,
            "network_profile": net_profile,
            "mount_root": str(self.asset_dir),
            "mount_healthy": net_profile["mount_healthy"],
            "lan_zone": self.lan_zone,
        }
        if self.storage_pool_id:
            reg_body["storage_pool_id"] = self.storage_pool_id
            reg_body["storage_pool_type"] = self.storage_pool_type
        if self._server_client is not None:
            resp = self._server_client.post("/internal/agents/register", json=reg_body)
        else:
            with httpx.Client(base_url=self.server_url, timeout=20, follow_redirects=False, trust_env=False, verify=self._ssl_verify()) as c:
                resp = c.post("/internal/agents/register", json=reg_body)
        resp.raise_for_status()
        data = resp.json()
        self.node_id = data["node_id"]
        self.node_secret = data["node_secret"]
        if data.get("upload_key"):
            self.upload_key = str(data["upload_key"])
        self.node_name = str(data.get("node_name") or node_name).strip()
        self.configured_node_name = str(node_name or self.node_name).strip()
        self._pending_name_sync = False
        self._sync_promoter_response(data)
        self._save_credentials()
        return data

    def _mcp_post(self, payload: dict[str, Any], notification: bool = False, timeout: float = 30.0) -> dict[str, Any]:
        headers = {
            "Authorization": f"Bearer {self.mcp_token}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self._mcp_session_id and payload.get("method") != "initialize":
            headers["Mcp-Session-Id"] = self._mcp_session_id
        if self._mcp_client is not None:
            resp = self._mcp_client.post(self.mcp_url, headers=headers, json=payload)
        else:
            with httpx.Client(timeout=timeout, follow_redirects=False, trust_env=False) as c:
                resp = c.post(self.mcp_url, headers=headers, json=payload)
        sid = resp.headers.get("Mcp-Session-Id") or resp.headers.get("mcp-session-id")
        if sid:
            self._mcp_session_id = sid
        resp.raise_for_status()
        if notification:
            return {}
        return _parse_mcp_response(resp.headers.get("Content-Type", ""), resp.text)

    def probe_local_mcp(self) -> tuple[bool, dict[str, Any]]:
        parsed = urlparse(self.mcp_url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        if self._mcp_client is None:
            port_open = _probe_tcp_port(host, port, timeout=0.6)
        else:
            port_open = True
        self.last_mcp_port_open = port_open
        if not port_open:
            self._mcp_session_id = None
            self.last_mcp_ready = False
            self.last_mcp_tool_count = 0
            self.last_mcp_error = f"本地 {port} 端口未监听，MCP 未启动"
            return False, {
                "mcp_port": port,
                "mcp_port_open": False,
                "mcp_ready": False,
                "mcp_error": self.last_mcp_error,
                "tool_count": 0,
            }
        try:
            self._mcp_session_id = None
            self._req_id += 1
            init = self._mcp_post(
                {
                    "jsonrpc": "2.0",
                    "id": self._req_id,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {},
                        "clientInfo": {"name": "vcat-agent", "version": AGENT_VERSION},
                    },
                }
            )
            self._mcp_post({"jsonrpc": "2.0", "method": "notifications/initialized"}, notification=True)
            self._req_id += 1
            tl = self._mcp_post({"jsonrpc": "2.0", "id": self._req_id, "method": "tools/list", "params": {}})
            tools = (tl.get("result") or {}).get("tools") or []
            self.last_mcp_ready = True
            self.last_mcp_error = None
            self.last_mcp_tool_count = len(tools)
            info = (init.get("result") or {}).get("serverInfo") or {}
            return True, {
                "mcp_port": port,
                "mcp_port_open": True,
                "mcp_ready": True,
                "mcp_error": None,
                "tool_count": len(tools),
                "server_version": info.get("version", "3.1.0"),
            }
        except httpx.HTTPStatusError as exc:
            self._mcp_session_id = None
            self.last_mcp_ready = False
            self.last_mcp_tool_count = 0
            code = exc.response.status_code if exc.response is not None else 0
            self.last_mcp_error = f"MCP 令牌校验失败 (HTTP {code})" if code in (401, 403) else f"MCP 服务返回异常 (HTTP {code})"
            return False, {
                "mcp_port": port,
                "mcp_port_open": True,
                "mcp_ready": False,
                "mcp_error": self.last_mcp_error,
                "tool_count": 0,
            }
        except httpx.TimeoutException:
            self._mcp_session_id = None
            self.last_mcp_ready = False
            self.last_mcp_tool_count = 0
            self.last_mcp_error = "MCP 服务响应超时"
            return False, {
                "mcp_port": port,
                "mcp_port_open": True,
                "mcp_ready": False,
                "mcp_error": self.last_mcp_error,
                "tool_count": 0,
            }
        except Exception as exc:
            self._mcp_session_id = None
            self.last_mcp_ready = False
            self.last_mcp_tool_count = 0
            self.last_mcp_error = f"MCP 连接异常: {str(exc)[:100]}"
            return False, {
                "mcp_port": port,
                "mcp_port_open": port_open,
                "mcp_ready": False,
                "mcp_error": self.last_mcp_error,
                "tool_count": 0,
            }

    def heartbeat_once(self) -> dict[str, Any]:
        ready, caps = self.probe_local_mcp()
        identity = self.probe_promoter_identity()
        net_profile = self.collect_network_profile()
        ack_gc = list(self._pending_gc_deleted)
        caps = {
            **caps,
            "agent_version": AGENT_VERSION,
            "supports_self_upgrade": True,
            "supports_storage_config": True,
            "supports_network_config": True,
            "supports_cpolar_managed": True,
            "advertise_urls": net_profile.get("advertise_urls") or [],
            "cpolar_api_url": self.cpolar_api_url or None,
            "cpolar": net_profile.get("cpolar"),
            "channel": "long_poll" if self.poll_wait > 0 else "short_poll",
            "os_platform": platform.system().lower(),
            "pid": os.getpid(),
            "agent_home": str(Path(__file__).resolve().parent),
            "asset_dir": str(self.asset_dir),
            "cache_dir": str(self.cache_dir),
            "media_upload_enabled": self.upload_enabled,
        }
        payload: dict[str, Any] = {
            "mcp_ready": ready,
            "vcat_version": caps.get("server_version", "3.1.0"),
            "capabilities": caps,
            "promoter_identity": identity,
            "network_profile": net_profile,
            "mount_root": str(self.asset_dir),
            "mount_healthy": net_profile["mount_healthy"],
            "lan_zone": self.lan_zone,
            "gc_deleted_replicas": ack_gc,
        }
        if self.storage_pool_id:
            payload["storage_pool_id"] = self.storage_pool_id
            payload["storage_pool_type"] = self.storage_pool_type
        if self._pending_name_sync and self.node_name:
            payload["node_name"] = self.node_name
        resp = self._post_server("/internal/agents/heartbeat", payload)
        resp.raise_for_status()
        data = resp.json()
        if ack_gc:
            ack_set = set(ack_gc)
            self._pending_gc_deleted = [rid for rid in self._pending_gc_deleted if rid not in ack_set]
        srv_name = str(data.get("node_name") or "").strip()
        changed = False
        if self._pending_name_sync:
            self._pending_name_sync = False
            changed = True
        if srv_name and srv_name != self.node_name:
            self.node_name = srv_name
            changed = True
        new_upk = str(data.get("upload_key") or "").strip()
        if new_upk and new_upk != self.upload_key:
            self.upload_key = new_upk
            changed = True
        self._sync_promoter_response(data, logger=logging.getLogger("vcat_agent") if logging.getLogger("vcat_agent").handlers else None)
        if changed and self.node_secret:
            self._save_credentials()
        if data.get("gc_tasks"):
            self._execute_gc_tasks(data["gc_tasks"])
        return data

    def _load_receipts(self) -> dict[str, Any]:
        if not self.receipts_path.is_file():
            return {}
        try:
            return json.loads(self.receipts_path.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def _save_receipt(self, action_id: str, result: dict[str, Any]) -> None:
        receipts = self._load_receipts()
        receipts[action_id] = {**result, "saved_at": datetime.now(timezone.utc).isoformat()}
        self.receipts_path.write_text(json.dumps(receipts, ensure_ascii=False, indent=2), encoding="utf-8")

    def _report_replica_best_effort(self, body: dict[str, Any]) -> None:
        try:
            resp = self._post_server("/internal/agents/replicas/report", body, timeout=15.0)
            resp.raise_for_status()
        except Exception:
            pass

    def _download_from_peer_to_managed(
        self,
        *,
        asset_id: str,
        expected_sha: str,
        filename: str,
        peer_sources: list[dict[str, Any]],
        job_id: str | None = None,
    ) -> tuple[str, Path, float]:
        ext = Path(filename or "").suffix.lower() or ".bin"
        last_err: Exception | None = None
        for src in peer_sources:
            url = str(src.get("url") or "").strip()
            ticket = str(src.get("ticket") or "").strip()
            if not url or not ticket:
                continue
            part_path = self.upload_tmp_dir / f"pull_{asset_id}_{secrets.token_hex(6)}.part"
            t0 = time.monotonic()
            try:
                h = hashlib.sha256()
                total = 0
                with httpx.Client(timeout=300.0, follow_redirects=False, trust_env=False, verify=self._ssl_verify()) as client:
                    with client.stream("GET", url, headers={"X-Read-Ticket": ticket}) as resp:
                        resp.raise_for_status()
                        with open(part_path, "wb") as out:
                            for chunk in resp.iter_bytes(chunk_size=_CHUNK_BYTES):
                                if not chunk:
                                    continue
                                out.write(chunk)
                                h.update(chunk)
                                total += len(chunk)
                digest = h.hexdigest()
                if expected_sha and digest != expected_sha:
                    part_path.unlink(missing_ok=True)
                    raise ValueError(f"Peer 副本拉取 SHA-256 不匹配: {asset_id}")
                elapsed = max(0.001, time.monotonic() - t0)
                mbps = round((total / (1024.0 * 1024.0)) / elapsed, 2)
                rel_path, final_path = self._commit_part_to_asset_dir(
                    part_path, asset_id=asset_id, digest=digest, ext=ext
                )
                self.peer_pull_downloads += 1
                self._report_replica_best_effort(
                    {
                        "asset_id": asset_id,
                        "storage_pool_id": self.effective_storage_pool_id,
                        "relative_path": rel_path,
                        "sha256": digest,
                        "bytes": total,
                        "status": "ready",
                        "job_id": job_id,
                        "transfer_mbps": mbps,
                    }
                )
                return rel_path, final_path, mbps
            except Exception as exc:
                part_path.unlink(missing_ok=True)
                last_err = exc
                continue
        raise RuntimeError(f"无法从任何对等节点拉取资产副本 {asset_id}: {last_err}")

    def _stage_media(self, action_id: str, media_refs: list[dict[str, Any]]) -> dict[str, str]:
        mapping: dict[str, str] = {}
        root = self.asset_dir.resolve()
        for ref in media_refs:
            asset_id = str(ref["asset_id"])
            expected = str(ref["sha256"])
            filename = str(ref.get("filename") or f"{asset_id}.bin")
            ext = Path(filename).suffix.lower() or ".bin"
            res_mode = str(ref.get("resolution_mode") or "server_pull")
            peer_sources = ref.get("peer_sources") if isinstance(ref.get("peer_sources"), list) else []

            if res_mode == "local_direct":
                rel_path = str(ref.get("relative_path") or "").strip()
                if rel_path and is_safe_relative_path(rel_path):
                    candidate = (root / rel_path).resolve()
                elif ref.get("local_path"):
                    candidate = Path(str(ref["local_path"])).resolve()
                else:
                    raise ValueError(f"local_direct 缺少有效本地路径: {asset_id}")
                if not candidate.is_relative_to(root):
                    raise ValueError(f"拒绝访问受管资产目录外路径: {candidate}")
                if candidate.is_file() and (not expected or self._verify_file_sha256(candidate, expected)):
                    self.local_direct_hits += 1
                    mapping[f"$ASSET:{asset_id}"] = str(candidate)
                    continue
                # Local replica missing or corrupted -> report missing and self-heal via peer_sources if available
                self._report_replica_best_effort(
                    {
                        "asset_id": asset_id,
                        "storage_pool_id": self.effective_storage_pool_id,
                        "relative_path": rel_path,
                        "sha256": expected,
                        "status": "missing",
                        "error_message": "本地受管资产文件缺失或哈希校验失败",
                    }
                )
                if peer_sources:
                    _, healed_path, _ = self._download_from_peer_to_managed(
                        asset_id=asset_id,
                        expected_sha=expected,
                        filename=filename,
                        peer_sources=peer_sources,
                    )
                    mapping[f"$ASSET:{asset_id}"] = str(healed_path)
                    continue
                raise FileNotFoundError(f"本机受管资产副本缺失且无可达热备源: {asset_id}")

            if res_mode == "peer_pull":
                _, pulled_path, _ = self._download_from_peer_to_managed(
                    asset_id=asset_id,
                    expected_sha=expected,
                    filename=filename,
                    peer_sources=peer_sources,
                )
                mapping[f"$ASSET:{asset_id}"] = str(pulled_path)
                continue

            # Legacy default: server_pull into media_cache/
            target = (self.cache_dir / f"{asset_id}_{expected[:12]}{ext}").resolve()
            if target.is_file() and self._verify_file_sha256(target, expected):
                mapping[f"$ASSET:{asset_id}"] = str(target)
                continue
            resp = self._get_server(f"/internal/agents/assets/{asset_id}", params={"action_id": action_id})
            resp.raise_for_status()
            digest = hashlib.sha256(resp.content).hexdigest()
            if digest != expected:
                raise ValueError(f"媒体文件校验失败(SHA-256不匹配): {asset_id}")
            tmp = self.cache_dir / f".dl_{asset_id}_{secrets.token_hex(4)}.part"
            tmp.write_bytes(resp.content)
            os.replace(tmp, target)
            st = target.stat()
            self._sha_cache[str(target)] = (st.st_size, st.st_mtime_ns, digest)
            self.server_pull_downloads += 1
            mapping[f"$ASSET:{asset_id}"] = str(target)
        return mapping

    def _handle_internal_push_replica(self, args: dict[str, Any]) -> dict[str, Any]:
        asset_id = str(args.get("asset_id") or "")
        rel_path = str(args.get("source_relative_path") or "")
        filename = str(args.get("filename") or rel_path or f"{asset_id}.mp4")
        expected_sha = str(args.get("sha256") or "")
        target_node_id = str(args.get("target_node_id") or "")
        target_pool_id = str(args.get("target_pool_id") or "")
        target_url = str(args.get("target_url") or "")
        upload_ticket = str(args.get("upload_ticket") or "")
        job_id = args.get("job_id")

        root = self.asset_dir.resolve()
        if not is_safe_relative_path(rel_path):
            raise ValueError(f"非法源副本相对路径: {rel_path}")
        src_path = (root / rel_path).resolve()
        if not src_path.is_relative_to(root) or not src_path.is_file():
            raise FileNotFoundError(f"源副本文件不存在: {rel_path}")
        if expected_sha and not self._verify_file_sha256(src_path, expected_sha):
            raise ValueError(f"源副本文件哈希校验失败: {rel_path}")

        file_size = src_path.stat().st_size

        def _stream_file():
            with open(src_path, "rb") as fh:
                while True:
                    chunk = fh.read(_CHUNK_BYTES)
                    if not chunk:
                        break
                    yield chunk

        t0 = time.monotonic()
        try:
            with httpx.Client(timeout=300.0, follow_redirects=False, trust_env=False, verify=self._ssl_verify()) as client:
                resp = client.post(
                    target_url,
                    headers={
                        "X-Upload-Ticket": upload_ticket,
                        "X-Filename": quote(filename, safe=""),
                        "Content-Type": "application/octet-stream",
                        "Content-Length": str(file_size),
                    },
                    content=_stream_file(),
                )
            resp.raise_for_status()
            receipt = resp.json()
            elapsed = max(0.001, time.monotonic() - t0)
            mbps = round((file_size / (1024.0 * 1024.0)) / elapsed, 2)
            self._post_server(
                "/internal/agents/replicas/report",
                {
                    "asset_id": asset_id,
                    "storage_pool_id": target_pool_id,
                    "target_node_id": target_node_id,
                    "relative_path": str(receipt.get("relative_path") or ""),
                    "sha256": str(receipt.get("sha256") or expected_sha),
                    "bytes": int(receipt.get("bytes") or file_size),
                    "status": "ready",
                    "job_id": job_id,
                    "transfer_mbps": mbps,
                    "commit_receipt": receipt,
                },
                timeout=20.0,
            ).raise_for_status()
            return {"ok": True, "status": "SUCCEEDED", "payload": {"commit_receipt": receipt, "transfer_mbps": mbps}, "error_message": None}
        except Exception as exc:
            self._report_replica_best_effort(
                {
                    "asset_id": asset_id,
                    "storage_pool_id": target_pool_id,
                    "target_node_id": target_node_id,
                    "status": "failed",
                    "job_id": job_id,
                    "error_message": str(exc),
                }
            )
            return {"ok": False, "status": "FAILED", "payload": None, "error_message": str(exc)}

    def _handle_internal_pull_replica(self, args: dict[str, Any]) -> dict[str, Any]:
        asset_id = str(args.get("asset_id") or "")
        filename = str(args.get("filename") or f"{asset_id}.mp4")
        expected_sha = str(args.get("sha256") or "")
        source_url = str(args.get("source_url") or "")
        read_ticket = str(args.get("read_ticket") or "")
        job_id = args.get("job_id")
        try:
            rel_path, _, mbps = self._download_from_peer_to_managed(
                asset_id=asset_id,
                expected_sha=expected_sha,
                filename=filename,
                peer_sources=[{"url": source_url, "ticket": read_ticket}],
                job_id=job_id,
            )
            return {"ok": True, "status": "SUCCEEDED", "payload": {"relative_path": rel_path, "transfer_mbps": mbps}, "error_message": None}
        except Exception as exc:
            self._report_replica_best_effort(
                {
                    "asset_id": asset_id,
                    "storage_pool_id": self.effective_storage_pool_id,
                    "status": "failed",
                    "job_id": job_id,
                    "error_message": str(exc),
                }
            )
            return {"ok": False, "status": "FAILED", "payload": None, "error_message": str(exc)}

    def _handle_internal_probe_peers(self, args: dict[str, Any]) -> dict[str, Any]:
        peers = args.get("peers") if isinstance(args.get("peers"), list) else []
        results: list[dict[str, Any]] = []
        with httpx.Client(timeout=2.5, follow_redirects=False, trust_env=False, verify=self._ssl_verify()) as client:
            for peer in peers:
                dst_id = str(peer.get("node_id") or "").strip()
                if not dst_id or dst_id == self.node_id:
                    continue
                ticket = str(peer.get("probe_ticket") or "").strip()
                eps = peer.get("endpoints") if isinstance(peer.get("endpoints"), list) else []
                # Prefer LAN endpoints before WAN endpoints
                ordered = sorted(
                    [e for e in eps if isinstance(e, dict) and e.get("url") and e.get("kind") != "loopback"],
                    key=lambda e: 0 if str(e.get("kind") or "").startswith("lan") else 1,
                )
                best: dict[str, Any] = {
                    "dst_node_id": dst_id,
                    "reachable": False,
                    "link_type": "none",
                    "best_url": None,
                    "rtt_ms": None,
                }
                for ep in ordered:
                    base = str(ep["url"]).rstrip("/")
                    kind = str(ep.get("kind") or "")
                    t0 = time.monotonic()
                    try:
                        resp = client.get(f"{base}/agent-media/ping", headers={"X-Probe-Ticket": ticket})
                        if resp.status_code == 200:
                            rtt_ms = round((time.monotonic() - t0) * 1000.0, 2)
                            best = {
                                "dst_node_id": dst_id,
                                "reachable": True,
                                "link_type": "lan" if kind.startswith("lan") else "wan",
                                "best_url": base,
                                "rtt_ms": rtt_ms,
                            }
                            break
                    except Exception:
                        continue
                results.append(best)
        try:
            self._post_server("/internal/agents/link-metrics/report", {"results": results}, timeout=15.0).raise_for_status()
        except Exception:
            pass
        return {"ok": True, "status": "SUCCEEDED", "payload": {"probed": len(results), "results": results}, "error_message": None}

    def _persist_env_updates(self, updates: dict[str, str], *, only_if_missing: bool = False) -> None:
        custom_env = getattr(self, "env_path", None)
        env_path = Path(custom_env).expanduser().resolve() if custom_env else (self.state_dir / "vcat_agent.env")
        env_path.parent.mkdir(parents=True, exist_ok=True)
        existing_lines: list[str] = []
        seen: set[str] = set()
        if env_path.is_file():
            for raw_line in env_path.read_text(encoding="utf-8").splitlines():
                stripped = raw_line.strip()
                if stripped and not stripped.startswith("#") and "=" in stripped:
                    k = stripped.split("=", 1)[0].strip()
                    if k in updates:
                        seen.add(k)
                        if only_if_missing:
                            existing_lines.append(raw_line)
                        else:
                            existing_lines.append(f"{k}={updates[k]}")
                        continue
                existing_lines.append(raw_line)
        for k, v in updates.items():
            if k not in seen:
                existing_lines.append(f"{k}={v}")
        env_path.write_text("\n".join(existing_lines).rstrip() + "\n", encoding="utf-8")
        try:
            os.chmod(env_path, 0o600)
        except OSError:
            pass
        for k, v in updates.items():
            if not only_if_missing or k not in os.environ:
                os.environ[k] = v

    def _handle_internal_update_storage_config(self, args: dict[str, Any]) -> dict[str, Any]:
        raw_dir = str(args.get("asset_dir") or args.get("mount_root") or "").strip()
        migrate_existing = bool(args.get("migrate_existing", True))
        new_dir = validate_storage_dir_path(raw_dir)
        old_dir = self.asset_dir.resolve()

        # Create directory & verify real write permission before mutating state
        try:
            new_dir.mkdir(parents=True, exist_ok=True)
            new_tmp = new_dir / ".upload_tmp"
            new_tmp.mkdir(parents=True, exist_ok=True)
            probe = new_dir / f".write_probe_{os.getpid()}_{secrets.token_hex(4)}"
            probe.write_bytes(b"ok")
            probe.unlink(missing_ok=True)
        except OSError as exc:
            raise RuntimeError(f"无法创建或写入目标保存目录 {new_dir}: {exc}") from exc

        migrated = 0
        if migrate_existing and new_dir != old_dir and old_dir.is_dir():
            for item in list(old_dir.iterdir()):
                if not item.is_file() or item.name.startswith("."):
                    continue
                if not is_safe_relative_path(item.name):
                    continue
                dst = (new_dir / item.name).resolve()
                if not dst.is_relative_to(new_dir):
                    continue
                if dst.exists():
                    continue
                try:
                    os.replace(item, dst)
                    migrated += 1
                except OSError:
                    # Cross-filesystem copy with SHA-256 verification
                    src_sha = _sha256_file_stream(item)
                    part = new_tmp / f".mig_{item.name}_{secrets.token_hex(4)}.part"
                    h = hashlib.sha256()
                    with open(item, "rb") as src_fh, open(part, "wb") as dst_fh:
                        while True:
                            buf = src_fh.read(_CHUNK_BYTES)
                            if not buf:
                                break
                            dst_fh.write(buf)
                            h.update(buf)
                    if h.hexdigest() != src_sha:
                        part.unlink(missing_ok=True)
                        raise RuntimeError(f"跨盘迁移文件校验失败: {item.name}")
                    os.replace(part, dst)
                    item.unlink(missing_ok=True)
                    migrated += 1

        self.asset_dir = new_dir
        self.upload_tmp_dir = new_dir / ".upload_tmp"
        self._sha_cache.clear()
        self._persist_env_updates({"VCAT_ASSET_STORAGE_DIR": str(new_dir)}, only_if_missing=False)
        return {
            "ok": True,
            "status": "SUCCEEDED",
            "payload": {
                "mount_root": str(new_dir),
                "previous_mount_root": str(old_dir),
                "migrated_files": migrated,
                "disk_free_bytes": self._disk_free_bytes(),
                "mount_healthy": True,
            },
            "error_message": None,
        }

    def _handle_internal_update_network_config(self, args: dict[str, Any]) -> dict[str, Any]:
        env_updates: dict[str, str] = {}

        if "advertise_urls" in args and args.get("advertise_urls") is not None:
            raw_urls = args.get("advertise_urls")
            if isinstance(raw_urls, str):
                candidates = [x.strip() for x in re.split(r"[\n,]+", raw_urls) if x.strip()]
            elif isinstance(raw_urls, list):
                candidates = [str(x).strip() for x in raw_urls if str(x).strip()]
            else:
                raise ValueError("advertise_urls 参数格式无效")
            normalized: list[str] = []
            for item in candidates:
                clean = validate_public_advertise_url(item)
                if clean not in normalized:
                    normalized.append(clean)
            if len(normalized) > 5:
                raise ValueError("最多允许配置 5 个公网直连地址")
            self.upload_advertise_urls_raw = ",".join(normalized)
            env_updates["VCAT_UPLOAD_ADVERTISE_URLS"] = self.upload_advertise_urls_raw

        if "lan_zone" in args:
            raw_zone = args.get("lan_zone")
            if raw_zone is None or str(raw_zone).strip() == "":
                self.lan_zone = None
                env_updates["VCAT_LAN_ZONE"] = ""
            else:
                clean_zone = str(raw_zone).strip()
                if len(clean_zone) > 64 or any(ch in clean_zone for ch in ("\r", "\n", "\x00")):
                    raise ValueError("lan_zone 长度不能超过 64 且不能包含控制字符")
                self.lan_zone = clean_zone
                env_updates["VCAT_LAN_ZONE"] = clean_zone

        if "cpolar_api_url" in args:
            raw_cp = args.get("cpolar_api_url")
            clean_cp = validate_cpolar_api_url("" if raw_cp is None else str(raw_cp))
            self.cpolar_api_url = clean_cp
            env_updates["VCAT_CPOLAR_API_URL"] = clean_cp

        cpolar_cfg_changed = False
        if "cpolar_authtoken" in args and args.get("cpolar_authtoken") is not None:
            raw_tok = str(args.get("cpolar_authtoken") or "").strip()
            if raw_tok:
                if len(raw_tok) > 256 or any(ch in raw_tok for ch in ("\r", "\n", "\x00", " ", "\t")):
                    raise ValueError("cpolar Authtoken 格式无效")
                self.cpolar_authtoken = raw_tok
                env_updates["VCAT_CPOLAR_AUTHTOKEN"] = raw_tok
                cpolar_cfg_changed = True

        if "cpolar_subdomain" in args:
            raw_sub = "" if args.get("cpolar_subdomain") is None else str(args.get("cpolar_subdomain")).strip()
            if raw_sub and not _CPOLAR_SUBDOMAIN_RE.fullmatch(raw_sub):
                raise ValueError("cpolar 固定子域名仅允许字母、数字与连字符")
            if raw_sub != self.cpolar_subdomain:
                self.cpolar_subdomain = raw_sub
                cpolar_cfg_changed = True
            env_updates["VCAT_CPOLAR_SUBDOMAIN"] = raw_sub

        if "cpolar_region" in args:
            raw_reg = "" if args.get("cpolar_region") is None else str(args.get("cpolar_region")).strip().lower()
            if raw_reg and not _CPOLAR_REGION_RE.fullmatch(raw_reg):
                raise ValueError("cpolar 区域标识格式无效（例如 cn_top / cn_vip）")
            if raw_reg != self.cpolar_region:
                self.cpolar_region = raw_reg
                cpolar_cfg_changed = True
            env_updates["VCAT_CPOLAR_REGION"] = raw_reg

        if "cpolar_enabled" in args and args.get("cpolar_enabled") is not None:
            want_enabled = bool(args.get("cpolar_enabled"))
            if want_enabled != self.cpolar_enabled:
                self.cpolar_enabled = want_enabled
                cpolar_cfg_changed = True
            env_updates["VCAT_CPOLAR_ENABLED"] = "1" if want_enabled else "0"

        if env_updates:
            self._persist_env_updates(env_updates, only_if_missing=False)

        cpolar_newly_installed = False
        cpolar_dl_url = str(args.get("cpolar_download_url") or "").strip()
        if bool(args.get("install_cpolar", False)) or self.cpolar_enabled:
            _, cpolar_newly_installed = self.install_cpolar_binary(download_url=cpolar_dl_url)

        if self.cpolar_enabled:
            if cpolar_cfg_changed or not self._is_cpolar_running():
                wait_sec = max(0.5, min(20.0, float(args.get("cpolar_wait_sec", 10.0))))
                self.start_cpolar_tunnel(wait_sec=wait_sec, download_url=cpolar_dl_url)
        elif "cpolar_enabled" in args and args.get("cpolar_enabled") is False:
            self.stop_cpolar_tunnel()

        net_profile = self.collect_network_profile()
        return {
            "ok": True,
            "status": "SUCCEEDED",
            "payload": {
                "advertise_urls": net_profile.get("advertise_urls") or [],
                "lan_zone": self.lan_zone,
                "cpolar_api_url": self.cpolar_api_url or None,
                "cpolar": net_profile.get("cpolar"),
                "cpolar_newly_installed": cpolar_newly_installed,
                "network_profile": net_profile,
            },
            "error_message": None,
        }

    def _handle_internal_self_upgrade(self, args: dict[str, Any]) -> dict[str, Any]:
        target_version = str(args.get("target_version") or "").strip()
        package_path = str(args.get("package_path") or "/internal/agents/package").strip()
        expected_sha = str(args.get("expected_sha256") or "").strip().lower()
        should_restart = bool(args.get("restart", True))
        if not package_path.startswith("/internal/agents/"):
            raise ValueError("拒绝从非官方内部路径下载 Agent 升级包")

        resp = self._get_server(package_path)
        resp.raise_for_status()
        new_code = resp.content
        if len(new_code) < 1024:
            raise ValueError("升级包内容异常过短，已中止升级")
        actual_sha = hashlib.sha256(new_code).hexdigest()
        header_sha = (resp.headers.get("X-Package-Sha256") or "").strip().lower()
        if expected_sha and actual_sha != expected_sha:
            raise ValueError("Agent 升级包 SHA-256 与预期不匹配，已中止升级")
        if header_sha and actual_sha != header_sha:
            raise ValueError("Agent 升级包 SHA-256 与响应头不匹配，已中止升级")

        # Compile check before overwriting current script
        compile(new_code.decode("utf-8"), "vcat_agent.py", "exec")

        if self.upgrade_target_path is not None:
            target_file = Path(self.upgrade_target_path).resolve()
        else:
            home_env = (os.environ.get("ACQ_VCAT_AGENT_HOME") or "").strip()
            app_dir = Path(home_env).expanduser().resolve() if home_env else Path(__file__).resolve().parent
            target_file = app_dir / "vcat_agent.py"

        target_file.parent.mkdir(parents=True, exist_ok=True)
        if target_file.is_file():
            backup_file = target_file.with_suffix(".py.bak")
            shutil.copy2(target_file, backup_file)
        tmp_file = target_file.parent / f".vcat_agent_upgrade_{secrets.token_hex(4)}.tmp"
        tmp_file.write_bytes(new_code)
        try:
            os.chmod(tmp_file, 0o755)
        except OSError:
            pass
        os.replace(tmp_file, target_file)

        # Ensure new media upload defaults exist without overwriting user-customized values or tokens
        self._persist_env_updates(
            {
                "VCAT_UPLOAD_ENABLED": "1",
                "VCAT_UPLOAD_PORT": str(self.upload_port or 18900),
            },
            only_if_missing=True,
        )

        # Optionally install standalone cpolar binary during Agent upgrade (best-effort, non-fatal if offline)
        install_cpolar = bool(args.get("install_cpolar", True))
        cpolar_dl_url = str(args.get("cpolar_download_url") or "").strip()
        cpolar_newly_installed = False
        cpolar_bin_path: str | None = None
        cpolar_install_error: str | None = None
        if install_cpolar:
            try:
                cp_bin, cpolar_newly_installed = self.install_cpolar_binary(download_url=cpolar_dl_url)
                cpolar_bin_path = str(cp_bin)
            except Exception as exc:
                cpolar_install_error = str(exc)[:200]
        else:
            existing_cp = self._resolve_cpolar_bin()
            cpolar_bin_path = str(existing_cp) if existing_cp else None

        if should_restart:
            def _delayed_restart() -> None:
                time.sleep(1.2)
                self.stop_cpolar_tunnel()
                os._exit(0)

            threading.Thread(target=_delayed_restart, daemon=True, name="agent-self-restart").start()

        return {
            "ok": True,
            "status": "SUCCEEDED",
            "payload": {
                "previous_version": AGENT_VERSION,
                "upgraded_to": target_version or "latest",
                "sha256": actual_sha,
                "target_path": str(target_file),
                "restarting": should_restart,
                "cpolar_installed": bool(cpolar_bin_path),
                "cpolar_newly_installed": cpolar_newly_installed,
                "cpolar_binary_path": cpolar_bin_path,
                "cpolar_install_error": cpolar_install_error,
            },
            "error_message": None,
        }

    def start_media_server(self) -> list[ThreadingHTTPServer]:
        if not self.upload_enabled:
            return []
        if self._media_servers:
            return self._media_servers
        servers = _start_agent_media_servers(self)
        self._media_servers = servers
        self.media_server_running = bool(servers)
        return servers

    def stop_media_server(self) -> None:
        for srv in self._media_servers:
            try:
                srv.shutdown()
                srv.server_close()
            except Exception:
                pass
        self._media_servers = []
        self.media_server_running = False

    def poll_once(self) -> bool:
        if self.poll_wait > 0:
            resp = self._post_server(
                "/internal/agents/poll",
                {},
                params={"wait": self.poll_wait},
                timeout=max(30.0, self.poll_wait + 15.0),
            )
        else:
            resp = self._post_server("/internal/agents/poll", {})
        resp.raise_for_status()
        cmd = resp.json().get("command")
        if not cmd:
            return False

        action_id = str(cmd["action_id"])
        receipts = self._load_receipts()
        if action_id in receipts:
            self._post_server(f"/internal/agents/commands/{action_id}/result", receipts[action_id]).raise_for_status()
            return True

        tool_name = str(cmd["tool_name"])
        if tool_name in INTERNAL_MEDIA_TOOLS:
            try:
                cargs = cmd.get("arguments") or {}
                if tool_name == "internal_push_replica":
                    res = self._handle_internal_push_replica(cargs)
                elif tool_name == "internal_pull_replica":
                    res = self._handle_internal_pull_replica(cargs)
                elif tool_name == "internal_update_storage_config":
                    res = self._handle_internal_update_storage_config(cargs)
                elif tool_name == "internal_update_network_config":
                    res = self._handle_internal_update_network_config(cargs)
                elif tool_name == "internal_self_upgrade":
                    res = self._handle_internal_self_upgrade(cargs)
                else:
                    res = self._handle_internal_probe_peers(cargs)
            except Exception as exc:
                res = {"ok": False, "status": "FAILED", "payload": None, "error_message": str(exc)}
            self._save_receipt(action_id, res)
            self._post_server(f"/internal/agents/commands/{action_id}/result", res).raise_for_status()
            if tool_name in ("internal_update_storage_config", "internal_update_network_config") and res.get("ok"):
                try:
                    self.heartbeat_once()
                except Exception:
                    pass
            return True

        if tool_name not in ALLOWED_AGENT_TOOLS:
            res = {"ok": False, "status": "FAILED", "payload": None, "error_message": f"拒绝执行未授权工具: {tool_name}"}
            self._save_receipt(action_id, res)
            self._post_server(f"/internal/agents/commands/{action_id}/result", res).raise_for_status()
            return True

        try:
            media_map = self._stage_media(action_id, cmd.get("media_refs") or [])
            args = _replace_placeholders(cmd.get("arguments") or {}, media_map)
            elapsed = time.monotonic() - self._last_mcp_ts
            if self._last_mcp_ts > 0 and elapsed < self.min_interval_sec:
                time.sleep(self.min_interval_sec - elapsed)
            self._last_mcp_ts = time.monotonic()
            self.probe_local_mcp()
            self._req_id += 1
            call_timeout = 120.0 if tool_name in ("vcat_create_publish_task", "vcat_create_draft", "vcat_publish_draft") else 30.0
            mcp_res = self._mcp_post(
                {
                    "jsonrpc": "2.0",
                    "id": self._req_id,
                    "method": "tools/call",
                    "params": {"name": tool_name, "arguments": args},
                },
                timeout=call_timeout,
            )
            if "error" in mcp_res:
                res = {"ok": False, "status": "FAILED", "payload": mcp_res["error"], "error_message": str(mcp_res["error"])}
            else:
                r = mcp_res.get("result") or {}
                payload = _extract_mcp_payload(r)
                is_err = bool(r.get("isError"))
                res = {
                    "ok": not is_err,
                    "status": "FAILED" if is_err else "SUCCEEDED",
                    "payload": payload,
                    "error_message": str(payload) if is_err else None,
                }
        except httpx.TimeoutException as exc:
            res = {"ok": False, "status": "UNKNOWN", "payload": None, "error_message": f"本机渠道推广器服务超时: {exc}"}
        except Exception as exc:
            res = {"ok": False, "status": "FAILED", "payload": None, "error_message": str(exc)}

        self._save_receipt(action_id, res)
        self._post_server(f"/internal/agents/commands/{action_id}/result", res).raise_for_status()
        return True


def _build_local_status_html(runner: VcatAgentRunner) -> str:
    ident = runner.last_promoter_identity if isinstance(runner.last_promoter_identity, dict) else {}
    active = ident.get("active_account") if isinstance(ident.get("active_account"), dict) else None
    known = ident.get("known_accounts") if isinstance(ident.get("known_accounts"), list) else []
    display_label = (
        runner.promoter_account_label
        or (active.get("display_label") if active else None)
        or "未检测到登录中的渠道推广器账号"
    )
    ext_uid = (active.get("external_user_id") if active else None) or ""
    act_href = f"{runner.server_url}{runner.activation_url}" if runner.activation_url else f"{runner.server_url}/#ops-accounts"
    banner = (
        '<div class="banner ok">当前渠道推广器账号已在获客空间激活，可正常同步与执行任务。</div>'
        if runner.promoter_activated
        else (
            f'<div class="banner warn"><strong>检测到未激活的渠道推广器账号：</strong>'
            f'{html.escape(display_label)}'
            f' <a class="btn" href="{html.escape(act_href)}" target="_blank" rel="noreferrer">前往获客空间激活并导入 →</a></div>'
            if ext_uid
            else '<div class="banner">未在本机探测到渠道推广器账号元数据，可在获客空间页面手动添加节点并导入。</div>'
        )
    )
    known_rows = "".join(
        f"<li><strong>{html.escape(str(item.get('display_label') or item.get('nickname') or '未命名'))}</strong>"
        f" <small>(ID: {html.escape(str(item.get('external_user_id') or '-'))})</small>"
        f"{' <span class=\"tag\">当前登录</span>' if item.get('is_active') else ''}</li>"
        for item in known
        if isinstance(item, dict)
    ) or "<li>暂未发现本机历史渠道推广器账号</li>"
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>本机渠道推广器代理状态</title>
<style>
body{{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;max-width:760px;margin:32px auto;padding:0 16px;color:#1e293b;background:#f8fafc}}
.card{{background:#fff;border:1px solid #e2e8f0;border-radius:12px;padding:20px;margin-bottom:16px}}
.banner{{padding:12px 14px;border-radius:10px;border:1px solid #cbd5e1;background:#f1f5f9;margin-bottom:16px;line-height:1.6}}
.banner.warn{{border-color:#f59e0b;background:#fffbeb;color:#92400e}}
.banner.ok{{border-color:#34d399;background:#ecfdf5;color:#065f46}}
.btn{{display:inline-block;margin-left:10px;padding:6px 12px;border-radius:8px;background:#2563eb;color:#fff;text-decoration:none;font-weight:600}}
.tag{{display:inline-block;padding:2px 6px;border-radius:6px;background:#dbeafe;color:#1d4ed8;font-size:12px}}
small{{color:#64748b}}
</style></head><body>
<h2>本机渠道推广器代理状态</h2>
{banner}
<div class="card">
  <p><strong>代理节点：</strong>{html.escape(runner.node_name or '未命名')} <small>({html.escape(runner.node_id or '-')})</small></p>
  <p><strong>本地服务状态：</strong>{'就绪' if runner.last_mcp_ready else '未连接或未启用'}</p>
  <p><strong>当前渠道推广器账号：</strong>{html.escape(display_label)}{f' <small>(ID: {html.escape(ext_uid)})</small>' if ext_uid else ''}</p>
  <p><strong>获客空间地址：</strong><a href="{html.escape(runner.server_url)}" target="_blank" rel="noreferrer">{html.escape(runner.server_url)}</a></p>
</div>
<div class="card">
  <h3>本机已发现的渠道推广器账号（{len(known)}）</h3>
  <ul>{known_rows}</ul>
</div>
</body></html>"""


def _origin_allowed(origin: str, allowed_origin: str) -> bool:
    if not origin:
        return True
    if allowed_origin and origin == allowed_origin:
        return True
    extra = os.environ.get("VCAT_UPLOAD_EXTRA_ORIGINS", "").strip()
    if extra and origin in {x.strip().rstrip("/") for x in extra.split(",") if x.strip()}:
        return True
    # In local dev/test, allow loopback cross-port (e.g. Vite :5173 -> server :8000 -> agent :18900)
    p_ori = urlparse(origin)
    p_alw = urlparse(allowed_origin) if allowed_origin else None
    if p_alw and p_alw.hostname in ("127.0.0.1", "localhost", "::1") and p_ori.hostname in ("127.0.0.1", "localhost", "::1"):
        return True
    return False


def _start_agent_media_servers(runner: VcatAgentRunner) -> list[ThreadingHTTPServer]:
    allowed_origin = runner._allowed_origin()
    _CHUNK_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,80}$")

    class MediaHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_cors_headers(self) -> None:
            origin = (self.headers.get("Origin") or "").strip().rstrip("/")
            if origin and _origin_allowed(origin, allowed_origin):
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
            elif allowed_origin and not origin:
                self.send_header("Access-Control-Allow-Origin", allowed_origin)
            self.send_header("Access-Control-Allow-Private-Network", "true")
            self.send_header("Cache-Control", "no-store")

        def _send_json(self, status: int, payload: dict[str, Any], *, extra_headers: dict[str, str] | None = None) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self._send_cors_headers()
            if extra_headers:
                for hk, hv in extra_headers.items():
                    self.send_header(hk, hv)
            if status >= 400:
                self.close_connection = True
                self.send_header("Connection", "close")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _client_rate_key(self) -> str:
            xff = (self.headers.get("X-Forwarded-For") or "").strip()
            if xff:
                first_hop = xff.split(",", 1)[0].strip()
                if first_hop:
                    return first_hop
            for hdr in ("CF-Connecting-IP", "True-Client-IP", "X-Real-IP"):
                val = (self.headers.get(hdr) or "").strip()
                if val:
                    return val
            return str(self.client_address[0] if self.client_address else "unknown")

        def _has_proxy_headers(self) -> str | None:
            for hdr in _PROXY_FORWARD_HEADERS:
                val = (self.headers.get(hdr) or "").strip()
                if val:
                    return hdr
            return None

        def _verify_ticket_or_reject(
            self,
            ticket: str,
            *,
            expected_purpose: str | tuple[str, ...],
        ) -> dict[str, Any] | None:
            rate_key = self._client_rate_key()
            if not ticket and runner._is_invalid_ticket_rate_limited(rate_key):
                self._send_json(
                    429,
                    {"detail": "无效票据请求过于频繁，请稍后再试"},
                    extra_headers={"Retry-After": str(int(runner.invalid_ticket_window_sec))},
                )
                return None
            try:
                return verify_media_ticket(
                    runner.upload_key,
                    ticket,
                    expected_purpose=expected_purpose,
                    expected_node_id=runner.node_id or None,
                )
            except ValueError as exc:
                if runner._record_invalid_ticket(rate_key):
                    self._send_json(
                        429,
                        {"detail": "无效票据请求过于频繁，请稍后再试"},
                        extra_headers={"Retry-After": str(int(runner.invalid_ticket_window_sec))},
                    )
                else:
                    self._send_json(403, {"detail": str(exc)})
                return None

        def _check_origin_or_403(self) -> bool:
            origin = (self.headers.get("Origin") or "").strip().rstrip("/")
            if origin and not _origin_allowed(origin, allowed_origin):
                self._send_json(403, {"detail": "拒绝来自未授权源的访问"})
                return False
            return True

        def _query_param(self, parsed, name: str) -> str:
            vals = parse_qs(parsed.query).get(name) or []
            return vals[0] if vals else ""

        def do_OPTIONS(self) -> None:
            origin = (self.headers.get("Origin") or "").strip().rstrip("/")
            if origin and not _origin_allowed(origin, allowed_origin):
                self.send_response(403)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(204)
            if origin:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
            elif allowed_origin:
                self.send_header("Access-Control-Allow-Origin", allowed_origin)
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header(
                "Access-Control-Allow-Headers",
                "Content-Type, X-Upload-Ticket, X-Probe-Ticket, X-Read-Ticket, X-Forward-Ticket, "
                "X-Target-Url, X-Target-Upload-Ticket, X-Target-Probe-Ticket, X-Filename, "
                "X-Upload-Id, X-Chunk-Index, X-Total-Chunks, Range",
            )
            self.send_header("Access-Control-Expose-Headers", "Content-Length, Content-Range, Accept-Ranges")
            self.send_header("Access-Control-Allow-Private-Network", "true")
            self.send_header("Access-Control-Max-Age", "600")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self) -> None:
            if not self._check_origin_or_403():
                return
            parsed = urlparse(self.path)
            path = parsed.path

            if path == "/agent-media/ping":
                ticket = (self.headers.get("X-Probe-Ticket") or "").strip() or self._query_param(parsed, "ticket")
                if self._verify_ticket_or_reject(ticket, expected_purpose="probe") is None:
                    return
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "node_id": runner.node_id,
                        "storage_pool_id": runner.effective_storage_pool_id,
                        "active_uploads": runner._active_uploads,
                        "max_concurrent_uploads": runner.max_concurrent_uploads,
                        "disk_free_bytes": runner._disk_free_bytes(),
                    },
                )
                return

            if path.startswith("/agent-media/assets/"):
                asset_id = path[len("/agent-media/assets/") :].strip("/")
                ticket = (self.headers.get("X-Read-Ticket") or "").strip() or self._query_param(parsed, "ticket")
                claims = self._verify_ticket_or_reject(ticket, expected_purpose="read")
                if claims is None:
                    return
                if str(claims.get("asset_id") or "") != asset_id:
                    self._send_json(403, {"detail": "读取票据与请求的资产不匹配"})
                    return
                rel_path = str(claims.get("relative_path") or "").strip()
                if not is_safe_relative_path(rel_path):
                    self._send_json(400, {"detail": "读取票据包含非法路径"})
                    return
                root = runner.asset_dir.resolve()
                target = (root / rel_path).resolve()
                if not target.is_relative_to(root) or not target.is_file():
                    self._send_json(404, {"detail": "受管资产文件不存在"})
                    return

                total_size = target.stat().st_size
                start = 0
                end = total_size - 1
                status = 200
                range_hdr = (self.headers.get("Range") or "").strip()
                if range_hdr.startswith("bytes=") and total_size > 0:
                    spec = range_hdr[6:].split(",", 1)[0].strip()
                    if "-" in spec:
                        s_raw, e_raw = spec.split("-", 1)
                        try:
                            if s_raw == "" and e_raw:
                                suffix = int(e_raw)
                                start = max(0, total_size - suffix)
                                end = total_size - 1
                            else:
                                start = int(s_raw) if s_raw else 0
                                end = int(e_raw) if e_raw else (total_size - 1)
                            if start < 0 or start >= total_size or end < start:
                                self.send_response(416)
                                self.send_header("Content-Range", f"bytes */{total_size}")
                                self.send_header("Content-Length", "0")
                                self._send_cors_headers()
                                self.end_headers()
                                return
                            end = min(end, total_size - 1)
                            status = 206
                        except ValueError:
                            pass

                send_len = (end - start + 1) if total_size > 0 else 0
                ext = target.suffix.lower()
                ctype = {
                    ".mp4": "video/mp4",
                    ".mov": "video/quicktime",
                    ".png": "image/png",
                    ".jpg": "image/jpeg",
                    ".jpeg": "image/jpeg",
                }.get(ext, "application/octet-stream")
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Accept-Ranges", "bytes")
                if status == 206:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{total_size}")
                if self._query_param(parsed, "download") == "1":
                    dl_name = self._query_param(parsed, "filename") or target.name
                    self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(Path(dl_name).name)}")
                self._send_cors_headers()
                self.send_header("Content-Length", str(send_len))
                self.end_headers()
                if send_len > 0:
                    with open(target, "rb") as fh:
                        fh.seek(start)
                        remaining = send_len
                        while remaining > 0:
                            chunk = fh.read(min(_CHUNK_BYTES, remaining))
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                            remaining -= len(chunk)
                return

            self._send_json(404, {"detail": "未找到媒体接口"})

        def _handle_upload_or_replicate(self, parsed, *, allow_replicate: bool) -> None:
            ticket = (self.headers.get("X-Upload-Ticket") or "").strip() or self._query_param(parsed, "ticket")
            purposes: tuple[str, ...] = ("replicate", "upload") if allow_replicate else ("upload",)
            claims = self._verify_ticket_or_reject(ticket, expected_purpose=purposes)
            if claims is None:
                return

            asset_id = str(claims.get("asset_id") or "").strip()
            max_bytes = int(claims.get("max_bytes") or (500 * 1024 * 1024))
            allowed_exts = [str(x).lower() for x in (claims.get("allowed_exts") or []) if x]
            raw_fname = unquote((self.headers.get("X-Filename") or "").strip() or self._query_param(parsed, "filename"))
            fname = Path(raw_fname).name if raw_fname else f"{asset_id}{allowed_exts[0] if allowed_exts else '.mp4'}"
            ext = Path(fname).suffix.lower()
            if allowed_exts and ext not in allowed_exts:
                self._send_json(422, {"detail": f"不支持的文件扩展名: {ext}"})
                return

            try:
                content_len = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                self._send_json(400, {"detail": "无效的 Content-Length"})
                return
            if content_len <= 0:
                self._send_json(400, {"detail": "上传内容为空"})
                return
            if content_len > max_bytes:
                self._send_json(413, {"detail": f"文件大小超过上传上限 ({max_bytes} 字节)"})
                return

            if not runner._upload_sem.acquire(blocking=False):
                self._send_json(503, {"detail": "当前 Agent 并发上传已满，请稍后重试或切换其他节点"})
                return

            with runner._upload_lock:
                runner._active_uploads += 1
            try:
                upload_id = (self.headers.get("X-Upload-Id") or "").strip()
                chunk_idx_raw = (self.headers.get("X-Chunk-Index") or "").strip()
                total_chunks_raw = (self.headers.get("X-Total-Chunks") or "").strip()

                if upload_id and chunk_idx_raw != "" and total_chunks_raw != "":
                    # Resumable chunked upload path
                    if not _CHUNK_ID_RE.fullmatch(upload_id):
                        self._send_json(400, {"detail": "无效的分片上传标识"})
                        return
                    try:
                        c_idx = int(chunk_idx_raw)
                        c_tot = int(total_chunks_raw)
                    except ValueError:
                        self._send_json(400, {"detail": "无效的分片序号"})
                        return
                    if c_tot < 1 or c_tot > 4096 or not (0 <= c_idx < c_tot):
                        self._send_json(400, {"detail": "分片序号超出合法范围"})
                        return
                    c_path = runner.upload_tmp_dir / f"{upload_id}.c{c_idx:06d}.part"
                    remaining = content_len
                    with open(c_path, "wb") as out:
                        while remaining > 0:
                            buf = self.rfile.read(min(_CHUNK_BYTES, remaining))
                            if not buf:
                                break
                            out.write(buf)
                            remaining -= len(buf)
                    if remaining != 0:
                        c_path.unlink(missing_ok=True)
                        self._send_json(400, {"detail": "上传分片未完整到达"})
                        return

                    # Check if all chunks arrived
                    chunk_files = [runner.upload_tmp_dir / f"{upload_id}.c{i:06d}.part" for i in range(c_tot)]
                    if not all(p.is_file() for p in chunk_files):
                        self._send_json(202, {"ok": True, "chunk_index": c_idx, "total_chunks": c_tot, "completed": False})
                        return

                    assembled = runner.upload_tmp_dir / f"{asset_id}_{secrets.token_hex(6)}.assembled.part"
                    h = hashlib.sha256()
                    total_bytes = 0
                    header_buf = b""
                    try:
                        with open(assembled, "wb") as out:
                            for cf in chunk_files:
                                with open(cf, "rb") as src:
                                    while True:
                                        buf = src.read(_CHUNK_BYTES)
                                        if not buf:
                                            break
                                        if len(header_buf) < 64:
                                            header_buf += buf[: 64 - len(header_buf)]
                                        total_bytes += len(buf)
                                        if total_bytes > max_bytes:
                                            raise ValueError("OVER_MAX_BYTES")
                                        out.write(buf)
                                        h.update(buf)
                    except ValueError as exc:
                        assembled.unlink(missing_ok=True)
                        for cf in chunk_files:
                            cf.unlink(missing_ok=True)
                        if str(exc) == "OVER_MAX_BYTES":
                            self._send_json(413, {"detail": "分片合并后大小超过上传上限"})
                            return
                        raise
                    finally:
                        for cf in chunk_files:
                            cf.unlink(missing_ok=True)

                    if not validate_media_magic(header_buf, ext):
                        assembled.unlink(missing_ok=True)
                        self._send_json(422, {"detail": "文件内容魔数校验失败，请上传有效视频或封面图"})
                        return
                    digest = h.hexdigest()
                    rel_path, _ = runner._commit_part_to_asset_dir(assembled, asset_id=asset_id, digest=digest, ext=ext)
                else:
                    # Single-shot streaming upload
                    part_path = runner.upload_tmp_dir / f"{asset_id}_{secrets.token_hex(6)}.part"
                    h = hashlib.sha256()
                    total_bytes = 0
                    header_buf = b""
                    remaining = content_len
                    try:
                        with open(part_path, "wb") as out:
                            while remaining > 0:
                                buf = self.rfile.read(min(_CHUNK_BYTES, remaining))
                                if not buf:
                                    break
                                if len(header_buf) < 64:
                                    header_buf += buf[: 64 - len(header_buf)]
                                total_bytes += len(buf)
                                if total_bytes > max_bytes:
                                    raise ValueError("OVER_MAX_BYTES")
                                out.write(buf)
                                h.update(buf)
                                remaining -= len(buf)
                    except ValueError as exc:
                        part_path.unlink(missing_ok=True)
                        if str(exc) == "OVER_MAX_BYTES":
                            self._send_json(413, {"detail": "文件大小超过上传上限"})
                            return
                        raise
                    if remaining != 0:
                        part_path.unlink(missing_ok=True)
                        self._send_json(400, {"detail": "上传流意外中断"})
                        return
                    if not validate_media_magic(header_buf, ext):
                        part_path.unlink(missing_ok=True)
                        self._send_json(422, {"detail": "文件内容魔数校验失败，请上传有效 MP4/MOV 视频或 PNG/JPEG 封面"})
                        return
                    digest = h.hexdigest()
                    rel_path, _ = runner._commit_part_to_asset_dir(part_path, asset_id=asset_id, digest=digest, ext=ext)

                receipt = sign_commit_receipt(
                    runner.upload_key,
                    {
                        "asset_id": asset_id,
                        "node_id": runner.node_id,
                        "storage_pool_id": runner.effective_storage_pool_id,
                        "relative_path": rel_path,
                        "mount_root": str(runner.asset_dir),
                        "sha256": digest,
                        "bytes": total_bytes,
                        "filename": fname,
                        "ts": int(time.time()),
                    },
                )
                self._send_json(200, receipt)
            except Exception as exc:
                self._send_json(500, {"detail": f"Agent 保存媒体文件失败: {exc}"})
            finally:
                with runner._upload_lock:
                    runner._active_uploads = max(0, runner._active_uploads - 1)
                runner._upload_sem.release()

        def _handle_lan_forward_ping(self) -> None:
            if self.client_address[0] not in ("127.0.0.1", "::1"):
                self._send_json(403, {"detail": "lan-forward-ping 仅允许本机回环调用"})
                return
            proxy_hdr = self._has_proxy_headers()
            if proxy_hdr:
                self._send_json(403, {"detail": f"lan-forward-ping 禁止通过代理或内网穿透调用 ({proxy_hdr})"})
                return
            fwd_ticket = (self.headers.get("X-Forward-Ticket") or "").strip()
            if self._verify_ticket_or_reject(fwd_ticket, expected_purpose="probe") is None:
                return
            target_url = (self.headers.get("X-Target-Url") or "").strip()
            target_ticket = (self.headers.get("X-Target-Probe-Ticket") or "").strip()
            parsed_t = urlparse(target_url)
            if parsed_t.scheme not in ("http", "https") or not parsed_t.path.endswith("/agent-media/ping"):
                self._send_json(400, {"detail": "非法的转发探测目标地址"})
                return
            t0 = time.monotonic()
            try:
                with httpx.Client(timeout=2.5, follow_redirects=False, trust_env=False, verify=runner._ssl_verify()) as c:
                    r = c.get(target_url, headers={"X-Probe-Ticket": target_ticket})
                rtt_ms = round((time.monotonic() - t0) * 1000.0, 2)
                if r.status_code != 200:
                    self._send_json(r.status_code, {"ok": False, "rtt_ms": rtt_ms})
                    return
                body = r.json()
                body["rtt_ms"] = rtt_ms
                self._send_json(200, body)
            except Exception as exc:
                self._send_json(502, {"ok": False, "detail": str(exc)})

        def _handle_lan_forward(self) -> None:
            if self.client_address[0] not in ("127.0.0.1", "::1"):
                self._send_json(403, {"detail": "lan-forward 仅允许本机回环调用"})
                return
            proxy_hdr = self._has_proxy_headers()
            if proxy_hdr:
                self._send_json(403, {"detail": f"lan-forward 禁止通过代理或内网穿透调用 ({proxy_hdr})"})
                return
            fwd_ticket = (self.headers.get("X-Forward-Ticket") or "").strip()
            if self._verify_ticket_or_reject(fwd_ticket, expected_purpose="probe") is None:
                return
            target_url = (self.headers.get("X-Target-Url") or "").strip()
            target_ticket = (self.headers.get("X-Target-Upload-Ticket") or "").strip()
            fname_hdr = (self.headers.get("X-Filename") or "").strip()
            parsed_t = urlparse(target_url)
            if parsed_t.scheme not in ("http", "https") or parsed_t.path not in ("/agent-media/upload", "/agent-media/replicate"):
                self._send_json(400, {"detail": "非法的局域网转发目标地址"})
                return
            try:
                content_len = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                self._send_json(400, {"detail": "无效的 Content-Length"})
                return
            if content_len <= 0:
                self._send_json(400, {"detail": "转发内容为空"})
                return

            def _stream_in():
                rem = content_len
                while rem > 0:
                    buf = self.rfile.read(min(_CHUNK_BYTES, rem))
                    if not buf:
                        break
                    rem -= len(buf)
                    yield buf

            fwd_headers = {
                "X-Upload-Ticket": target_ticket,
                "Content-Type": "application/octet-stream",
                "Content-Length": str(content_len),
            }
            if fname_hdr:
                fwd_headers["X-Filename"] = fname_hdr
            for passthrough in ("X-Upload-Id", "X-Chunk-Index", "X-Total-Chunks"):
                val = (self.headers.get(passthrough) or "").strip()
                if val:
                    fwd_headers[passthrough] = val
            try:
                with httpx.Client(timeout=300.0, follow_redirects=False, trust_env=False, verify=runner._ssl_verify()) as c:
                    r = c.post(target_url, headers=fwd_headers, content=_stream_in())
                try:
                    data = r.json()
                except Exception:
                    data = {"detail": r.text[:300]}
                self._send_json(r.status_code, data)
            except Exception as exc:
                self._send_json(502, {"detail": f"本机跳板转发局域网节点失败: {exc}"})

        def do_POST(self) -> None:
            if not self._check_origin_or_403():
                return
            parsed = urlparse(self.path)
            path = parsed.path

            if path == "/agent-media/probe":
                ticket = (self.headers.get("X-Probe-Ticket") or "").strip() or self._query_param(parsed, "ticket")
                if self._verify_ticket_or_reject(ticket, expected_purpose="probe") is None:
                    return
                try:
                    clen = int(self.headers.get("Content-Length") or "0")
                except ValueError:
                    clen = 0
                if clen < 0 or clen > 1024 * 1024:
                    self._send_json(413, {"detail": "探针包不能超过 1 MB"})
                    return
                t0 = time.monotonic()
                received = 0
                rem = clen
                while rem > 0:
                    buf = self.rfile.read(min(65536, rem))
                    if not buf:
                        break
                    received += len(buf)
                    rem -= len(buf)
                elapsed_ms = round((time.monotonic() - t0) * 1000.0, 2)
                self._send_json(200, {"ok": True, "bytes": received, "elapsed_ms": elapsed_ms})
                return

            if path == "/agent-media/upload":
                self._handle_upload_or_replicate(parsed, allow_replicate=False)
                return

            if path == "/agent-media/replicate":
                self._handle_upload_or_replicate(parsed, allow_replicate=True)
                return

            if path == "/agent-media/lan-forward":
                self._handle_lan_forward()
                return

            if path == "/agent-media/lan-forward-ping":
                self._handle_lan_forward_ping()
                return

            self._send_json(404, {"detail": "未找到媒体上传接口"})

    servers: list[ThreadingHTTPServer] = []
    try:
        main_srv = _AgentMediaHTTPServer((runner.upload_bind, runner.upload_port), MediaHandler)
        runner._actual_upload_port = int(main_srv.server_address[1])
        if runner.tls_enabled:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(certfile=runner.upload_tls_cert, keyfile=runner.upload_tls_key)
            main_srv.socket = ctx.wrap_socket(main_srv.socket, server_side=True)
        t_main = threading.Thread(target=main_srv.serve_forever, daemon=True, name="agent-media-main")
        t_main.start()
        servers.append(main_srv)

        # When main listener uses TLS, also open a loopback-only HTTP listener for zero-cert same-host jump
        if runner.tls_enabled:
            lb_port = runner.upload_loopback_port if runner.upload_loopback_port > 0 else 0
            try:
                lb_srv = _AgentMediaHTTPServer(("127.0.0.1", lb_port), MediaHandler)
                runner._actual_loopback_port = int(lb_srv.server_address[1])
                t_lb = threading.Thread(target=lb_srv.serve_forever, daemon=True, name="agent-media-loopback")
                t_lb.start()
                servers.append(lb_srv)
            except OSError:
                pass
    except OSError:
        for s in servers:
            try:
                s.server_close()
            except Exception:
                pass
        return []
    return servers


def _start_local_health_server(runner: VcatAgentRunner, allowed_origin: str, port: int = 18899) -> ThreadingHTTPServer | None:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_OPTIONS(self) -> None:
            origin = (self.headers.get("Origin") or "").strip().rstrip("/")
            if origin and not _origin_allowed(origin, allowed_origin):
                self.send_response(403)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(204)
            if origin:
                self.send_header("Access-Control-Allow-Origin", origin)
            elif allowed_origin:
                self.send_header("Access-Control-Allow-Origin", allowed_origin)
            self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
            self.send_header("Access-Control-Allow-Private-Network", "true")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self) -> None:
            if self.path == "/":
                body = _build_local_status_html(runner).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path != "/health":
                self.send_response(404)
                self.end_headers()
                return
            ident = runner.last_promoter_identity if isinstance(runner.last_promoter_identity, dict) else {}
            active = ident.get("active_account") if isinstance(ident.get("active_account"), dict) else None
            known = ident.get("known_accounts") if isinstance(ident.get("known_accounts"), list) else []
            lb_port = runner._actual_loopback_port if runner.tls_enabled else (runner._actual_upload_port or runner.upload_port)
            loopback_media_url = f"http://127.0.0.1:{lb_port}" if (runner.upload_enabled and lb_port > 0) else None
            body = json.dumps(
                {
                    "agent_online": True,
                    "agent_version": AGENT_VERSION,
                    "mode": runner.mode,
                    "node_id": runner.node_id,
                    "node_name": runner.node_name,
                    "mcp_ready": runner.last_mcp_ready,
                    "mcp_online": runner.last_mcp_ready,
                    "mcp_port_open": runner.last_mcp_port_open,
                    "mcp_error": runner.last_mcp_error,
                    "mcp_tool_count": runner.last_mcp_tool_count,
                    "mount_root": str(runner.asset_dir),
                    "upload_enabled": runner.upload_enabled,
                    "upload_port": runner._actual_upload_port or runner.upload_port,
                    "upload_tls": runner.tls_enabled,
                    "supports_network_config": True,
                    "advertise_urls": runner._configured_advertise_urls(),
                    "cpolar_api_url": runner.cpolar_api_url or None,
                    "cpolar": runner.get_cpolar_status(),
                    "loopback_media_url": loopback_media_url,
                    "storage_pool_id": runner.effective_storage_pool_id,
                    "lan_zone": runner.lan_zone,
                    "promoter_provider": ident.get("provider", runner.provider),
                    "promoter_display_label": runner.promoter_account_label or (active.get("display_label") if active else None),
                    "promoter_nickname": active.get("nickname") if active else None,
                    "promoter_masked_mobile": active.get("masked_mobile") if active else None,
                    "promoter_external_user_id": active.get("external_user_id") if active else None,
                    "promoter_activated": runner.promoter_activated,
                    "promoter_account_id": runner.promoter_account_id,
                    "activation_url": runner.activation_url,
                    "known_promoter_count": len(known),
                },
                ensure_ascii=False,
            ).encode("utf-8")
            origin = (self.headers.get("Origin") or "").strip().rstrip("/")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            if origin and _origin_allowed(origin, allowed_origin):
                self.send_header("Access-Control-Allow-Origin", origin)
            elif allowed_origin:
                self.send_header("Access-Control-Allow-Origin", allowed_origin)
            self.send_header("Access-Control-Allow-Private-Network", "true")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    try:
        srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        return srv
    except OSError:
        return None


def _load_env_file(path: Path) -> None:
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key, val = key.strip(), val.strip()
        if key:
            if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
                val = val[1:-1]
            os.environ.setdefault(key, val)


def persist_agent_env(state_dir: Path, server_url: str, *, sync_user_env: bool = True) -> dict[str, str]:
    """Persist self binary/home paths & server URL into state env file and user OS env."""
    state_dir = Path(state_dir).expanduser().resolve()
    state_dir.mkdir(parents=True, exist_ok=True)
    agent_home = str(Path(__file__).resolve().parent)
    is_win = platform.system().lower().startswith("win")
    default_bin = state_dir / ("start-agent.cmd" if is_win else "start-agent.sh")
    agent_bin = str(default_bin.resolve() if default_bin.exists() else Path(__file__).resolve())
    python_bin = os.path.abspath(sys.executable)
    clean_server = server_url.strip().rstrip("/")

    updates = {
        "VCAT_STATE_DIR": str(state_dir),
        "ACQ_VCAT_AGENT_HOME": agent_home,
        "ACQ_VCAT_AGENT_BIN": agent_bin,
        "ACQ_VCAT_AGENT_PYTHON": python_bin,
    }
    if clean_server:
        updates["VCAT_SERVER_URL"] = clean_server

    env_path = state_dir / "vcat_agent.env"
    existing_lines: list[str] = []
    seen: set[str] = set()
    if env_path.is_file():
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            stripped = raw_line.strip()
            if stripped and not stripped.startswith("#") and "=" in stripped:
                k = stripped.split("=", 1)[0].strip()
                if k in updates:
                    existing_lines.append(f"{k}={updates[k]}")
                    seen.add(k)
                    continue
            existing_lines.append(raw_line)
    for k, v in updates.items():
        if k not in seen:
            existing_lines.append(f"{k}={v}")
    env_path.write_text("\n".join(existing_lines).rstrip() + "\n", encoding="utf-8")
    try:
        os.chmod(env_path, 0o600)
    except OSError:
        pass

    for k, v in updates.items():
        os.environ[k] = v

    if sync_user_env and os.environ.get("ACQ_SKIP_USER_ENV") != "1":
        if is_win:
            for k in ("ACQ_VCAT_AGENT_HOME", "ACQ_VCAT_AGENT_BIN", "ACQ_VCAT_AGENT_PYTHON", "VCAT_SERVER_URL"):
                if k in updates:
                    try:
                        subprocess.run(["setx", k, updates[k]], check=False, capture_output=True)
                    except Exception:
                        pass
        else:
            sys_name = platform.system().lower()
            rc_path = Path.home() / (".zshrc" if sys_name == "darwin" else ".bashrc")
            try:
                text = rc_path.read_text(encoding="utf-8") if rc_path.is_file() else ""
                block = "\n".join(
                    [
                        "# >>> acquisition-vcat-agent env >>>",
                        f'export ACQ_VCAT_AGENT_HOME="{agent_home}"',
                        f'export ACQ_VCAT_AGENT_BIN="{agent_bin}"',
                        f'export ACQ_VCAT_AGENT_PYTHON="{python_bin}"',
                        f'export VCAT_SERVER_URL="{updates.get("VCAT_SERVER_URL", "")}"',
                        "# <<< acquisition-vcat-agent env <<<",
                    ]
                )
                pattern = re.compile(
                    r"# >>> acquisition-vcat-agent env >>>.*?# <<< acquisition-vcat-agent env <<<\n?",
                    re.S,
                )
                cleaned = pattern.sub("", text).rstrip()
                rc_path.write_text((cleaned + "\n\n" + block + "\n") if cleaned else (block + "\n"), encoding="utf-8")
            except Exception:
                pass
            if sys_name == "darwin":
                for k in ("ACQ_VCAT_AGENT_HOME", "ACQ_VCAT_AGENT_BIN", "ACQ_VCAT_AGENT_PYTHON", "VCAT_SERVER_URL"):
                    if k in updates:
                        try:
                            subprocess.run(["launchctl", "setenv", k, updates[k]], check=False, capture_output=True)
                        except Exception:
                            pass
    return updates


def acquire_instance_lock(state_dir: Path):
    """Ensure only one active vcat_agent daemon runs per state directory."""
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    lock_path = state_dir / "agent.lock"
    fh = open(lock_path, "a+", encoding="utf-8")
    try:
        if os.name == "nt":
            import msvcrt  # type: ignore

            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        fh.close()
        raise RuntimeError(f"检测到同一目录下已有运行中的 vcat_agent 实例 ({lock_path})") from exc
    fh.seek(0)
    fh.truncate()
    fh.write(str(os.getpid()))
    fh.flush()
    return fh


def cleanup_media_cache(cache_dir: Path, ttl_days: float = 7.0) -> int:
    """Delete staged media files older than ttl_days to avoid disk exhaustion."""
    cache_dir = Path(cache_dir)
    if ttl_days <= 0 or not cache_dir.is_dir():
        return 0
    cutoff = time.time() - ttl_days * 86400.0
    removed = 0
    for item in cache_dir.iterdir():
        if not item.is_file():
            continue
        try:
            if item.stat().st_mtime < cutoff:
                item.unlink()
                removed += 1
        except OSError:
            pass
    return removed


def _configure_logger(state_dir: Path) -> logging.Logger:
    logs_dir = Path(state_dir) / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("vcat_agent")
    logger.setLevel(logging.INFO)
    if not logger.handlers:
        handler = RotatingFileHandler(logs_dir / "vcat_agent.log", maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
        logger.addHandler(handler)
    return logger


def _start_watchdog(last_tick_ref: list[float], timeout_sec: float, logger: logging.Logger) -> None:
    def _watch() -> None:
        while True:
            time.sleep(15.0)
            if time.monotonic() - last_tick_ref[0] > timeout_sec:
                logger.error("主循环超过 %.0fs 未响应，触发自愈退出交由系统守护重启", timeout_sec)
                os._exit(1)

    t = threading.Thread(target=_watch, daemon=True, name="agent-watchdog")
    t.start()


def main() -> int:
    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument("--env-file", default="")
    known, _ = pre.parse_known_args()
    if known.env_file:
        _load_env_file(Path(known.env_file).expanduser())
    else:
        _load_env_file(Path(__file__).resolve().parent / "vcat_agent.env")
        _load_env_file(Path(__file__).resolve().parent.parent / ".env")

    parser = argparse.ArgumentParser(description="Channel-promoter outbound execution agent", parents=[pre])
    parser.add_argument(
        "--mode",
        choices=["server_managed", "client_local"],
        default=os.environ.get("VCAT_AGENT_MODE", "client_local"),
    )
    parser.add_argument(
        "--server",
        default=os.environ.get("VCAT_SERVER_URL", ""),
        help="acquisition-space server base URL",
    )
    parser.add_argument("--mcp-url", default=os.environ.get("VCAT_MCP_URL", "http://127.0.0.1:3199/mcp"))
    parser.add_argument("--mcp-token", default=os.environ.get("VCAT_MCP_TOKEN", ""))
    parser.add_argument("--pair-token", default="")
    parser.add_argument("--register-only", action="store_true", help="Register credentials, persist env, and exit")
    parser.add_argument("--node-name", default=os.environ.get("VCAT_NODE_NAME", ""))
    parser.add_argument("--provider", default=os.environ.get("PROMOTER_PROVIDER", "vcat"))
    parser.add_argument("--data-home", "--vcat-home", dest="data_home", default=os.environ.get("PROMOTER_DATA_HOME", os.environ.get("VCAT_HOME", "")))
    parser.add_argument("--poll-wait", type=float, default=float(os.environ.get("VCAT_POLL_WAIT", "25")))
    parser.add_argument("--health-port", type=int, default=int(os.environ.get("VCAT_HEALTH_PORT", "18899")))
    parser.add_argument("--upload-bind", default=os.environ.get("VCAT_UPLOAD_BIND", "0.0.0.0"))
    parser.add_argument("--upload-port", type=int, default=int(os.environ.get("VCAT_UPLOAD_PORT", "18900")))
    parser.add_argument("--upload-tls-cert", default=os.environ.get("VCAT_UPLOAD_TLS_CERT", ""))
    parser.add_argument("--upload-tls-key", default=os.environ.get("VCAT_UPLOAD_TLS_KEY", ""))
    parser.add_argument("--upload-advertise-urls", default=os.environ.get("VCAT_UPLOAD_ADVERTISE_URLS", ""))
    parser.add_argument("--cpolar-api-url", default=os.environ.get("VCAT_CPOLAR_API_URL", ""))
    parser.add_argument("--asset-dir", default=os.environ.get("VCAT_ASSET_STORAGE_DIR", ""))
    parser.add_argument("--lan-zone", default=os.environ.get("VCAT_LAN_ZONE", ""))
    parser.add_argument("--storage-pool-id", default=os.environ.get("VCAT_STORAGE_POOL_ID", ""))
    parser.add_argument(
        "--state-dir",
        default=str(Path(os.environ.get("VCAT_STATE_DIR", str(Path.home() / ".acquisition-vcat-agent"))).expanduser()),
    )
    args = parser.parse_args()

    if not args.server:
        print("请通过 --server 或环境变量 VCAT_SERVER_URL 提供获客空间服务地址", file=sys.stderr)
        return 2

    state_dir = Path(args.state_dir).expanduser()
    persist_agent_env(state_dir, args.server, sync_user_env=True)

    if not args.mcp_token and not (args.register_only and args.pair_token):
        print("请通过 --mcp-token 或环境变量 VCAT_MCP_TOKEN 提供本机渠道推广器服务令牌", file=sys.stderr)
        return 2

    cli_node_name_provided = any(arg == "--node-name" or arg.startswith("--node-name=") for arg in sys.argv[1:])
    runner = VcatAgentRunner(
        server_url=args.server,
        mcp_url=args.mcp_url,
        mcp_token=args.mcp_token,
        state_dir=state_dir,
        mode=args.mode,
        node_name=(args.node_name or "").strip(),
        explicit_node_name=cli_node_name_provided,
        poll_wait=args.poll_wait,
        provider=args.provider,
        data_home=args.data_home or None,
        asset_dir=args.asset_dir or None,
        storage_pool_id=args.storage_pool_id or "",
        lan_zone=args.lan_zone or None,
        upload_bind=args.upload_bind,
        upload_port=args.upload_port,
        upload_tls_cert=args.upload_tls_cert,
        upload_tls_key=args.upload_tls_key,
        upload_advertise_urls=args.upload_advertise_urls,
        cpolar_api_url=args.cpolar_api_url,
    )
    if args.pair_token:
        runner.register(args.pair_token, (args.node_name or "").strip() or "niekun")
    if args.register_only:
        return 0
    if not runner.node_secret:
        print("未检测到节点凭据，请传入 --pair-token 完成首次配对", file=sys.stderr)
        return 2

    try:
        lock_fh = acquire_instance_lock(state_dir)
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    logger = _configure_logger(state_dir)
    ttl_days = float(os.environ.get("VCAT_MEDIA_CACHE_TTL_DAYS", "7"))
    cleanup_media_cache(runner.cache_dir, ttl_days=ttl_days)

    parsed_srv = urlparse(args.server)
    allowed_origin = f"{parsed_srv.scheme}://{parsed_srv.netloc}" if parsed_srv.scheme and parsed_srv.netloc else ""
    media_srvs = runner.start_media_server()
    if runner.cpolar_enabled:
        try:
            cp_st = runner.start_cpolar_tunnel(wait_sec=4.0)
            logger.info(
                "内置 cpolar 隧道已启动 | running=%s | public_url=%s | error=%s",
                cp_st.get("running"),
                cp_st.get("public_url"),
                cp_st.get("last_error"),
            )
        except Exception as exc:
            logger.warning("内置 cpolar 隧道启动失败（不影响本机与局域网直传）: %s", exc)
    health_srv = _start_local_health_server(runner, allowed_origin, port=args.health_port)
    logger.info(
        "vcat_agent 已启动 | node_name=%s | node_id=%s | mode=%s | server=%s | media_upload=%s:%s (tls=%s)",
        runner.node_name or "未命名",
        runner.node_id,
        runner.mode,
        runner.server_url,
        runner.upload_enabled,
        runner._actual_upload_port,
        runner.tls_enabled,
    )
    last_hb = 0.0
    last_cache_gc = time.monotonic()
    last_tick = [time.monotonic()]
    _start_watchdog(last_tick, max(120.0, float(args.poll_wait) * 3.0), logger)
    fail_streak = 0
    try:
        while True:
            last_tick[0] = time.monotonic()
            if time.monotonic() - last_cache_gc >= 21600:
                cleanup_media_cache(runner.cache_dir, ttl_days=ttl_days)
                last_cache_gc = time.monotonic()
            if time.monotonic() - last_hb >= 15:
                try:
                    runner.heartbeat_once()
                    last_hb = time.monotonic()
                except Exception as exc:
                    logger.warning("心跳上报异常: %s", exc)
            try:
                worked = runner.poll_once()
                fail_streak = 0
            except Exception as exc:
                logger.warning("指令轮询异常: %s", exc)
                worked = False
                fail_streak += 1
            if fail_streak > 0:
                time.sleep(min(10.0, float(2 ** min(fail_streak - 1, 3))))
            elif runner.poll_wait > 0:
                time.sleep(0.05)
            else:
                time.sleep(0.5 if worked else 2.0)
    except KeyboardInterrupt:
        pass
    finally:
        runner.stop_cpolar_tunnel()
        runner.stop_media_server()
        if health_srv:
            health_srv.shutdown()
        try:
            lock_fh.close()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
