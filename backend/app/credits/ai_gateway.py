"""Unified AI Gateway & external API telemetry wrapper recording sub-calls automatically."""
from __future__ import annotations

import logging
import time
from typing import Any

import httpx

log = logging.getLogger('acquisition.credits.ai_gateway')

_DEFAULT_CREDITS_SERVICE = None


def set_default_credits_service(svc) -> None:
    global _DEFAULT_CREDITS_SERVICE
    _DEFAULT_CREDITS_SERVICE = svc


def _get_recorder(app_or_credits):
    if app_or_credits is not None:
        if hasattr(app_or_credits, 'recorder'):
            return app_or_credits.recorder
        state = getattr(app_or_credits, 'state', None)
        if state is not None and hasattr(state, 'credits') and state.credits is not None:
            return state.credits.recorder
    if _DEFAULT_CREDITS_SERVICE is not None and hasattr(_DEFAULT_CREDITS_SERVICE, 'recorder'):
        return _DEFAULT_CREDITS_SERVICE.recorder
    return None


def _extract_tokens(body: dict[str, Any] | None) -> tuple[int, int, int, int, str]:
    if not isinstance(body, dict):
        return 0, 0, 0, 0, ''
    usage = body.get('usage') if isinstance(body.get('usage'), dict) else {}
    in_tok = int(usage.get('prompt_tokens') or usage.get('input_tokens') or 0)
    out_tok = int(usage.get('completion_tokens') or usage.get('output_tokens') or 0)
    details = usage.get('prompt_tokens_details') if isinstance(usage.get('prompt_tokens_details'), dict) else {}
    cache_read = int(usage.get('cache_read_input_tokens') or details.get('cached_tokens') or 0)
    cache_write = int(usage.get('cache_creation_input_tokens') or 0)
    req_id = str(body.get('id') or '')
    return in_tok, out_tok, cache_read, cache_write, req_id


def record_provider_call(
    app_or_credits,
    *,
    provider: str,
    endpoint: str = '',
    model: str = '',
    credential_scope: str = 'system',
    request_id: str = '',
    input_tokens: int = 0,
    output_tokens: int = 0,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
    units: float = 1.0,
    unit_type: str = 'calls',
    http_status: int = 200,
    duration_ms: int = 0,
    op_id: str | None = None,
    user_id: str = 'system',
    user_role: str = 'member',
    team_id: str | None = None,
    action_key: str = 'non_billable_admin_op',
    action_label: str = '',
    ref_kind: str = '',
    ref_id: str = '',
) -> None:
    recorder = _get_recorder(app_or_credits)
    if recorder is None:
        return
    try:
        recorder.record_sub_call(
            provider=provider,
            endpoint=endpoint,
            model=model,
            credential_scope=credential_scope,
            request_id=request_id,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_read_tokens=cache_read_tokens,
            cache_write_tokens=cache_write_tokens,
            units=units,
            unit_type=unit_type,
            http_status=http_status,
            duration_ms=duration_ms,
            op_id=op_id,
            user_id=user_id,
            user_role=user_role,
            team_id=team_id,
            action_key=action_key,
            action_label=action_label,
            ref_kind=ref_kind,
            ref_id=ref_id,
        )
    except Exception as exc:
        log.warning('record_provider_call failed (fail-open): %s', exc)


def record_chat_response(
    app_or_credits,
    *,
    model: str,
    endpoint: str = '/chat/completions',
    body: dict[str, Any] | None = None,
    http_status: int = 200,
    duration_ms: int = 0,
    request_id: str = '',
    credential_scope: str = 'system',
    op_id: str | None = None,
    user_id: str = 'system',
    user_role: str = 'member',
    action_key: str = 'non_billable_admin_op',
    ref_kind: str = '',
    ref_id: str = '',
) -> None:
    in_tok, out_tok, c_read, c_write, body_req_id = _extract_tokens(body)
    record_provider_call(
        app_or_credits,
        provider='apikey_fan_text',
        endpoint=endpoint,
        model=model,
        credential_scope=credential_scope,
        request_id=request_id or body_req_id,
        input_tokens=in_tok,
        output_tokens=out_tok,
        cache_read_tokens=c_read,
        cache_write_tokens=c_write,
        units=float(in_tok + out_tok) if (in_tok + out_tok) > 0 else 1.0,
        unit_type='tokens' if (in_tok + out_tok) > 0 else 'calls',
        http_status=http_status,
        duration_ms=duration_ms,
        op_id=op_id,
        user_id=user_id,
        user_role=user_role,
        action_key=action_key,
        ref_kind=ref_kind,
        ref_id=ref_id,
    )


