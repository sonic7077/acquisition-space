"""Safe local loopback HTTP/HTTPS proxy discovery for macOS/desktop workstations.

On macOS workstations running a system proxy (e.g. Clash/Surge/V2Ray on 127.0.0.1:1082),
``httpx.Client(trust_env=False)`` bypasses the active system proxy and hits SSL handshake
timeouts against external APIs and video CDNs. Meanwhile, Linux production servers have no
local proxy configured and should remain direct.

This helper strictly accepts ONLY local loopback proxies (``127.0.0.1`` / ``localhost``)
and never proxies loopback or RFC1918 private LAN targets, nor activates during pytest.
"""
from __future__ import annotations

import ipaddress
import os
import sys
from urllib.parse import urlsplit
import urllib.request


def _is_local_or_private_host(host: str) -> bool:
    h = (host or '').strip().lower().strip('[]')
    if not h:
        return False
    if h in ('localhost', 'localhost.localdomain') or h.endswith('.local'):
        return True
    try:
        ip = ipaddress.ip_address(h)
        return ip.is_loopback or ip.is_private or ip.is_link_local
    except ValueError:
        return False


def _validate_loopback_proxy(raw: str | None) -> str | None:
    text = (raw or '').strip()
    if not text:
        return None
    if '://' not in text:
        text = 'http://' + text
    try:
        parsed = urlsplit(text)
    except ValueError:
        return None
    if parsed.scheme not in ('http', 'https'):
        return None
    host = (parsed.hostname or '').strip().lower()
    if host not in ('127.0.0.1', 'localhost', '::1'):
        return None
    try:
        port = parsed.port
    except ValueError:
        return None
    if not port or not (1 <= port <= 65535):
        return None
    return f'{parsed.scheme}://{host}:{port}'


_CN_DIRECT_DOMAINS = (
    'api.tikhub.dev',
    'zjcdn.com',
    'douyinvod.com',
    'douyinpic.com',
    'bytecdn.cn',
    'bytecdn.com',
    'xhscdn.com',
    'rednotecdn.com',
    'xiaohongshu.com',
    'video.qq.com',
    'weixin.qq.com',
    'open.feishu.cn',
    'modelscope.cn',
    'hf-mirror.com',
    'api.minimax.chat',
    'api.minimaxi.com',
    'open-api.chanjing.cc',
    'openapi.chanjing.cc',
    'res.chanjing.cc',
    'chanjing.cc',
    'dashscope.aliyuncs.com',
    'ark.cn-beijing.volces.com',
    'api.deepseek.com',
)


def _is_cn_direct_host(host: str) -> bool:
    h = (host or '').strip().lower().strip('[]')
    if not h:
        return False
    return any(h == dom or h.endswith('.' + dom) for dom in _CN_DIRECT_DOMAINS)


def system_proxy_url(target_url: str = '', *, allow_in_pytest: bool = False) -> str | None:
    """Return a validated local loopback HTTP proxy URL for external targets, or None."""
    if not allow_in_pytest and os.environ.get('PYTEST_CURRENT_TEST'):
        return None
    if os.environ.get('ACQUISITION_DISABLE_SYSTEM_PROXY', '').strip() == '1':
        return None
    if target_url:
        try:
            host = urlsplit(target_url).hostname or ''
            if _is_local_or_private_host(host):
                return None
            # Explicit ACQUISITION_HTTP_PROXY overrides CN-direct bypass; auto-discovered macOS
            # system proxies should NOT hijack China-domestic CDNs / api.tikhub.dev (causes TLS stalls).
            explicit_proxy = _validate_loopback_proxy(os.environ.get('ACQUISITION_HTTP_PROXY'))
            if explicit_proxy:
                return explicit_proxy
            if _is_cn_direct_host(host):
                return None
        except ValueError:
            pass

    for env_name in ('ACQUISITION_HTTP_PROXY', 'HTTPS_PROXY', 'https_proxy', 'HTTP_PROXY', 'http_proxy'):
        cand = _validate_loopback_proxy(os.environ.get(env_name))
        if cand:
            return cand

    if sys.platform == 'darwin':
        try:
            proxies = urllib.request.getproxies()
        except Exception:
            proxies = {}
        for key in ('https', 'http'):
            cand = _validate_loopback_proxy(proxies.get(key))
            if cand:
                return cand
    return None
