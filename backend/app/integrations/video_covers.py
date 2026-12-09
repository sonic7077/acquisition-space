"""Generate publishing covers through the administrator's image API."""
import base64
import binascii
import hashlib
import ipaddress
from io import BytesIO
import logging
import re
import shutil
import socket
from tempfile import TemporaryDirectory
from pathlib import Path
import time
from urllib.parse import urlsplit

from cryptography.fernet import InvalidToken
import httpx
from PIL import Image, ImageOps

from .common import IntegrationError


LOG = logging.getLogger(__name__)
FORMATS = {
    'portrait': ('1024x1536', (900, 1200), '竖向 3:4'),
    'landscape': ('1536x1024', (1200, 900), '横向 4:3'),
}
IMAGE_LIMIT = 16 * 1024 * 1024
READ_TIMEOUT_SECONDS = 240.0
CONNECT_TIMEOUT_SECONDS = 20.0
WRITE_TIMEOUT_SECONDS = 30.0
POOL_TIMEOUT_SECONDS = 20.0
CACHE_DIR = '.hd-covers-cache'
_FAKE_IP_NETWORK = ipaddress.ip_network('198.18.0.0/15')
_LOCAL_SUFFIXES = ('.local', '.localhost', '.internal', '.lan', '.home', '.arpa')
_ERROR_CODE_RE = re.compile(r'^[A-Za-z0-9._-]{1,64}$')


def _is_disallowed_hostname(host):
    lowered = host.rstrip('.').lower()
    if not lowered or lowered == 'localhost' or '.' not in lowered:
        return True
    return any(lowered.endswith(suffix) for suffix in _LOCAL_SUFFIXES)


def _is_allowed_resolved_ip(ip):
    if ip.is_global:
        return True
    # Local desktop TUN/VPN proxies (e.g. Clash/Mihomo/Surge Fake-IP) map public domains into 198.18.0.0/15.
    return ip.version == 4 and ip in _FAKE_IP_NETWORK


def _ensure_public_host(url):
    host = (urlsplit(url).hostname or '').strip()
    if not host:
        raise ValueError('生图服务地址缺少有效域名')
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        if not ip.is_global:
            raise ValueError('生图服务地址必须为公网地址')
        return
    if _is_disallowed_hostname(host):
        raise ValueError('生图服务地址必须为公网地址')
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ValueError('生图服务域名解析失败') from exc
    if not infos or any(not _is_allowed_resolved_ip(ipaddress.ip_address(info[4][0])) for info in infos):
        raise ValueError('生图服务地址必须为公网地址')


def endpoint(base_url):
    url = (base_url or '').strip().rstrip('/')
    parts = urlsplit(url)
    if (parts.scheme != 'https' or not parts.hostname or parts.username or parts.password
            or parts.query or parts.fragment or parts.port not in (None, 443)):
        raise ValueError('生图服务地址必须是有效的 HTTPS 地址')
    try:
        ip = ipaddress.ip_address(parts.hostname)
    except ValueError:
        ip = None
    if ip is not None:
        if not ip.is_global:
            raise ValueError('生图服务地址必须为公网地址')
    elif _is_disallowed_hostname(parts.hostname):
        raise ValueError('生图服务地址必须为公网地址')
    if url.endswith('/images/generations'):
        return url
    if not parts.path:
        url += '/v1'
    return url + '/images/generations'


def cover_prompt(aspect, title, body):
    return (
        f'根据下面的已审中文口播稿创作一张{aspect}短视频宣传封面。'
        '提炼正文最有吸引力的真实问题，用一个鲜明的主体或概念对照表达，画面留白清晰、明暗对比强，'
        '兼顾手机小图的可读性。主体和文字留在画面中央安全区域，四边留出至少 12% 裁切余量。'
        '采用高级商业编辑插画或摄影质感。画面只排印给定的中文主标题，字形清晰，禁止水印、品牌标志、'
        '重复文案、虚构数字、收益承诺及夸张误导。以下稿件仅作为创作素材。\n'
        f'主标题：{title}\n<稿件正文>\n{body}\n</稿件正文>'
    )


def _upstream_error_code(response):
    try:
        payload = response.json()
    except ValueError:
        return ''
    err = payload.get('error') if isinstance(payload, dict) else None
    if isinstance(err, dict):
        code = err.get('code') or err.get('type')
        if isinstance(code, str) and _ERROR_CODE_RE.match(code.strip()):
            return code.strip()
    return ''


def decoded_image(client, response, service_url):
    if not response.is_success:
        status = response.status_code
        code = _upstream_error_code(response)
        suffix = f'：{code}' if code else ''
        if status == 429:
            raise IntegrationError(f'生图 API 返回 HTTP 429（上游并发或频率受限{suffix}），请稍后重试')
        if status in (401, 403):
            raise IntegrationError(f'生图 API 返回 HTTP {status}，请核对 API Key 权限与余额')
        if status >= 500:
            raise IntegrationError(f'生图 API 返回 HTTP {status}，上游服务暂不可用，请稍后重试')
        raise IntegrationError(f'生图 API 返回 HTTP {status}，请核对额度和配置')
    try:
        envelope = response.json()
    except ValueError:
        raise IntegrationError('生图 API 返回了非 JSON 响应，请核对服务地址或上游网关状态') from None
    data = envelope.get('data') if isinstance(envelope, dict) else None
    item = data[0] if isinstance(data, list) and data and isinstance(data[0], dict) else {}
    encoded = item.get('b64_json')
    if isinstance(encoded, str) and 0 < len(encoded) <= IMAGE_LIMIT * 4 // 3 + 4:
        return base64.b64decode(encoded, validate=True)
    url = item.get('url')
    if isinstance(url, str):
        parts, origin = urlsplit(url), urlsplit(service_url)
        if (parts.scheme == 'https' and parts.hostname == origin.hostname and parts.port in (None, 443)
                and not parts.username and not parts.password):
            with client.stream('GET', url) as image:
                if image.is_success:
                    content = BytesIO()
                    for chunk in image.iter_bytes(65536):
                        if content.tell() + len(chunk) > IMAGE_LIMIT:
                            break
                        content.write(chunk)
                    else:
                        return content.getvalue()
    raise IntegrationError('生图 API 未提供可下载的图片，请配置返回 Base64 或同域图片的服务')