def _assemble_sse_response(
    resp: httpx.Response,
    *,
    request: httpx.Request,
) -> httpx.Response:
    """Read an OpenAI-compatible text/event-stream response and reconstruct a standard JSON Response."""
    import json as _json

    content_parts: list[str] = []
    reasoning_parts: list[str] = []
    tool_calls_by_idx: dict[int, dict[str, Any]] = {}
    func_call: dict[str, str] = {}
    finish_reason: str | None = None
    usage: dict[str, Any] | None = None
    sse_error: Any = None
    resp_id = ''
    resp_model = ''
    saw_data = False

    for line in resp.iter_lines():
        if not line:
            continue
        if isinstance(line, bytes):
            line = line.decode('utf-8', errors='replace')
        if not line.startswith('data:'):
            continue
        raw = line[5:].strip()
        if not raw:
            continue
        if raw == '[DONE]':
            break
        try:
            chunk = _json.loads(raw)
        except ValueError:
            continue
        if not isinstance(chunk, dict):
            continue
        saw_data = True
        if chunk.get('error') is not None:
            sse_error = chunk['error']
        if chunk.get('id') and not resp_id:
            resp_id = str(chunk['id'])
        if chunk.get('model') and not resp_model:
            resp_model = str(chunk['model'])
        if isinstance(chunk.get('usage'), dict):
            usage = chunk['usage']
        choices = chunk.get('choices')
        if not isinstance(choices, list) or not choices:
            continue
        c0 = choices[0] if isinstance(choices[0], dict) else {}
        if c0.get('finish_reason'):
            finish_reason = str(c0['finish_reason'])
        delta = c0.get('delta') if isinstance(c0.get('delta'), dict) else {}
        if isinstance(delta.get('content'), str) and delta['content']:
            content_parts.append(delta['content'])
        elif isinstance(delta.get('content'), list):
            content_parts.extend(part['text'] for part in delta['content'] if isinstance(part, dict)
                                 and part.get('type') in ('text', 'output_text') and isinstance(part.get('text'), str))
        if isinstance(delta.get('reasoning_content'), str) and delta['reasoning_content']:
            reasoning_parts.append(delta['reasoning_content'])
        if isinstance(delta.get('tool_calls'), list):
            for tc in delta['tool_calls']:
                if not isinstance(tc, dict):
                    continue
                idx = int(tc.get('index', 0) or 0)
                slot = tool_calls_by_idx.setdefault(
                    idx, {'id': '', 'type': 'function', 'function': {'name': '', 'arguments': ''}},
                )
                if tc.get('id'):
                    slot['id'] = str(tc['id'])
                if tc.get('type'):
                    slot['type'] = str(tc['type'])
                fn = tc.get('function') if isinstance(tc.get('function'), dict) else {}
                if fn.get('name'):
                    slot['function']['name'] += str(fn['name'])
                if fn.get('arguments'):
                    slot['function']['arguments'] += str(fn['arguments'])
        if isinstance(delta.get('function_call'), dict):
            fc = delta['function_call']
            if fc.get('name'):
                func_call['name'] = func_call.get('name', '') + str(fc['name'])
            if fc.get('arguments'):
                func_call['arguments'] = func_call.get('arguments', '') + str(fc['arguments'])

    if not saw_data:
        raise httpx.RemoteProtocolError('Empty SSE stream from model gateway')
    if sse_error is not None and not content_parts and not tool_calls_by_idx and not func_call:
        raise httpx.RemoteProtocolError(f'Upstream SSE error event: {str(sse_error)[:160]}')

    message: dict[str, Any] = {
        'role': 'assistant',
        'content': ''.join(content_parts) if content_parts else None,
    }
    if reasoning_parts:
        message['reasoning_content'] = ''.join(reasoning_parts)
    if tool_calls_by_idx:
        message['tool_calls'] = [tool_calls_by_idx[i] for i in sorted(tool_calls_by_idx)]
    if func_call:
        message['function_call'] = func_call

    assembled: dict[str, Any] = {
        'id': resp_id,
        'object': 'chat.completion',
        'model': resp_model,
        'choices': [{'index': 0, 'message': message, 'finish_reason': finish_reason or 'stop'}],
    }
    if usage is not None:
        assembled['usage'] = usage

    out_headers = {'content-type': 'application/json'}
    for hk in ('x-request-id', 'x-api-request-id'):
        if resp.headers.get(hk):
            out_headers[hk] = resp.headers[hk]
    return httpx.Response(200, json=assembled, headers=out_headers, request=request)


