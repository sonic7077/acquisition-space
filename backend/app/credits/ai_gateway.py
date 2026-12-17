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


def post_chat_completions(
    app,
    *,
    base_url: str,
    api_key: str,
    model: str,
    payload: dict[str, Any],
    timeout: float = 90.0,
    client: httpx.Client | None = None,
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
    own_client = client is None
    cli = client or httpx.Client(transport=transport, timeout=timeout, follow_redirects=False, trust_env=False)
    status = 0
    body_json = None
    req_id = ''
    try:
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
