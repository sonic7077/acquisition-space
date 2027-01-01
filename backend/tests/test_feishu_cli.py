import json
import subprocess
import pytest
from backend.app.integrations.common import IntegrationError


def test_cli_uses_credential_store_and_stdin(monkeypatch):
    from backend.app.integrations import feishu_cli
    seen=[]
    def run(args, **kwargs):
        seen.append((args,kwargs))
        return subprocess.CompletedProcess(args,0,json.dumps({'ok':True,'data':{'items':[]}}),'')
    monkeypatch.setattr(feishu_cli,'executable',lambda:'/trusted/lark-cli')
    monkeypatch.setattr(subprocess,'run',run)
    assert feishu_cli.request('POST','/bitable/v1/apps/token/tables/tbl/records',{'fields':{'正文':'样例'}})=={'items':[]}
    args,kw=seen[0]
    assert '--data' in args and args[args.index('--data')+1]=='-'
    assert json.loads(kw['input'])['fields']['正文']=='样例'
    assert 'shell' not in kw and '样例' not in str(args)


def test_cli_failure_is_sanitized_and_reports_missing_scope(monkeypatch):
    from backend.app.integrations import feishu_cli
    monkeypatch.setattr(feishu_cli,'executable',lambda:'/trusted/lark-cli')
    monkeypatch.setattr(subprocess,'run',lambda *a,**k:subprocess.CompletedProcess([],3,'',json.dumps({'ok':False,'error':{'code':99991672,'message':'private-token','missing_scopes':['bitable:app']}})))
    with pytest.raises(IntegrationError) as e:
        feishu_cli.request('GET','/bitable/v1/apps/token/tables')
    assert '99991672' in str(e.value) and 'private-token' not in str(e.value)
    with pytest.raises(IntegrationError):
        feishu_cli.request('GET','https://evil.test')


def test_template_edit_permission_error_is_distinct_from_api_scope(monkeypatch):
    from backend.app.integrations import feishu_cli
    monkeypatch.setattr(feishu_cli,'executable',lambda:'/trusted/lark-cli')
    monkeypatch.setattr(subprocess,'run',lambda *a,**k:subprocess.CompletedProcess([],1,'',json.dumps({'ok':False,'error':{'code':91403,'message':'Forbidden private-token'}})))
    with pytest.raises(IntegrationError) as e:
        feishu_cli.request('POST','/bitable/v1/apps/token/tables/tbl/fields',{'field_name':'获客空间ID','type':1})
    assert '91403' in str(e.value) and '可编辑' in str(e.value) and 'private-token' not in str(e.value)


@pytest.mark.parametrize('payload', [
    {'ok': False, 'error': {'code': '1254060', 'message': 'private-field-value'}},
    {'ok': True, 'data': {'code': 1254060, 'msg': 'private-field-value'}},
])
def test_cli_retains_business_code_without_upstream_text(monkeypatch, payload):
    from backend.app.integrations import feishu_cli

    monkeypatch.setattr(feishu_cli, 'executable', lambda: '/trusted/lark-cli')
    monkeypatch.setattr(subprocess, 'run', lambda *a, **k: subprocess.CompletedProcess(
        [], 0 if payload['ok'] else 1, json.dumps(payload), ''
    ))
    with pytest.raises(IntegrationError, match='1254060') as failure:
        feishu_cli.request('PUT', '/bitable/v1/apps/token/tables/tbl/records/rec', {'fields': {}})
    assert 'private-field-value' not in str(failure.value)


def test_cli_docx_raw_content_only_allows_exact_read_request(monkeypatch):
    from backend.app.integrations import feishu_cli

    calls = []

    def run(args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, json.dumps({'ok': True, 'data': {'content': '参考文本'}}), '')

    monkeypatch.setattr(feishu_cli, 'executable', lambda: '/trusted/lark-cli')
    monkeypatch.setattr(subprocess, 'run', run)
    path = '/docx/v1/documents/StyleSample123/raw_content'
    assert feishu_cli.request('GET', path) == {'content': '参考文本'}
    assert calls == [['/trusted/lark-cli', 'api', 'GET', '/open-apis' + path]]
    for invalid_method, invalid_path in [('POST', path), ('PUT', path), ('GET', path + '/extra'),
                                         ('GET', path.replace('StyleSample123', '..'))]:
        with pytest.raises(IntegrationError):
            feishu_cli.request(invalid_method, invalid_path)
    assert len(calls) == 1


def test_cli_parses_warn_preamble_and_retries_tls_handshake_timeout(monkeypatch):
    from backend.app.integrations import feishu_cli

    attempts = []

    def flaky_run(args, **kwargs):
        attempts.append((args, kwargs.get('env')))
        if len(attempts) == 1:
            warn_json = (
                '[lark-cli] [WARN] TAT clock synchronization failed\n'
                + json.dumps({
                    'ok': False,
                    'error': {
                        'type': 'network',
                        'subtype': 'timeout',
                        'message': 'API call failed: Post "https://open.feishu.cn/...": net/http: TLS handshake timeout',
                    },
                })
            )
            return subprocess.CompletedProcess(args, 4, '', warn_json)
        return subprocess.CompletedProcess(args, 0, json.dumps({'ok': True, 'data': {'record': {'record_id': 'rec1'}}}), '')

    monkeypatch.setattr(feishu_cli, 'executable', lambda: '/trusted/lark-cli')
    monkeypatch.setattr(feishu_cli, 'system_proxy_url', lambda: 'http://127.0.0.1:1082')
    monkeypatch.setattr(subprocess, 'run', flaky_run)

    # Even on POST, pre-transmission TLS handshake timeout retries safely and switches to loopback proxy on attempt 2
    res = feishu_cli.request('POST', '/bitable/v1/apps/token/tables/tbl/records', {'fields': {'标题': '测试'}})
    assert res == {'record': {'record_id': 'rec1'}}
    assert len(attempts) == 2
    assert attempts[0][1] is None
    assert attempts[1][1]['HTTPS_PROXY'] == 'http://127.0.0.1:1082'

    # Post-send ambiguous write timeout (no TLS/dial marker) must NOT retry POST writes
    post_calls = []

    def ambiguous_write(args, **kwargs):
        post_calls.append(args)
        return subprocess.CompletedProcess(args, 4, '', json.dumps({
            'ok': False,
            'error': {'type': 'network', 'subtype': 'timeout', 'message': 'context deadline exceeded (Client.Timeout)'},
        }))

    monkeypatch.setattr(subprocess, 'run', ambiguous_write)
    with pytest.raises(IntegrationError, match='网络连接或 TLS 握手超时'):
        feishu_cli.request('POST', '/bitable/v1/apps/token/tables/tbl/records', {'fields': {'标题': '测试'}})
    assert len(post_calls) == 1
