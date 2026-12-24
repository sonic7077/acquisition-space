"""Unified Local + Object Storage (Aliyun OSS / Tencent COS / S3-compatible) engine.

Implements zero-SDK pure-Python signing and HTTP transport via ``httpx``:
- Aliyun OSS native V1 signature (``Authorization: OSS <ak>:<sig>`` & query presign)
- Standard AWS Signature V4 (Tencent COS, AWS S3, MinIO, Cloudflare R2, Huawei OBS, Volcengine TOS)
- Dual endpoints: ``internal_endpoint`` for server-side intranet read/write,
  ``endpoint`` / ``public_domain`` for browser & executor-agent presigned URLs.
- Seamless dual-read fallback so legacy ``.data/`` files and newly uploaded OSS objects
  coexist transparently without downtime.
"""
from __future__ import annotations

import base64
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import email.utils
import hashlib
import hmac
import io
import json
import logging
import mimetypes
import os
from pathlib import Path
import shutil
import sqlite3
import tarfile
import tempfile
import time
from typing import Any, Iterator
from urllib.parse import quote, urlencode, urlparse

from fastapi import HTTPException
from fastapi.responses import FileResponse, RedirectResponse, StreamingResponse
import httpx
from sqlalchemy import select

from .db import Record, live_record, now, uid

LOG = logging.getLogger(__name__)

VALID_OSS_PROVIDERS = ('auto', 'aliyun_oss', 'tencent_cos', 's3_compatible')


class ObjectStorageError(RuntimeError):
    """Raised when an object storage operation fails."""

    def __init__(self, message: str, *, status_code: int = 0, code: str = '') -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code


def _uri_encode(value: str, *, safe: str = '~') -> str:
    return quote(value, safe=safe)


def _normalize_prefix(raw: str | None) -> str:
    cleaned = '/'.join(part.strip() for part in str(raw or '').replace('\\', '/').split('/') if part.strip() and part.strip() != '..')
    return cleaned


def _parse_endpoint_url(raw: str | None, bucket: str = '') -> tuple[str, str, str]:
    """Return ``(scheme, host, base_path)`` with accidental ``<bucket>.`` prefix stripped."""
    text = str(raw or '').strip()
    if not text:
        return ('https', '', '')
    if '://' not in text:
        text = 'https://' + text
    parsed = urlparse(text)
    scheme = (parsed.scheme or 'https').lower()
    if scheme not in ('http', 'https'):
        scheme = 'https'
    host = (parsed.netloc or '').strip().rstrip('/')
    b_clean = str(bucket or '').strip()
    if b_clean and host.lower().startswith(b_clean.lower() + '.'):
        rest = host[len(b_clean) + 1 :]
        # Only strip bucket prefix when remaining host still looks like a multi-label domain
        if '.' in rest:
            host = rest
    base_path = (parsed.path or '').rstrip('/')
    return (scheme, host, base_path)


def _detect_provider(provider: str, endpoint_host: str) -> str:
    p = str(provider or 'auto').strip().lower()
    if p in ('aliyun_oss', 'tencent_cos', 's3_compatible'):
        return p
    low = endpoint_host.lower()
    if low.endswith('.aliyuncs.com'):
        return 'aliyun_oss'
    if low.endswith('.myqcloud.com'):
        return 'tencent_cos'
    return 's3_compatible'


def _infer_region(region: str, endpoint_host: str) -> str:
    r = str(region or '').strip()
    if r:
        return r
    low = endpoint_host.lower()
    # oss-cn-beijing-internal.aliyuncs.com -> cn-beijing
    if low.endswith('.aliyuncs.com'):
        first = low.split('.')[0]
        if first.startswith('oss-'):
            first = first[4:]
        if first.endswith('-internal'):
            first = first[:-9]
        return first or 'cn-hangzhou'
    # cos.ap-shanghai.myqcloud.com -> ap-shanghai
    if '.myqcloud.com' in low:
        parts = low.split('.')
        if len(parts) >= 4 and parts[0] == 'cos':
            return parts[1]
    if '.amazonaws.com' in low:
        parts = low.split('.')
        if len(parts) >= 4 and parts[0].startswith('s3'):
            if parts[1] != 'amazonaws':
                return parts[1]
    return 'auto'


def _extract_xml_tag(xml_text: str, tag: str) -> str:
    open_tag = f'<{tag}>'
    close_tag = f'</{tag}>'
    start = xml_text.find(open_tag)
    if start == -1:
        return ''
    start += len(open_tag)
    end = xml_text.find(close_tag, start)
    if end == -1:
        return ''
    return xml_text[start:end].strip()


def _friendly_oss_error(method: str, status_code: int, body_text: str) -> ObjectStorageError:
    code = _extract_xml_tag(body_text, 'Code')
    msg = _extract_xml_tag(body_text, 'Message')
    hint = ''
    if code in ('InvalidAccessKeyId', 'NoSuchKeyId'):
        hint = '（AccessKey ID 不存在或已禁用，请核对密钥）'
    elif code == 'SignatureDoesNotMatch':
        hint = '（AccessKey Secret 签名不匹配，请重新输入密钥并确认厂商类型）'
    elif code == 'NoSuchBucket':
        hint = '（Bucket 名称不存在或所属地域 Endpoint 填写有误）'
    elif code == 'AccessDenied':
        hint = '（RAM/子账号权限不足或 Bucket 策略拒绝读写，请授予 PutObject/GetObject/DeleteObject 权限）'
    detail = f'OSS {method} 请求失败 (HTTP {status_code}'
    if code:
        detail += f' {code}'
    detail += ')'
    if msg:
        detail += f'：{msg[:180]}'
    if hint:
        detail += hint
    return ObjectStorageError(detail, status_code=status_code, code=code)


def _content_disposition(filename: str | None, *, inline: bool) -> str | None:
    if inline and not filename:
        return None
    disp_type = 'inline' if inline else 'attachment'
    if not filename:
        return disp_type
    clean = Path(str(filename)).name.replace('"', '').replace('\r', '').replace('\n', '') or 'download'
    ascii_fallback = ''.join(ch if 32 <= ord(ch) < 127 and ch not in ';\\' else '_' for ch in clean) or 'download'
    encoded = quote(clean, safe='')
    return f"{disp_type}; filename=\"{ascii_fallback}\"; filename*=UTF-8''{encoded}"


