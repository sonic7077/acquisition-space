"""Use the authorized local CLI without reading or copying its credentials."""
import json
import re
import shutil
import subprocess
from pathlib import Path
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


def response_payload(result):
    outputs = (result.stderr, result.stdout) if result.returncode else (result.stdout, result.stderr)
    first_payload = None
    for output in outputs:
        try:
            payload = json.loads(output)
        except (ValueError, TypeError):
            continue
        if isinstance(payload, dict):
            if 'ok' in payload or 'error' in payload or 'code' in payload:
                return payload
            if first_payload is None:
                first_payload = payload
    if first_payload is None:
        raise ValueError('No structured CLI response')
    return first_payload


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
    try:
        result=subprocess.run(args,input=json.dumps(data,ensure_ascii=False) if data is not None else None,
                              text=True,capture_output=True,timeout=45)
        payload = response_payload(result)
        error = payload.get('error')
        data = payload.get('data', {})
        for source in (error, data, payload):
            if isinstance(source, dict) and (failure := api_error(source.get('code'))):
                raise failure
        if result.returncode or payload.get('ok') is not True:
            raise IntegrationError(f'飞书 CLI 请求失败（退出码 {result.returncode}），请核对 CLI 登录状态与远端记录')
        # Raw API CLI wraps the OpenAPI response; shortcut versions return data directly.
        if isinstance(data, dict) and 'code' in data:
            if data['code'] not in (0, '0'):
                raise IntegrationError('飞书返回未知业务错误，请核对远端记录后重试')
            data = data.get('data', {})
        return data
    except IntegrationError:
        raise
    except subprocess.TimeoutExpired:
        raise IntegrationError('飞书 CLI 请求超时，请核对远端记录后重试') from None
    except (OSError, subprocess.SubprocessError, ValueError, TypeError):
        raise IntegrationError('飞书 CLI 连接结果不确定，请核对远端记录后重试；系统将先按获客空间ID查重') from None
