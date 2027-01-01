"""Use the authorized local CLI without reading or copying its credentials."""
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from ..net_proxy import system_proxy_url
from .common import IntegrationError


def executable():
    candidate = shutil.which('lark-cli')
    bundled = Path.home()/'.workbuddy/binaries/node/cli-connector-packages/bin/lark-cli'
    if candidate:
        return candidate
    if bundled.is_file():
        return str(bundled)
    raise IntegrationError('本机未找到已授权的飞书 CLI，请安装并登录后重试')


def api_error(value):
    code = str(value)
    if not re.fullmatch(r'[1-9][0-9]{0,8}', code):
        return None
    if code == '91403':
        return IntegrationError('飞书模板不可编辑（91403）：请在模板中添加当前 CLI 应用为文档应用，并授予可编辑权限')
    if code == '99991672':
        return IntegrationError('飞书 CLI 权限不足（99991672）：请为应用开通多维表格读写权限 bitable:app 并发布生效，同时授权访问模板')
    return IntegrationError(f'飞书 API 请求失败（错误码 {code}），请按错误码核对远端记录后重试')


def _extract_json_dicts(output):
    if not isinstance(output, str) or not output.strip():
        return []
    try:
        parsed = json.loads(output)
        if isinstance(parsed, dict):
            return [parsed]
    except (ValueError, TypeError):
        pass
    decoder = json.JSONDecoder()
    found = []
    pos = 0
    while True:
        idx = output.find('{', pos)
        if idx < 0:
            break
        try:
            obj, end = decoder.raw_decode(output, idx)
        except (ValueError, TypeError):
            pos = idx + 1
            continue
        if isinstance(obj, dict):
            found.append(obj)
        pos = max(idx + 1, end)
    return found


def response_payload(result):
    outputs = (result.stderr, result.stdout) if result.returncode else (result.stdout, result.stderr)
    first_payload = None
    for output in outputs:
        for payload in _extract_json_dicts(output):
            if 'ok' in payload or 'error' in payload or 'code' in payload:
                return payload
            if first_payload is None:
                first_payload = payload
    if first_payload is None:
        raise ValueError('No structured CLI response')
    return first_payload


def _is_network_error(payload) -> bool:
    err = payload.get('error') if isinstance(payload, dict) else None
    if not isinstance(err, dict):
        return False
    return str(err.get('type') or '').strip().lower() == 'network'


def _is_safe_to_retry(method: str, path: str, payload) -> bool:
    if not _is_network_error(payload):
        return False
    # Read-only GET and Bitable search endpoints are always idempotent and safe to retry on any network hiccup.
    if method == 'GET' or path.endswith('/records/search'):
        return True
    # For writes (POST/PUT), only retry failures that happen strictly BEFORE HTTP request bytes reach Feishu
    # (TLS handshake timeout, TCP dial failure, or OAuth token endpoint failure).
    err = payload.get('error') if isinstance(payload, dict) else {}
    msg = str((err or {}).get('message') or '').lower()
    return any(marker in msg for marker in (
        'tls handshake timeout',
        'dial tcp',
        'connection refused',
        'no such host',
        'accounts.feishu.cn',
    ))


def _proxy_env(proxy_url: str | None) -> dict[str, str]:
    env = dict(os.environ)
    if proxy_url:
        env['HTTPS_PROXY'] = proxy_url
        env['HTTP_PROXY'] = proxy_url
        env['https_proxy'] = proxy_url
        env['http_proxy'] = proxy_url
    else:
        for key in ('HTTPS_PROXY', 'HTTP_PROXY', 'https_proxy', 'http_proxy'):
            env.pop(key, None)
    return env


def request(method, path, data=None, params=None):
    document_read = method == 'GET' and data is None and not params and re.fullmatch(
        r'/docx/v1/documents/[A-Za-z0-9]{1,128}/raw_content', path)
    existing_api = method in ('GET', 'POST', 'PUT') and re.fullmatch(
        r'/(?:bitable/v1/apps/[A-Za-z0-9/]+|wiki/v2/spaces/get_node)', path)
    if not (document_read or existing_api):
        raise IntegrationError('不支持的飞书 CLI 请求路径')
    args=[executable(),'api',method,'/open-apis'+path]
    if params:
        args+=['--params',json.dumps(params)]
    if data is not None:
        args+=['--data','-']
    stdin_payload = json.dumps(data, ensure_ascii=False) if data is not None else None
    loopback_proxy = system_proxy_url()
    # Try direct/default first; on transient TLS/network timeout, retry up to 3 attempts total,
    # alternating with local macOS loopback proxy when present (bypasses Fake-IP TUN TLS stalls).
    max_attempts = 3
    try:
        for attempt in range(max_attempts):
            run_kwargs = {'input': stdin_payload, 'text': True, 'capture_output': True, 'timeout': 45}
            if attempt > 0 and loopback_proxy:
                run_kwargs['env'] = _proxy_env(loopback_proxy if attempt % 2 == 1 else None)
            result = subprocess.run(args, **run_kwargs)
            payload = response_payload(result)
            error = payload.get('error')
            resp_data = payload.get('data', {})
            for source in (error, resp_data, payload):
                if isinstance(source, dict) and (failure := api_error(source.get('code'))):
                    raise failure
            if result.returncode or payload.get('ok') is not True:
                if attempt + 1 < max_attempts and _is_safe_to_retry(method, path, payload):
                    if not os.environ.get('PYTEST_CURRENT_TEST'):
                        time.sleep(0.4 * (attempt + 1))
                    continue
                if _is_network_error(payload):
                    raise IntegrationError('飞书 CLI 网络连接或 TLS 握手超时（已自动重试），请检查本机网络或代理节点后重试同步')
                raise IntegrationError(f'飞书 CLI 请求失败（退出码 {result.returncode}），请核对 CLI 登录状态与远端记录')
            # Raw API CLI wraps the OpenAPI response; shortcut versions return data directly.
            if isinstance(resp_data, dict) and 'code' in resp_data:
                if resp_data['code'] not in (0, '0'):
                    raise IntegrationError('飞书返回未知业务错误，请核对远端记录后重试')
                resp_data = resp_data.get('data', {})
            return resp_data
    except IntegrationError:
        raise
    except subprocess.TimeoutExpired:
        raise IntegrationError('飞书 CLI 请求超时，请核对远端记录后重试') from None
    except (OSError, subprocess.SubprocessError, ValueError, TypeError):
        raise IntegrationError('飞书 CLI 连接结果不确定，请核对远端记录后重试；系统将先按获客空间ID查重') from None