@dataclass(frozen=True)
class OssConfig:
    enabled: bool = False
    provider: str = 'auto'
    bucket: str = ''
    endpoint: str = ''
    internal_endpoint: str = ''
    public_domain: str = ''
    region: str = ''
    prefix: str = 'acq'
    access_key_id: str = ''
    access_key_secret: str = ''
    path_style: bool = False
    direct_upload: bool = False

    @property
    def public_endpoint_parts(self) -> tuple[str, str, str]:
        return _parse_endpoint_url(self.endpoint, self.bucket)

    @property
    def api_endpoint_parts(self) -> tuple[str, str, str]:
        if self.internal_endpoint.strip():
            return _parse_endpoint_url(self.internal_endpoint, self.bucket)
        return self.public_endpoint_parts

    @property
    def resolved_provider(self) -> str:
        _, host, _ = self.public_endpoint_parts
        if not host:
            _, host, _ = self.api_endpoint_parts
        return _detect_provider(self.provider, host)

    @property
    def resolved_region(self) -> str:
        _, host, _ = self.public_endpoint_parts
        if not host:
            _, host, _ = self.api_endpoint_parts
        return _infer_region(self.region, host)

    @property
    def normalized_prefix(self) -> str:
        return _normalize_prefix(self.prefix)

    @property
    def is_configured(self) -> bool:
        _, host, _ = self.api_endpoint_parts
        return bool(
            self.bucket.strip()
            and host
            and self.access_key_id.strip()
            and self.access_key_secret.strip()
        )

    @property
    def is_active(self) -> bool:
        return bool(self.enabled and self.is_configured)


