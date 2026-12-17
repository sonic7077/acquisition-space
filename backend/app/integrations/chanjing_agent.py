"""Restrict the official Chanjing MCP connection to the draft-to-video workflow."""
import json

import httpx

from .chanjing import ChanjingClient, ChanjingError, PollDeadline

AGENT_URL = 'https://mcp-service.chanjing.cc/mcp'
TOOLS = {
    '/list_common_audio': 'list_common_audio',
    '/create_audio_task': 'create_audio_task',
    '/audio_task_state': 'get_audio_task_state',
    '/list_common_dp': 'list_common_dp',
    '/create_video': 'create_video',
    '/video': 'video',
}
MCP_VERSIONS = {'2025-03-26', '2025-06-18', '2025-11-25'}


class ChanjingAgentClient(ChanjingClient):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._session = None
        self._protocol = None
        self._request_id = 0

    def _headers(self):
        headers = {'X-Chanjing-App-Id': self._app_id, 'X-Chanjing-App-Secret': self._secret,
                   'Accept': 'application/json, text/event-stream'}
        if self._session:
            headers['Mcp-Session-Id'] = self._session
        if self._protocol:
            headers['MCP-Protocol-Version'] = self._protocol
        return headers

    def __exit__(self, *_):
        try:
            if self._session:
                self._http.delete(AGENT_URL, headers=self._headers(), timeout=5)
        except httpx.HTTPError:
            pass
        finally:
            super().__exit__()

    def _rpc(self, method, params, *, deadline, notify=False, before_request=None):
        request = {'jsonrpc': '2.0', 'method': method, 'params': params}
        if not notify:
            self._request_id += 1
            request['id'] = self._request_id
        timeout = 30 if deadline is None else min(30, deadline - self._clock())
        if timeout <= 0:
            raise PollDeadline
        import time as _time
        from ..credits import record_provider_call
        started = _time.monotonic()
        if before_request:
            before_request()
        try:
            with self._http.stream('POST', AGENT_URL, headers=self._headers(), json=request, timeout=timeout) as response:
                status = response.status_code
                record_provider_call(
                    None,
                    provider='chanjing',
                    endpoint=f'mcp:{method}',
                    credential_scope=getattr(self, 'credential_scope', 'system'),
                    units=1.0,
                    unit_type='calls',
                    http_status=status,
                    duration_ms=int((_time.monotonic() - started) * 1000),
                    action_key='biz_digital_human_video',
                )
                if not response.is_success:
                    raise ChanjingError('数字人 Agent HTTP 请求失败', path='/mcp', http_status=status)
                if method == 'initialize':
                    self._session = response.headers.get('Mcp-Session-Id')
                    self._token = self._session or ''
                if notify:
                    if status == 202:
                        return None
                    raise ChanjingError('数字人 Agent 未接受会话初始化', path='/mcp', http_status=status)
                for message in self._messages(response, self._clock() + timeout):
                    if isinstance(message, dict) and message.get('id') == request['id']:
                        if isinstance(message.get('result'), dict):
                            return message['result']
                        error = message.get('error')
                        raise ChanjingError('数字人 Agent 调用失败', path='/mcp',
                                            code=self._safe(error.get('code')) if isinstance(error, dict) else None)
        except (httpx.HTTPError, ValueError) as exc:
            raise ChanjingError('数字人 Agent HTTPS 响应不可用', path='/mcp', reason=type(exc).__name__) from None
        raise ChanjingError('数字人 Agent 未返回对应的 MCP 响应', path='/mcp')

    def _messages(self, response, expires):
        if not response.headers.get('Content-Type', '').startswith('text/event-stream'):
            yield json.loads(response.read())
            return
        event = []
        for line in response.iter_lines():
            if self._clock() >= expires:
                raise ChanjingError('等待数字人 Agent 响应超时', path='/mcp')
            if line.startswith('data:'):
                event.append(line.removeprefix('data:').lstrip(' '))
            elif not line and event:
                yield json.loads('\n'.join(event))
                event.clear()

    def _initialize(self, deadline):
        if self._protocol:
            return
        hello = self._rpc('initialize', {'protocolVersion': '2025-03-26', 'capabilities': {},
                                          'clientInfo': {'name': 'acquisition-space', 'version': '1.0'}},
                          deadline=deadline)
        version = hello.get('protocolVersion')
        if version not in MCP_VERSIONS:
            raise ChanjingError('数字人 Agent 返回了不支持的 MCP 协议版本', path='/mcp')
        self._protocol = version
        self._rpc('notifications/initialized', {}, deadline=deadline, notify=True)

    def check_connection(self):
        deadline = self._clock() + 60
        self._initialize(deadline)
        tools, cursors, params = set(), set(), {}
        for _ in range(10):
            result = self._rpc('tools/list', params, deadline=deadline)
            tools.update(item.get('name') for item in result.get('tools', []) if isinstance(item, dict))
            if set(TOOLS.values()) <= tools:
                break
            cursor = result.get('nextCursor')
            if not isinstance(cursor, str) or not cursor or cursor in cursors:
                break
            cursors.add(cursor)
            params = {'cursor': cursor}
        if set(TOOLS.values()) - tools:
            raise ChanjingError('当前数字人 Agent 缺少口播流程所需工具', path='/mcp')
        super().check_connection()

    @staticmethod
    def _envelope(result):
        structured = result.get('structuredContent')
        if isinstance(structured, dict) and 'code' in structured:
            return structured
        for block in result.get('content') or []:
            if isinstance(block, dict) and block.get('type') == 'text' and isinstance(block.get('text'), str):
                try:
                    value = json.loads(block['text'])
                except ValueError:
                    continue
                if isinstance(value, dict) and 'code' in value:
                    return value
        raise ChanjingError('数字人 Agent 未返回可校验的业务响应', path='/mcp')

    def _call(self, method, path, *, deadline=None, **options):
        tool = TOOLS.get(path)
        if not tool:
            raise ChanjingError('当前流程不支持此数字人 Agent 工具', path='/mcp')
        start = self._clock()
        try:
            self._initialize(deadline)
            submitting = self._before_submit and path in ('/create_audio_task', '/create_video')
            result = self._rpc('tools/call', {'name': tool, 'arguments': options.get('json') or options.get('params') or {}},
                               deadline=deadline, before_request=(lambda: self._before_submit(path)) if submitting else None)
            envelope = self._envelope(result)
        except ChanjingError as exc:
            exc.details['tool'] = tool
            raise
        code = envelope['code']
        meta = {'method': method, 'path': path, 'tool': tool, 'code': code if type(code) is int else None,
                'trace_id': self._safe(envelope.get('trace_id')), 'msg': self._safe(envelope.get('msg')),
                'elapsed_seconds': round(self._clock() - start, 3)}
        data = envelope.get('data')
        valid = type(code) is int and code == 0 and result.get('isError') is not True
        self._emit({**meta, **(self._task_details(path, data) if valid else {})})
        if not valid:
            raise ChanjingError('数字人 Agent 工具返回失败', **meta)
        return data, meta