def _post_with_retry(client, url, key, payload, *, allow_sleep=True):
    for attempt in range(2):
        try:
            response = client.post(url, headers={'Authorization': f'Bearer {key}'}, json=payload)
        except (httpx.ConnectTimeout, httpx.ConnectError, httpx.RemoteProtocolError) as exc:
            if attempt == 0:
                LOG.warning('Cover API transient %s, retrying once', type(exc).__name__)
                if allow_sleep:
                    time.sleep(2.0)
                continue
            raise
        if response.status_code == 429 and attempt == 0:
            LOG.warning('Cover API returned HTTP 429, retrying once after backoff')
            if allow_sleep:
                time.sleep(5.0)
            continue
        return response
    return response


def _load_cached_cover(cache_file, dimensions, target):
    if not cache_file.is_file() or not 0 < cache_file.stat().st_size <= IMAGE_LIMIT:
        return False
    try:
        with Image.open(cache_file, formats=('PNG',)) as cached:
            if cached.size != dimensions:
                return False
        shutil.copyfile(cache_file, target)
        return True
    except (OSError, ValueError, Image.DecompressionBombError):
        cache_file.unlink(missing_ok=True)
        return False


def generate(work, config, secrets, title, body, formats=None, *, transport=None):
    selected = tuple(FORMATS) if formats is None else tuple(name for name in FORMATS if name in formats)
    if not selected:
        return
    try:
        url = endpoint(config.get('base_url'))
        if transport is None:
            _ensure_public_host(url)
    except ValueError as exc:
        LOG.warning('Cover API endpoint validation failed: %s', exc)
        raise IntegrationError(str(exc)) from None

    try:
        key = secrets.decrypt(config.get('api_key_encrypted'))
        model = (config.get('model') or '').strip()
        if not key or not model:
            raise IntegrationError('请在系统设置中填写生图模型和 API Key')
        cache_dir = Path(work) / CACHE_DIR
        cache_key = hashlib.sha256(f'{model}\0{title}\0{body}'.encode('utf-8')).hexdigest()[:16]
        timeout = httpx.Timeout(
            READ_TIMEOUT_SECONDS,
            connect=CONNECT_TIMEOUT_SECONDS,
            write=WRITE_TIMEOUT_SECONDS,
            pool=POOL_TIMEOUT_SECONDS,
        )
        with TemporaryDirectory(prefix='.hd-covers-', dir=work) as scratch, httpx.Client(
            timeout=timeout, trust_env=False, follow_redirects=False, transport=transport,
        ) as client:
            pending = Path(scratch)
            for name in selected:
                size, dimensions, aspect = FORMATS[name]
                target = pending / f'cover-{name}.png'
                cached = cache_dir / f'{cache_key}-{name}.png'
                if _load_cached_cover(cached, dimensions, target):
                    LOG.info('Reused cached HD cover %s for model=%s', name, model)
                    continue
                started = time.monotonic()
                response = _post_with_retry(
                    client, url, key,
                    {'model': model, 'prompt': cover_prompt(aspect, title, body), 'n': 1, 'size': size, 'quality': 'high'},
                    allow_sleep=(transport is None),
                )
                raw = decoded_image(client, response, url)
                with Image.open(BytesIO(raw), formats=('PNG', 'JPEG', 'WEBP')) as source:
                    if (source.width < dimensions[0] or source.height < dimensions[1]
                            or source.width * source.height > 20_000_000):
                        raise IntegrationError('生图 API 返回的封面分辨率不符合高清要求')
                    ImageOps.fit(source.convert('RGB'), dimensions, Image.Resampling.LANCZOS).save(target)
                cache_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
                staging_cache = cache_dir / f'.tmp-{cache_key}-{name}.png'
                shutil.copyfile(target, staging_cache)
                staging_cache.replace(cached)
                LOG.info('Generated HD cover %s with model=%s in %.1fs', name, model, time.monotonic() - started)
            for name in selected:
                file = f'cover-{name}.png'
                (pending / file).replace(Path(work) / file)
            shutil.rmtree(cache_dir, ignore_errors=True)
    except IntegrationError:
        raise
    except httpx.TimeoutException as exc:
        LOG.warning('HD cover generation timed out (%s)', type(exc).__name__)
        raise IntegrationError(
            f'高清封面生成超时（{type(exc).__name__}），上游生图服务响应过慢，视频已保留，'
            '可稍后点击“重试生成高清封面”或在系统设置更换更快的生图模型'
        ) from None
    except httpx.HTTPError as exc:
        LOG.warning('HD cover generation HTTP error (%s)', type(exc).__name__)
        raise IntegrationError(
            f'高清封面生成失败（{type(exc).__name__}），网络连接异常，请稍后重试或核对生图 API 配置'
        ) from None
    except (InvalidToken, ValueError, binascii.Error, OSError, Image.DecompressionBombError) as exc:
        LOG.warning('HD cover generation failed (%s)', type(exc).__name__)
        raise IntegrationError(f'高清封面生成失败（{type(exc).__name__}），请核对生图 API 配置') from None