class ObjectStorageClient:
    """Pure-Python dual-signature (Aliyun OSS V1 + AWS SigV4) object storage client."""

    def __init__(
        self,
        config: OssConfig,
        *,
        transport: httpx.BaseTransport | None = None,
        timeout: httpx.Timeout | None = None,
    ) -> None:
        self.config = config
        self._transport = transport
        self._timeout = timeout or httpx.Timeout(connect=10.0, read=120.0, write=120.0, pool=10.0)

    def build_key(self, logical_path: str) -> str:
        rel = str(logical_path or '').lstrip('/').replace('\\', '/')
        pfx = self.config.normalized_prefix
        if pfx and not rel.startswith(pfx + '/'):
            return f'{pfx}/{rel}'
        return rel

    def _http_client(self) -> httpx.Client:
        return httpx.Client(
            transport=self._transport,
            timeout=self._timeout,
            follow_redirects=True,
            trust_env=False,
        )

    def _target_url_and_host(
        self,
        object_key: str,
        *,
        use_public: bool,
    ) -> tuple[str, str, str, bool]:
        """Return ``(base_url_without_query, host_header, canonical_uri_path, is_custom_cname)``."""
        key_clean = object_key.lstrip('/')
        encoded_key = _uri_encode(key_clean, safe='/~')
        bucket = self.config.bucket.strip()

        if use_public and self.config.public_domain.strip():
            raw_dom = self.config.public_domain.strip()
            if '://' not in raw_dom:
                raw_dom = 'https://' + raw_dom
            parsed = urlparse(raw_dom)
            scheme = (parsed.scheme or 'https').lower()
            host = (parsed.netloc or '').strip().rstrip('/')
            base_path = (parsed.path or '').rstrip('/')
            uri_path = f'{base_path}/{encoded_key}' if base_path else f'/{encoded_key}'
            return (f'{scheme}://{host}{uri_path}', host, uri_path, True)

        scheme, endpoint_host, base_path = (
            self.config.public_endpoint_parts if use_public else self.config.api_endpoint_parts
        )
        if not endpoint_host:
            scheme, endpoint_host, base_path = self.config.api_endpoint_parts

        use_path_style = bool(self.config.path_style)
        if self.config.resolved_provider == 'aliyun_oss':
            use_path_style = False

        if use_path_style:
            host = endpoint_host
            uri_path = f'{base_path}/{_uri_encode(bucket)}/{encoded_key}' if base_path else f'/{_uri_encode(bucket)}/{encoded_key}'
        else:
            host = f'{bucket}.{endpoint_host}'
            uri_path = f'{base_path}/{encoded_key}' if base_path else f'/{encoded_key}'
        return (f'{scheme}://{host}{uri_path}', host, uri_path, False)

    # ---- Aliyun OSS V1 Signing ----

    def _sign_aliyun_headers(
        self,
        method: str,
        object_key: str,
        *,
        content_type: str = '',
        extra_headers: dict[str, str] | None = None,
    ) -> dict[str, str]:
        date_gmt = email.utils.formatdate(usegmt=True)
        headers: dict[str, str] = {'Date': date_gmt}
        if content_type:
            headers['Content-Type'] = content_type
        if extra_headers:
            headers.update(extra_headers)

        oss_headers: list[tuple[str, str]] = []
        for hk, hv in headers.items():
            low = hk.lower().strip()
            if low.startswith('x-oss-'):
                oss_headers.append((low, hv.strip()))
        oss_headers.sort(key=lambda pair: pair[0])
        canonical_oss_headers = ''.join(f'{k}:{v}\n' for k, v in oss_headers)
        canonical_resource = f'/{self.config.bucket.strip()}/{object_key.lstrip("/")}'
        string_to_sign = f'{method.upper()}\n\n{content_type}\n{date_gmt}\n{canonical_oss_headers}{canonical_resource}'
        sig = base64.b64encode(
            hmac.new(
                self.config.access_key_secret.strip().encode('utf-8'),
                string_to_sign.encode('utf-8'),
                hashlib.sha1,
            ).digest()
        ).decode('ascii')
        headers['Authorization'] = f'OSS {self.config.access_key_id.strip()}:{sig}'
        return headers

    def _presign_aliyun_url(
        self,
        method: str,
        object_key: str,
        *,
        expires: int,
        overrides: dict[str, str],
        use_public: bool,
    ) -> str:
        base_url, _, _, _ = self._target_url_and_host(object_key, use_public=use_public)
        exp_ts = int(time.time()) + max(30, int(expires))
        canonical_resource = f'/{self.config.bucket.strip()}/{object_key.lstrip("/")}'
        if overrides:
            sub = '&'.join(f'{k}={overrides[k]}' for k in sorted(overrides))
            canonical_resource = f'{canonical_resource}?{sub}'
        string_to_sign = f'{method.upper()}\n\n\n{exp_ts}\n{canonical_resource}'
        sig = base64.b64encode(
            hmac.new(
                self.config.access_key_secret.strip().encode('utf-8'),
                string_to_sign.encode('utf-8'),
                hashlib.sha1,
            ).digest()
        ).decode('ascii')
        params: dict[str, str] = {
            'OSSAccessKeyId': self.config.access_key_id.strip(),
            'Expires': str(exp_ts),
            'Signature': sig,
            **overrides,
        }
        return f'{base_url}?{urlencode(params, quote_via=quote)}'

    # ---- AWS Signature V4 Signing (COS / S3 / MinIO / R2) ----

    def _s3_signing_key(self, datestamp: str) -> bytes:
        secret = ('AWS4' + self.config.access_key_secret.strip()).encode('utf-8')
        k_date = hmac.new(secret, datestamp.encode('utf-8'), hashlib.sha256).digest()
        k_region = hmac.new(k_date, self.config.resolved_region.encode('utf-8'), hashlib.sha256).digest()
        k_service = hmac.new(k_region, b's3', hashlib.sha256).digest()
        return hmac.new(k_service, b'aws4_request', hashlib.sha256).digest()

    def _sign_s3v4_headers(
        self,
        method: str,
        host: str,
        canonical_uri: str,
        *,
        payload_hash: str,
        content_type: str = '',
        extra_headers: dict[str, str] | None = None,
    ) -> dict[str, str]:
        now_utc = datetime.now(timezone.utc)
        amz_date = now_utc.strftime('%Y%m%dT%H%M%SZ')
        datestamp = now_utc.strftime('%Y%m%d')
        region = self.config.resolved_region

        headers: dict[str, str] = {
            'Host': host,
            'x-amz-date': amz_date,
            'x-amz-content-sha256': payload_hash,
        }
        if content_type:
            headers['Content-Type'] = content_type
        if extra_headers:
            headers.update(extra_headers)

        lower_map = {k.lower().strip(): ' '.join(v.strip().split()) for k, v in headers.items()}
        signed_names = sorted(lower_map.keys())
        canonical_headers = ''.join(f'{k}:{lower_map[k]}\n' for k in signed_names)
        signed_headers_str = ';'.join(signed_names)

        canonical_request = '\n'.join([
            method.upper(),
            canonical_uri,
            '',
            canonical_headers,
            signed_headers_str,
            payload_hash,
        ])
        scope = f'{datestamp}/{region}/s3/aws4_request'
        string_to_sign = '\n'.join([
            'AWS4-HMAC-SHA256',
            amz_date,
            scope,
            hashlib.sha256(canonical_request.encode('utf-8')).hexdigest(),
        ])
        sig = hmac.new(self._s3_signing_key(datestamp), string_to_sign.encode('utf-8'), hashlib.sha256).hexdigest()
        headers['Authorization'] = (
            f'AWS4-HMAC-SHA256 Credential={self.config.access_key_id.strip()}/{scope}, '
            f'SignedHeaders={signed_headers_str}, Signature={sig}'
        )
        return headers

    def _presign_s3v4_url(
        self,
        method: str,
        object_key: str,
        *,
        expires: int,
        overrides: dict[str, str],
        use_public: bool,
    ) -> str:
        base_url, host, canonical_uri, _ = self._target_url_and_host(object_key, use_public=use_public)
        now_utc = datetime.now(timezone.utc)
        amz_date = now_utc.strftime('%Y%m%dT%H%M%SZ')
        datestamp = now_utc.strftime('%Y%m%d')
        region = self.config.resolved_region
        scope = f'{datestamp}/{region}/s3/aws4_request'
        exp_sec = max(30, min(int(expires), 604800))

        query_params: dict[str, str] = {
            'X-Amz-Algorithm': 'AWS4-HMAC-SHA256',
            'X-Amz-Credential': f'{self.config.access_key_id.strip()}/{scope}',
            'X-Amz-Date': amz_date,
            'X-Amz-Expires': str(exp_sec),
            'X-Amz-SignedHeaders': 'host',
            **overrides,
        }
        sorted_items = sorted(query_params.items(), key=lambda kv: (kv[0], kv[1]))
        canonical_query = '&'.join(f'{_uri_encode(k)}={_uri_encode(v)}' for k, v in sorted_items)
        canonical_request = '\n'.join([
            method.upper(),
            canonical_uri,
            canonical_query,
            f'host:{host}\n',
            'host',
            'UNSIGNED-PAYLOAD',
        ])
        string_to_sign = '\n'.join([
            'AWS4-HMAC-SHA256',
            amz_date,
            scope,
            hashlib.sha256(canonical_request.encode('utf-8')).hexdigest(),
        ])
        sig = hmac.new(self._s3_signing_key(datestamp), string_to_sign.encode('utf-8'), hashlib.sha256).hexdigest()
        return f'{base_url}?{canonical_query}&X-Amz-Signature={sig}'

    # ---- Unified Operations ----

    def _signed_request_args(
        self,
        method: str,
        object_key: str,
        *,
        payload_hash: str = 'UNSIGNED-PAYLOAD',
        content_type: str = '',
        extra_headers: dict[str, str] | None = None,
    ) -> tuple[str, dict[str, str]]:
        url, host, canonical_uri, _ = self._target_url_and_host(object_key, use_public=False)
        if self.config.resolved_provider == 'aliyun_oss':
            headers = self._sign_aliyun_headers(
                method,
                object_key,
                content_type=content_type,
                extra_headers=extra_headers,
            )
            headers.setdefault('Host', host)
        else:
            headers = self._sign_s3v4_headers(
                method,
                host,
                canonical_uri,
                payload_hash=payload_hash,
                content_type=content_type,
                extra_headers=extra_headers,
            )
        return url, headers

    def put_bytes(
        self,
        object_key: str,
        data: bytes,
        *,
        content_type: str = 'application/octet-stream',
    ) -> dict[str, Any]:
        key = object_key.lstrip('/')
        sha256_hex = hashlib.sha256(data).hexdigest()
        url, headers = self._signed_request_args(
            'PUT',
            key,
            payload_hash=sha256_hex,
            content_type=content_type or 'application/octet-stream',
        )
        try:
            with self._http_client() as client:
                resp = client.put(url, content=data, headers=headers)
        except httpx.HTTPError as exc:
            raise ObjectStorageError(f'连接 OSS 失败：{type(exc).__name__}: {str(exc)[:160]}') from exc
        if resp.status_code not in (200, 201):
            raise _friendly_oss_error('PUT', resp.status_code, resp.text)
        return {
            'object_key': key,
            'bytes': len(data),
            'sha256': sha256_hex,
            'etag': (resp.headers.get('etag') or '').strip('"'),
        }

    def put_file(
        self,
        object_key: str,
        file_path: Path,
        *,
        content_type: str = 'application/octet-stream',
        sha256_hex: str | None = None,
    ) -> dict[str, Any]:
        key = object_key.lstrip('/')
        size = file_path.stat().st_size
        if not sha256_hex:
            with file_path.open('rb') as stream:
                sha256_hex = hashlib.file_digest(stream, 'sha256').hexdigest()
        url, headers = self._signed_request_args(
            'PUT',
            key,
            payload_hash=sha256_hex,
            content_type=content_type or 'application/octet-stream',
            extra_headers={'Content-Length': str(size)},
        )

        def _file_chunks() -> Iterator[bytes]:
            with file_path.open('rb') as fh:
                while True:
                    chunk = fh.read(1024 * 1024)
                    if not chunk:
                        break
                    yield chunk

        try:
            with self._http_client() as client:
                if size <= 8 * 1024 * 1024:
                    resp = client.put(url, content=file_path.read_bytes(), headers=headers)
                else:
                    resp = client.put(url, content=_file_chunks(), headers=headers)
        except httpx.HTTPError as exc:
            raise ObjectStorageError(f'上传文件至 OSS 失败：{type(exc).__name__}: {str(exc)[:160]}') from exc
        if resp.status_code not in (200, 201):
            raise _friendly_oss_error('PUT', resp.status_code, resp.text)
        return {
            'object_key': key,
            'bytes': size,
            'sha256': sha256_hex,
            'etag': (resp.headers.get('etag') or '').strip('"'),
        }

    def get_bytes(self, object_key: str) -> bytes:
        key = object_key.lstrip('/')
        url, headers = self._signed_request_args('GET', key)
        try:
            with self._http_client() as client:
                resp = client.get(url, headers=headers)
        except httpx.HTTPError as exc:
            raise ObjectStorageError(f'从 OSS 读取失败：{type(exc).__name__}: {str(exc)[:160]}') from exc
        if resp.status_code == 404:
            raise FileNotFoundError(key)
        if resp.status_code != 200:
            raise _friendly_oss_error('GET', resp.status_code, resp.text)
        return resp.content

    def download_to_path(self, object_key: str, target_path: Path) -> int:
        key = object_key.lstrip('/')
        url, headers = self._signed_request_args('GET', key)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        total = 0
        try:
            with self._http_client() as client:
                with client.stream('GET', url, headers=headers) as resp:
                    if resp.status_code == 404:
                        raise FileNotFoundError(key)
                    if resp.status_code != 200:
                        body = resp.read().decode('utf-8', errors='replace')
                        raise _friendly_oss_error('GET', resp.status_code, body)
                    with target_path.open('wb') as out:
                        for chunk in resp.iter_bytes(chunk_size=1024 * 1024):
                            if chunk:
                                out.write(chunk)
                                total += len(chunk)
        except httpx.HTTPError as exc:
            target_path.unlink(missing_ok=True)
            raise ObjectStorageError(f'从 OSS 流式下载失败：{type(exc).__name__}: {str(exc)[:160]}') from exc
        except Exception:
            target_path.unlink(missing_ok=True)
            raise
        return total

    def head_object(self, object_key: str) -> dict[str, Any]:
        key = object_key.lstrip('/')
        url, headers = self._signed_request_args('HEAD', key)
        try:
            with self._http_client() as client:
                resp = client.head(url, headers=headers)
        except httpx.HTTPError as exc:
            raise ObjectStorageError(f'查询 OSS 对象元数据失败：{type(exc).__name__}: {str(exc)[:160]}') from exc
        if resp.status_code == 404:
            return {'exists': False, 'bytes': 0, 'etag': '', 'content_type': ''}
        if resp.status_code != 200:
            raise _friendly_oss_error('HEAD', resp.status_code, resp.text)
        cl = resp.headers.get('content-length') or '0'
        return {
            'exists': True,
            'bytes': int(cl) if cl.isdigit() else 0,
            'etag': (resp.headers.get('etag') or '').strip('"'),
            'content_type': resp.headers.get('content-type') or 'application/octet-stream',
        }

    def copy_object(self, source_key: str, dest_key: str) -> None:
        src = source_key.lstrip('/')
        dst = dest_key.lstrip('/')
        bucket = self.config.bucket.strip()
        encoded_source = f'/{_uri_encode(bucket)}/{_uri_encode(src, safe="/~")}'
        header_name = 'x-oss-copy-source' if self.config.resolved_provider == 'aliyun_oss' else 'x-amz-copy-source'
        url, headers = self._signed_request_args(
            'PUT',
            dst,
            extra_headers={header_name: encoded_source},
        )
        try:
            with self._http_client() as client:
                resp = client.put(url, content=b'', headers=headers)
        except httpx.HTTPError as exc:
            raise ObjectStorageError(f'复制 OSS 对象失败：{type(exc).__name__}: {str(exc)[:160]}') from exc
        if resp.status_code not in (200, 201):
            raise _friendly_oss_error('COPY', resp.status_code, resp.text)

    def delete_object(self, object_key: str) -> None:
        key = object_key.lstrip('/')
        if not key:
            return
        url, headers = self._signed_request_args('DELETE', key)
        try:
            with self._http_client() as client:
                resp = client.delete(url, headers=headers)
        except httpx.HTTPError as exc:
            LOG.warning('OSS DELETE %s network warning: %s', key, exc)
            return
        if resp.status_code not in (200, 204, 404):
            LOG.warning('OSS DELETE %s returned HTTP %s', key, resp.status_code)

    def presign_url(
        self,
        method: str,
        object_key: str,
        *,
        expires: int = 900,
        response_content_type: str | None = None,
        download_filename: str | None = None,
        inline: bool = True,
        use_public: bool = True,
    ) -> str:
        key = object_key.lstrip('/')
        overrides: dict[str, str] = {}
        if method.upper() == 'GET':
            disp = _content_disposition(download_filename, inline=inline)
            if disp:
                overrides['response-content-disposition'] = disp
            if response_content_type:
                overrides['response-content-type'] = response_content_type
        if self.config.resolved_provider == 'aliyun_oss':
            return self._presign_aliyun_url(
                method,
                key,
                expires=expires,
                overrides=overrides,
                use_public=use_public,
            )
        return self._presign_s3v4_url(
            method,
            key,
            expires=expires,
            overrides=overrides,
            use_public=use_public,
        )

    def test_connection(self) -> dict[str, Any]:
        """Run a closed-loop write -> read -> head -> presign -> delete probe."""
        started = time.monotonic()
        probe_id = uid()
        probe_key = self.build_key(f'_healthcheck/probe-{probe_id}.txt')
        probe_bytes = f'acquisition-oss-probe:{probe_id}:{now()}'.encode('utf-8')

        self.put_bytes(probe_key, probe_bytes, content_type='text/plain; charset=utf-8')
        try:
            fetched = self.get_bytes(probe_key)
            if fetched != probe_bytes:
                raise ObjectStorageError('OSS 读写校验不一致：读回内容与写入内容不符')
            meta = self.head_object(probe_key)
            presigned = self.presign_url('GET', probe_key, expires=300, use_public=True)
        finally:
            self.delete_object(probe_key)

        elapsed_ms = int((time.monotonic() - started) * 1000)
        parsed_presigned = urlparse(presigned)
        _, api_host, _ = self.config.api_endpoint_parts
        return {
            'ok': True,
            'provider': self.config.resolved_provider,
            'bucket': self.config.bucket.strip(),
            'region': self.config.resolved_region,
            'api_endpoint_host': api_host,
            'presigned_host': parsed_presigned.netloc,
            'prefix': self.config.normalized_prefix,
            'verified_bytes': meta.get('bytes') or len(probe_bytes),
            'latency_ms': elapsed_ms,
            'checked_at': now(),
        }


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name, '').strip().lower()
    if raw in ('1', 'true', 'yes', 'on'):
        return True
    if raw in ('0', 'false', 'no', 'off'):
        return False
    return default


