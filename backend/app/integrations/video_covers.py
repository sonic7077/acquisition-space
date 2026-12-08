"""Generate publishing covers through the administrator's image API."""
import base64
import binascii
import ipaddress
from io import BytesIO
import socket
from tempfile import TemporaryDirectory
from pathlib import Path
from urllib.parse import urlsplit

from cryptography.fernet import InvalidToken
import httpx
from PIL import Image, ImageOps

from .common import IntegrationError


FORMATS = {
    'portrait': ('1024x1536', (900, 1200), '竖向 3:4'),
    'landscape': ('1536x1024', (1200, 900), '横向 4:3'),
}
IMAGE_LIMIT = 16 * 1024 * 1024


def _ensure_public_host(url):
    host = (urlsplit(url).hostname or '').strip()
    if not host:
        raise ValueError('生图服务地址缺少有效域名')
    try:
        ip = ipaddress.ip_address(host)
        if not ip.is_global:
            raise ValueError('生图服务地址必须为公网地址')
        return
    except ValueError as exc:
        if '公网地址' in str(exc):
            raise
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ValueError('生图服务域名解析失败') from exc
    if not infos or any(not ipaddress.ip_address(info[4][0]).is_global for info in infos):
        raise ValueError('生图服务地址必须为公网地址')


def endpoint(base_url):
    url = (base_url or '').strip().rstrip('/')
    parts = urlsplit(url)
    if (parts.scheme != 'https' or not parts.hostname or parts.username or parts.password
            or parts.query or parts.fragment or parts.port not in (None, 443)):
        raise ValueError('生图服务地址必须是有效的 HTTPS 地址')
    try:
        ip = ipaddress.ip_address(parts.hostname)
        if not ip.is_global:
            raise ValueError('生图服务地址必须为公网地址')
    except ValueError as exc:
        if '公网地址' in str(exc):
            raise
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


def decoded_image(client, response, service_url):
    if not response.is_success:
        raise IntegrationError(f'生图 API 返回 HTTP {response.status_code}，请核对额度和配置')
    envelope = response.json()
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


def generate(work, config, secrets, title, body, formats=None, *, transport=None):
    selected = tuple(FORMATS) if formats is None else tuple(name for name in FORMATS if name in formats)
    if not selected:
        return
    try:
        url = endpoint(config.get('base_url'))
        if transport is None:
            _ensure_public_host(url)
        key = secrets.decrypt(config.get('api_key_encrypted'))
        model = (config.get('model') or '').strip()
        if not key or not model:
            raise IntegrationError('请在系统设置中填写生图模型和 API Key')
        with TemporaryDirectory(prefix='.hd-covers-', dir=work) as scratch, httpx.Client(
            timeout=httpx.Timeout(110, connect=15), trust_env=False, follow_redirects=False, transport=transport,
        ) as client:
            pending = Path(scratch)
            for name in selected:
                size, dimensions, aspect = FORMATS[name]
                response = client.post(url, headers={'Authorization': f'Bearer {key}'}, json={
                    'model': model, 'prompt': cover_prompt(aspect, title, body), 'n': 1, 'size': size, 'quality': 'high',
                })
                raw = decoded_image(client, response, url)
                with Image.open(BytesIO(raw), formats=('PNG', 'JPEG', 'WEBP')) as source:
                    if (source.width < dimensions[0] or source.height < dimensions[1]
                            or source.width * source.height > 20_000_000):
                        raise IntegrationError('生图 API 返回的封面分辨率不符合高清要求')
                    ImageOps.fit(source.convert('RGB'), dimensions, Image.Resampling.LANCZOS).save(pending / f'cover-{name}.png')
            for name in selected:
                file = f'cover-{name}.png'
                (pending / file).replace(work / file)
    except (httpx.HTTPError, InvalidToken, ValueError, binascii.Error, OSError, Image.DecompressionBombError) as exc:
        raise IntegrationError(f'高清封面生成失败（{type(exc).__name__}），请核对生图 API 配置') from None