def _post_via_stream(
    cli: httpx.Client,
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
) -> httpx.Response:
    """Execute chat completion over SSE stream to prevent proxy idle-read disconnects on long outputs."""
    stream_payload = {**payload, 'stream': True, 'stream_options': {'include_usage': True}}
    for attempt_payload in (stream_payload, {**payload, 'stream': True}):
        with cli.stream('POST', url, headers=headers, json=attempt_payload) as resp:
            ctype = (resp.headers.get('content-type') or '').lower()
            if resp.status_code == 200 and 'text/event-stream' in ctype:
                return _assemble_sse_response(resp, request=resp.request)
            raw = resp.read()
            # Some OpenAI-compatible gateways reject stream_options with 400/422; retry once without it
            if (
                attempt_payload is stream_payload
                and resp.status_code in (400, 422)
                and b'stream_options' in raw.lower()
            ):
                continue
            out_headers = {k: v for k, v in resp.headers.items() if k.lower() not in ('content-encoding', 'transfer-encoding', 'content-length')}
            return httpx.Response(resp.status_code, content=raw, headers=out_headers, request=resp.request)
    raise httpx.RemoteProtocolError('Streaming request did not produce a response')


def post_chat_completions(
    app,
    *,
    base_url: str,
    api_key: str,
    model: str,
    payload: dict[str, Any],
    timeout: float = 90.0,
    client: httpx.Client | None = None,
    stream: bool = False,
    op_id: str | None = None,
    user_id: str = 'system',
    user_role: str = 'member',
    action_key: str = 'non_billable_admin_op',
    ref_kind: str = '',
    ref_id: str = '',
) -> httpx.Response:
    clean_base = base_url.rstrip('/')
    url = clean_base if clean_base.endswith('/chat/completions') else f'{clean_base}/chat/completions'
    headers = {'Authorization': f'Bearer {api_key}'}
    started = time.monotonic()
    transport = getattr(getattr(app, 'state', None), 'integration_transport', None) if app is not None else None
    from ..net_proxy import system_proxy_url
    proxy = None if (client is not None or transport is not None) else system_proxy_url(url)
    own_client = client is None
    eff_timeout = timeout if isinstance(timeout, httpx.Timeout) else httpx.Timeout(float(timeout), connect=20.0)
    cli = client or httpx.Client(transport=transport, proxy=proxy, http2=False, timeout=eff_timeout, follow_redirects=False, trust_env=False)
    status = 0
    body_json = None
    req_id = ''
    try:
        if stream and callable(getattr(cli, 'stream', None)):
            resp = _post_via_stream(cli, url, headers, payload)
        else:
            resp = cli.post(url, headers=headers, json=payload)
        status = resp.status_code
        req_id = resp.headers.get('x-request-id') or resp.headers.get('x-api-request-id') or ''
        try:
            body_json = resp.json()
        except Exception:
            body_json = None
        return resp
    finally:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        record_chat_response(
            app,
            model=model,
            endpoint='/chat/completions',
            body=body_json if isinstance(body_json, dict) else None,
            http_status=status or 502,
            duration_ms=elapsed_ms,
            request_id=req_id,
            op_id=op_id,
            user_id=user_id,
            user_role=user_role,
            action_key=action_key,
            ref_kind=ref_kind,
            ref_id=ref_id,
        )
        if own_client:
            cli.close()