class StorageManager:
    """App-scoped coordinator seamlessly bridging local ``.data/`` and OSS."""

    def __init__(self, app) -> None:
        self.app = app

    def _raw_db_oss_settings(self, db=None) -> dict[str, Any]:
        if db is not None:
            row = db.get(Record, 'system-settings')
            val = (row.payload if row and isinstance(row.payload, dict) else {}) or {}
            oss = val.get('oss')
            return dict(oss) if isinstance(oss, dict) else {}
        with self.app.state.Session() as fresh_db:
            row = fresh_db.get(Record, 'system-settings')
            val = (row.payload if row and isinstance(row.payload, dict) else {}) or {}
            oss = val.get('oss')
            return dict(oss) if isinstance(oss, dict) else {}

    def resolve_config(self, db=None, override: dict[str, Any] | None = None) -> OssConfig:
        saved = self._raw_db_oss_settings(db)
        secrets_store = getattr(self.app.state, 'secrets', None)

        saved_secret = ''
        if saved.get('access_key_secret_encrypted') and secrets_store is not None:
            try:
                saved_secret = secrets_store.decrypt(saved['access_key_secret_encrypted'])
            except Exception:
                saved_secret = ''

        merged: dict[str, Any] = {
            'enabled': saved['enabled'] if 'enabled' in saved else _env_bool('ACQUISITION_OSS_ENABLED', False),
            'provider': saved.get('provider') or os.environ.get('ACQUISITION_OSS_PROVIDER', 'auto'),
            'bucket': saved.get('bucket') if 'bucket' in saved else os.environ.get('ACQUISITION_OSS_BUCKET', ''),
            'endpoint': saved.get('endpoint') if 'endpoint' in saved else os.environ.get('ACQUISITION_OSS_ENDPOINT', ''),
            'internal_endpoint': (
                saved.get('internal_endpoint')
                if 'internal_endpoint' in saved
                else os.environ.get('ACQUISITION_OSS_INTERNAL_ENDPOINT', '')
            ),
            'public_domain': (
                saved.get('public_domain')
                if 'public_domain' in saved
                else os.environ.get('ACQUISITION_OSS_PUBLIC_DOMAIN', '')
            ),
            'region': saved.get('region') if 'region' in saved else os.environ.get('ACQUISITION_OSS_REGION', ''),
            'prefix': saved.get('prefix') if 'prefix' in saved else os.environ.get('ACQUISITION_OSS_PREFIX', 'acq'),
            'access_key_id': (
                saved.get('access_key_id')
                if 'access_key_id' in saved
                else os.environ.get('ACQUISITION_OSS_ACCESS_KEY_ID', '')
            ),
            'access_key_secret': saved_secret or os.environ.get('ACQUISITION_OSS_ACCESS_KEY_SECRET', ''),
            'path_style': (
                bool(saved['path_style'])
                if 'path_style' in saved
                else _env_bool('ACQUISITION_OSS_PATH_STYLE', False)
            ),
            'direct_upload': (
                bool(saved['direct_upload'])
                if 'direct_upload' in saved
                else _env_bool('ACQUISITION_OSS_DIRECT_UPLOAD', False)
            ),
        }

        if isinstance(override, dict):
            for k in (
                'enabled',
                'provider',
                'bucket',
                'endpoint',
                'internal_endpoint',
                'public_domain',
                'region',
                'prefix',
                'access_key_id',
                'path_style',
                'direct_upload',
            ):
                if k in override and override[k] is not None:
                    merged[k] = override[k]
            if isinstance(override.get('access_key_secret'), str) and override['access_key_secret'].strip():
                merged['access_key_secret'] = override['access_key_secret'].strip()

        provider = str(merged.get('provider') or 'auto').strip().lower()
        if provider not in VALID_OSS_PROVIDERS:
            provider = 'auto'

        return OssConfig(
            enabled=bool(merged.get('enabled')),
            provider=provider,
            bucket=str(merged.get('bucket') or '').strip(),
            endpoint=str(merged.get('endpoint') or '').strip(),
            internal_endpoint=str(merged.get('internal_endpoint') or '').strip(),
            public_domain=str(merged.get('public_domain') or '').strip(),
            region=str(merged.get('region') or '').strip(),
            prefix=str(merged.get('prefix') if merged.get('prefix') is not None else 'acq').strip(),
            access_key_id=str(merged.get('access_key_id') or '').strip(),
            access_key_secret=str(merged.get('access_key_secret') or '').strip(),
            path_style=bool(merged.get('path_style')),
            direct_upload=bool(merged.get('direct_upload')),
        )

    def _make_client(self, cfg: OssConfig) -> ObjectStorageClient:
        transport = getattr(self.app.state, 'storage_transport', None)
        return ObjectStorageClient(cfg, transport=transport)

    def active_client(self, db=None) -> ObjectStorageClient | None:
        cfg = self.resolve_config(db)
        if not cfg.is_active:
            return None
        return self._make_client(cfg)

    def read_client(self, db=None) -> ObjectStorageClient | None:
        cfg = self.resolve_config(db)
        if not cfg.is_configured:
            return None
        return self._make_client(cfg)

    def save_bytes(
        self,
        logical_path: str,
        raw: bytes,
        *,
        local_path: Path | None = None,
        content_type: str = 'application/octet-stream',
        keep_local: bool = False,
        db=None,
    ) -> dict[str, Any]:
        """Persist bytes to OSS when active (optionally keeping local copy), else to ``local_path``."""
        client = self.active_client(db)
        if client is not None:
            key = client.build_key(logical_path)
            client.put_bytes(key, raw, content_type=content_type)
            if keep_local and local_path is not None:
                local_path.parent.mkdir(parents=True, exist_ok=True)
                local_path.write_bytes(raw)
            return {'storage_backend': 'oss', 'object_key': key}
        if local_path is None:
            raise RuntimeError('OSS 未启用且未提供本地存储路径')
        local_path.parent.mkdir(parents=True, exist_ok=True)
        local_path.write_bytes(raw)
        return {}

    def save_file(
        self,
        logical_path: str,
        source_path: Path,
        *,
        local_target: Path | None = None,
        content_type: str = 'application/octet-stream',
        sha256_hex: str | None = None,
        keep_local: bool = False,
        link_local: bool = False,
        cleanup_source_on_oss: bool = False,
        db=None,
    ) -> dict[str, Any]:
        """Upload ``source_path`` to OSS when active, or link/copy to ``local_target``."""
        client = self.active_client(db)
        if client is not None:
            key = client.build_key(logical_path)
            client.put_file(key, source_path, content_type=content_type, sha256_hex=sha256_hex)
            if keep_local and local_target is not None and local_target != source_path:
                local_target.parent.mkdir(parents=True, exist_ok=True)
                if link_local:
                    try:
                        os.link(source_path, local_target)
                    except OSError:
                        shutil.copy2(source_path, local_target)
                else:
                    shutil.copy2(source_path, local_target)
            elif cleanup_source_on_oss:
                source_path.unlink(missing_ok=True)
            return {'storage_backend': 'oss', 'object_key': key}

        target = local_target or source_path
        if target != source_path:
            target.parent.mkdir(parents=True, exist_ok=True)
            if link_local:
                try:
                    os.link(source_path, target)
                except OSError:
                    shutil.copy2(source_path, target)
            else:
                shutil.copy2(source_path, target)
        return {}

    def delete_file(self, payload: dict[str, Any] | None, local_path: Path | None = None, *, db=None) -> None:
        if local_path is not None:
            try:
                local_path.unlink(missing_ok=True)
            except OSError:
                pass
        p = payload or {}
        if p.get('storage_backend') == 'oss' and p.get('object_key'):
            client = self.read_client(db)
            if client is not None:
                client.delete_object(str(p['object_key']))

    def record_file_exists(self, payload: dict[str, Any] | None, local_path: Path) -> bool:
        p = payload or {}
        if (p.get('storage_mode') or 'server') == 'local_path':
            return bool(str(p.get('local_path') or '').strip())
        if local_path.is_file():
            return True
        if p.get('storage_backend') == 'oss' and str(p.get('object_key') or '').strip():
            return True
        return False

    def read_record_bytes(self, payload: dict[str, Any] | None, local_path: Path, *, db=None) -> bytes:
        if local_path.is_file():
            return local_path.read_bytes()
        p = payload or {}
        if p.get('storage_backend') == 'oss' and p.get('object_key'):
            client = self.read_client(db)
            if client is not None:
                return client.get_bytes(str(p['object_key']))
        raise FileNotFoundError(str(local_path))

    @contextmanager
    def materialize_record_path(
        self,
        payload: dict[str, Any] | None,
        local_path: Path,
        *,
        suffix: str = '',
        db=None,
    ) -> Iterator[Path]:
        if local_path.is_file():
            yield local_path
            return
        p = payload or {}
        if p.get('storage_backend') == 'oss' and p.get('object_key'):
            client = self.read_client(db)
            if client is not None:
                tmp_dir = Path(self.app.state.data_dir) / 'tmp-oss'
                tmp_dir.mkdir(parents=True, exist_ok=True)
                ext = suffix or Path(str(p.get('filename') or local_path.name)).suffix
                fd, tmp_name = tempfile.mkstemp(prefix='oss-', suffix=ext, dir=str(tmp_dir))
                os.close(fd)
                tmp_path = Path(tmp_name)
                try:
                    client.download_to_path(str(p['object_key']), tmp_path)
                    yield tmp_path
                    return
                finally:
                    tmp_path.unlink(missing_ok=True)
        raise FileNotFoundError(str(local_path))

    def serve_record_file(
        self,
        payload: dict[str, Any] | None,
        local_path: Path,
        *,
        media_type: str | None = None,
        filename: str | None = None,
        inline: bool = True,
        expires: int = 900,
        cache_control: str = 'private, max-age=60',
        db=None,
        not_found_detail: str = '媒体文件不存在',
    ):
        p = payload or {}
        if p.get('storage_backend') == 'oss' and p.get('object_key'):
            client = self.read_client(db)
            if client is not None:
                url = client.presign_url(
                    'GET',
                    str(p['object_key']),
                    expires=expires,
                    response_content_type=media_type,
                    download_filename=filename,
                    inline=inline,
                    use_public=True,
                )
                return RedirectResponse(
                    url,
                    status_code=302,
                    headers={'Cache-Control': cache_control},
                )
        if local_path.is_file():
            headers = {'Cache-Control': cache_control} if cache_control else None
            if inline or not filename:
                return FileResponse(local_path, media_type=media_type or 'application/octet-stream', headers=headers)
            return FileResponse(local_path, media_type=media_type or 'application/octet-stream', filename=filename, headers=headers)
        raise HTTPException(404, not_found_detail)

    def stream_or_redirect_for_agent(
        self,
        payload: dict[str, Any] | None,
        local_path: Path,
        *,
        filename: str,
        supports_redirect: bool,
        db=None,
    ):
        """Serve ``/internal/agents/assets/{asset_id}`` preserving 100% compatibility with older agents."""
        p = payload or {}
        if p.get('storage_backend') == 'oss' and p.get('object_key'):
            client = self.read_client(db)
            if client is not None:
                key = str(p['object_key'])
                if supports_redirect:
                    url = client.presign_url(
                        'GET',
                        key,
                        expires=1800,
                        download_filename=filename,
                        inline=False,
                        use_public=True,
                    )
                    return RedirectResponse(url, status_code=302, headers={'Cache-Control': 'no-store'})
                if local_path.is_file():
                    return FileResponse(local_path, filename=filename)
                url, headers = client._signed_request_args('GET', key)
                http_client = client._http_client()
                req = http_client.build_request('GET', url, headers=headers)
                resp = http_client.send(req, stream=True)
                if resp.status_code == 404:
                    resp.close()
                    http_client.close()
                    raise HTTPException(404, '资产文件缺失')
                if resp.status_code != 200:
                    body = resp.read().decode('utf-8', errors='replace')
                    resp.close()
                    http_client.close()
                    raise HTTPException(502, str(_friendly_oss_error('GET', resp.status_code, body)))

                def _iter_remote() -> Iterator[bytes]:
                    try:
                        for chunk in resp.iter_bytes(chunk_size=1024 * 1024):
                            if chunk:
                                yield chunk
                    finally:
                        resp.close()
                        http_client.close()

                out_headers: dict[str, str] = {}
                if resp.headers.get('content-length'):
                    out_headers['Content-Length'] = resp.headers['content-length']
                disp = _content_disposition(filename, inline=False)
                if disp:
                    out_headers['Content-Disposition'] = disp
                return StreamingResponse(
                    _iter_remote(),
                    media_type=resp.headers.get('content-type') or 'application/octet-stream',
                    headers=out_headers,
                )

        if not local_path.is_file():
            raise HTTPException(404, '资产文件缺失')
        return FileResponse(local_path, filename=filename)

    def migrate_existing_data(
        self,
        db,
        *,
        apply: bool = False,
        cleanup_local: bool = False,
        limit: int = 0,
    ) -> dict[str, Any]:
        """Scan local ``.data/`` media records and idempotently migrate them to OSS."""
        client = self.read_client(db)
        if apply and client is None:
            raise ObjectStorageError('请先完成 OSS 配置并测试通过后再执行存量迁移')
        cfg = self.resolve_config(db)
        prefix = cfg.normalized_prefix
        data_dir = Path(self.app.state.data_dir)

        def _preview_key(rel: str) -> str:
            return client.build_key(rel) if client is not None else (f'{prefix}/{rel}' if prefix else rel)

        candidates: list[tuple[Record, Path, str, str, str]] = []
        already_oss = 0
        missing_local = 0
        by_category: dict[str, dict[str, int]] = {
            'assets': {'pending': 0, 'pending_bytes': 0, 'already_oss': 0},
            'kb_images': {'pending': 0, 'pending_bytes': 0, 'already_oss': 0},
            'knowledge_files': {'pending': 0, 'pending_bytes': 0, 'already_oss': 0},
            'crm_files': {'pending': 0, 'pending_bytes': 0, 'already_oss': 0},
        }

        # 1. Media assets (`assets`)
        for row in db.scalars(select(Record).where(Record.kind == 'assets').order_by(Record.created_at, Record.id)):
            if not live_record(row, 'assets'):
                continue
            p = row.payload or {}
            if (p.get('storage_mode') or 'server') == 'local_path':
                continue
            if p.get('storage_backend') == 'oss' and p.get('object_key'):
                already_oss += 1
                by_category['assets']['already_oss'] += 1
                continue
            local_p = data_dir / 'assets' / row.id
            if not local_p.is_file():
                missing_local += 1
                continue
            mime = str(p.get('mime') or mimetypes.guess_type(str(p.get('filename') or ''))[0] or 'application/octet-stream')
            candidates.append((row, local_p, f'assets/{row.id}', mime, 'assets'))

        # 2. Knowledge base image gallery (`kb_images`)
        for row in db.scalars(select(Record).where(Record.kind == 'kb_images').order_by(Record.created_at, Record.id)):
            if not live_record(row, 'kb_images'):
                continue
            p = row.payload or {}
            if p.get('storage_backend') == 'oss' and p.get('object_key'):
                already_oss += 1
                by_category['kb_images']['already_oss'] += 1
                continue
            ext = str(p.get('ext') or 'png')
            local_p = data_dir / 'kb-images' / f'{row.id}.{ext}'
            if not local_p.is_file():
                missing_local += 1
                continue
            mime = str(p.get('mime') or 'image/png')
            candidates.append((row, local_p, f'kb-images/{row.id}.{ext}', mime, 'kb_images'))

        # 3. Knowledge raw uploaded files (`knowledge`)
        for row in db.scalars(select(Record).where(Record.kind == 'knowledge').order_by(Record.created_at, Record.id)):
            if not live_record(row, 'knowledge'):
                continue
            p = row.payload or {}
            fid = str(p.get('kb_file_id') or '').strip()
            if not fid or '/' in fid or '\\' in fid or Path(fid).name != fid:
                continue
            if p.get('storage_backend') == 'oss' and p.get('object_key'):
                already_oss += 1
                by_category['knowledge_files']['already_oss'] += 1
                continue
            local_p = data_dir / 'knowledge-files' / fid
            if not local_p.is_file():
                missing_local += 1
                continue
            mime = str(p.get('mime_type') or 'application/octet-stream')
            candidates.append((row, local_p, f'knowledge-files/{fid}', mime, 'knowledge_files'))

        # 4. CRM customer attachments (`crm_file`)
        for row in db.scalars(select(Record).where(Record.kind == 'crm_file').order_by(Record.created_at, Record.id)):
            if not live_record(row, 'crm_file'):
                continue
            p = row.payload or {}
            dname = str(p.get('disk_name') or '').strip()
            if not dname or '/' in dname or '\\' in dname or Path(dname).name != dname:
                continue
            if p.get('storage_backend') == 'oss' and p.get('object_key'):
                already_oss += 1
                by_category['crm_files']['already_oss'] += 1
                continue
            local_p = data_dir / 'crm-files' / dname
            if not local_p.is_file():
                missing_local += 1
                continue
            mime = mimetypes.guess_type(str(p.get('file_name') or dname))[0] or 'application/octet-stream'
            candidates.append((row, local_p, f'crm-files/{dname}', mime, 'crm_files'))

        for _, local_p, _, _, cat in candidates:
            sz = local_p.stat().st_size
            by_category[cat]['pending'] += 1
            by_category[cat]['pending_bytes'] += sz

        selected = candidates[:limit] if limit > 0 else candidates
        total_pending_bytes = sum(lp.stat().st_size for _, lp, _, _, _ in candidates)

        if not apply:
            return {
                'apply': False,
                'oss_configured': cfg.is_configured,
                'oss_enabled': cfg.enabled,
                'pending_count': len(candidates),
                'pending_bytes': total_pending_bytes,
                'already_oss_count': already_oss,
                'missing_local_count': missing_local,
                'categories': by_category,
                'sample_keys': [_preview_key(rel) for _, _, rel, _, _ in selected[:8]],
            }

        assert client is not None
        migrated_count = 0
        migrated_bytes = 0
        cleaned_local = 0
        for row, local_p, rel, mime, _ in selected:
            res = client.put_file(client.build_key(rel), local_p, content_type=mime)
            meta = client.head_object(res['object_key'])
            if not meta.get('exists') or int(meta.get('bytes') or 0) != res['bytes']:
                raise ObjectStorageError(f"迁移校验失败：{res['object_key']} 远端大小不匹配")
            row.payload = {
                **(row.payload or {}),
                'storage_backend': 'oss',
                'object_key': res['object_key'],
            }
            row.updated_at = now()
            migrated_count += 1
            migrated_bytes += res['bytes']
            if cleanup_local:
                try:
                    local_p.unlink(missing_ok=True)
                    cleaned_local += 1
                except OSError:
                    pass
        db.flush()
        return {
            'apply': True,
            'migrated_count': migrated_count,
            'migrated_bytes': migrated_bytes,
            'cleaned_local_count': cleaned_local,
            'remaining_count': max(0, len(candidates) - migrated_count),
            'already_oss_count': already_oss + migrated_count,
            'categories': by_category,
        }

    def backup_database_to_oss(self, db=None) -> dict[str, Any]:
        """Create a consistent online SQLite snapshot archive and upload it to OSS ``backups/``."""
        client = self.read_client(db)
        if client is None:
            raise ObjectStorageError('请先配置 OSS Bucket 与密钥后再执行云端异地备份')

        data_dir = Path(self.app.state.data_dir).resolve()
        stamp = datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%SZ')
        with tempfile.TemporaryDirectory(prefix='acq-oss-backup-') as tmp:
            tmp_dir = Path(tmp)
            snap_dir = tmp_dir / f'db-backup-{stamp}'
            snap_dir.mkdir(parents=True, mode=0o700)

            sys_db = data_dir / 'system.db'
            if not sys_db.is_file():
                raise ObjectStorageError('未找到主数据库 system.db')
            with sqlite3.connect(sys_db) as live, sqlite3.connect(snap_dir / 'system.db') as snap:
                live.backup(snap)

            included = ['system.db']
            credits_db = data_dir / 'credits_meta.db'
            if credits_db.is_file():
                with sqlite3.connect(credits_db) as clive, sqlite3.connect(snap_dir / 'credits_meta.db') as csnap:
                    clive.backup(csnap)
                included.append('credits_meta.db')

            manifest = {
                'created_at': now(),
                'files': included,
                'note': '安全隔离策略：master.key 保留在宿主机本地备份，不包含于云端对象存储归档中。',
            }
            (snap_dir / 'backup-manifest.json').write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2),
                encoding='utf-8',
            )

            archive_path = tmp_dir / f'db-backup-{stamp}.tar.gz'
            with tarfile.open(archive_path, 'w:gz') as tar:
                tar.add(snap_dir, arcname=snap_dir.name)

            object_key = client.build_key(f'backups/db-backup-{stamp}.tar.gz')
            uploaded = client.put_file(object_key, archive_path, content_type='application/gzip')

        return {
            'ok': True,
            'object_key': uploaded['object_key'],
            'bytes': uploaded['bytes'],
            'sha256': uploaded['sha256'],
            'included_files': included,
            'created_at': now(),
        }
