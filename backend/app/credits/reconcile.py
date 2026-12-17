"""Read-only external provider balance synchronization and reconciliation snapshots."""
from __future__ import annotations

from datetime import datetime, timezone
import logging
from typing import Any

import httpx
from sqlalchemy import desc, select

from ..db import Record, business_today
from ..integrations.chanjing import BASE_URL as CHANJING_BASE_URL, configured_credentials as chanjing_credentials
from .db import ProviderReconcileSnapshot, new_id, utc_now_iso

log = logging.getLogger('acquisition.credits.reconcile')


def _root_url(url: str) -> str:
    clean = (url or '').strip().rstrip('/')
    if clean.endswith('/v1'):
        clean = clean[:-3].rstrip('/')
    return clean


def _decrypt_field(secrets, raw: str | None) -> str:
    if not raw or not secrets:
        return ''
    try:
        return secrets.decrypt(raw)
    except Exception:
        return ''


def _probe_apikey_fan(client: httpx.Client, base_url: str, api_key: str) -> dict[str, Any]:
    root = _root_url(base_url)
    if not root or not api_key:
        return {'provider': 'apikey_fan', 'status': 'unconfigured', 'balance': None, 'unit': 'USD', 'message': '未配置 AI 中转站'}
    try:
        resp = client.get(f'{root}/v1/usage', headers={'Authorization': f'Bearer {api_key}'})
        if resp.status_code != 200:
            return {
                'provider': 'apikey_fan',
                'status': 'error',
                'balance': None,
                'unit': 'USD',
                'message': f'HTTP {resp.status_code}',
            }
        data = resp.json() if resp.text else {}
        payload = data.get('data') if isinstance(data.get('data'), dict) else data
        bal = None
        for key in ('remaining', 'balance', 'available', 'total_available', 'quota'):
            if isinstance(payload, dict) and payload.get(key) is not None:
                try:
                    bal = float(payload[key])
                    break
                except (TypeError, ValueError):
                    pass
        daily_cost = None
        for key in ('daily_cost', 'used', 'total_used'):
            if isinstance(payload, dict) and payload.get(key) is not None:
                try:
                    daily_cost = float(payload[key])
                    break
                except (TypeError, ValueError):
                    pass
        return {
            'provider': 'apikey_fan',
            'status': 'ok',
            'balance': bal,
            'unit': str(payload.get('unit') or 'USD') if isinstance(payload, dict) else 'USD',
            'daily_cost': daily_cost,
            'raw': payload if isinstance(payload, dict) else {'raw': data},
            'message': '已同步',
        }
    except Exception as exc:
        return {'provider': 'apikey_fan', 'status': 'error', 'balance': None, 'unit': 'USD', 'message': str(exc)[:200]}


def _probe_tikhub(client: httpx.Client, base_url: str, token: str) -> dict[str, Any]:
    clean = (base_url or 'https://api.tikhub.io').strip().rstrip('/')
    if not token:
        return {'provider': 'tikhub', 'status': 'unconfigured', 'balance': None, 'unit': 'USD', 'message': '未配置 TikHub Token'}
    try:
        resp = client.get(f'{clean}/api/v1/tikhub/user/get_user_info', headers={'Authorization': f'Bearer {token}'})
        if resp.status_code != 200:
            return {'provider': 'tikhub', 'status': 'error', 'balance': None, 'unit': 'USD', 'message': f'HTTP {resp.status_code}'}
        data = resp.json() if resp.text else {}
        user_data = data.get('user_data') if isinstance(data.get('user_data'), dict) else (data.get('data') if isinstance(data.get('data'), dict) else data)
        bal = None
        for key in ('balance', 'credit', 'remaining_balance', 'account_balance'):
            if isinstance(user_data, dict) and user_data.get(key) is not None:
                try:
                    bal = float(user_data[key])
                    break
                except (TypeError, ValueError):
                    pass
        return {
            'provider': 'tikhub',
            'status': 'ok',
            'balance': bal,
            'unit': 'USD',
            'daily_cost': None,
            'raw': user_data if isinstance(user_data, dict) else {'raw': data},
            'message': '已同步',
        }
    except Exception as exc:
        return {'provider': 'tikhub', 'status': 'error', 'balance': None, 'unit': 'USD', 'message': str(exc)[:200]}


def _probe_chanjing(client: httpx.Client, chanjing_cfg: dict[str, Any], secrets) -> dict[str, Any]:
    try:
        app_id, secret_key = chanjing_credentials(chanjing_cfg, secrets)
    except Exception as exc:
        return {'provider': 'chanjing', 'status': 'unconfigured', 'balance': None, 'unit': '禅豆', 'message': str(exc)[:120]}
    if not app_id or not secret_key:
        return {'provider': 'chanjing', 'status': 'unconfigured', 'balance': None, 'unit': '禅豆', 'message': '未配置蝉镜凭证'}
    try:
        tok_resp = client.post(f'{CHANJING_BASE_URL}/access_token', json={'app_id': app_id, 'secret_key': secret_key})
        tok_data = tok_resp.json() if tok_resp.text else {}
        inner = tok_data.get('data') if isinstance(tok_data.get('data'), dict) else tok_data
        token = inner.get('access_token') if isinstance(inner, dict) else None
        if not token:
            return {'provider': 'chanjing', 'status': 'error', 'balance': None, 'unit': '禅豆', 'message': '获取蝉镜 token 失败'}
        dur_resp = client.get(f'{CHANJING_BASE_URL}/user_duration', headers={'access_token': token})
        dur_data = dur_resp.json() if dur_resp.text else {}
        d_inner = dur_data.get('data') if isinstance(dur_data.get('data'), dict) else dur_data
        bal = None
        for key in ('duration', 'beans', 'balance', 'remain_duration', 'usable_duration'):
            if isinstance(d_inner, dict) and d_inner.get(key) is not None:
                try:
                    bal = float(d_inner[key])
                    break
                except (TypeError, ValueError):
                    pass
        return {
            'provider': 'chanjing',
            'status': 'ok',
            'balance': bal,
            'unit': '禅豆/秒',
            'daily_cost': None,
            'raw': d_inner if isinstance(d_inner, dict) else {'raw': dur_data},
            'message': '已同步',
        }
    except Exception as exc:
        return {'provider': 'chanjing', 'status': 'error', 'balance': None, 'unit': '禅豆', 'message': str(exc)[:200]}


def sync_provider_balances(app) -> list[dict[str, Any]]:
    """Sync read-only balances from configured external providers and persist daily snapshots."""
    with app.state.Session() as db:
        row = db.get(Record, 'system-settings')
        settings = dict(row.payload or {}) if row else {}

    secrets = getattr(app.state, 'secrets', None)
    model_cfg = dict(settings.get('model') or {})
    coll_cfg = dict(settings.get('collection') or {})
    fv = dict(settings.get('framevideo') or {})
    ca = dict(settings.get('chanjing_agent') or {})
    legacy_cj = dict(settings.get('chanjing') or {})
    chanjing_cfg = fv if (fv.get('app_id') or fv.get('secret_key_encrypted')) else (ca if (ca.get('app_id') or ca.get('secret_key_encrypted')) else legacy_cj)
    minimax_cfg = dict(settings.get('minimax_tts') or {})

    transport = getattr(app.state, 'integration_transport', None)
    with httpx.Client(transport=transport, timeout=httpx.Timeout(8.0, connect=4.0), trust_env=False) as client:
        results = [
            _probe_apikey_fan(client, model_cfg.get('base_url') or '', _decrypt_field(secrets, model_cfg.get('api_key_encrypted'))),
            _probe_tikhub(client, coll_cfg.get('base_url') or 'https://api.tikhub.io', _decrypt_field(secrets, coll_cfg.get('token_encrypted'))),
            _probe_chanjing(client, chanjing_cfg, secrets),
            {
                'provider': 'minimax_tts',
                'status': 'requires_admin_key' if minimax_cfg.get('api_key_encrypted') else 'unconfigured',
                'balance': None,
                'unit': '字符',
                'daily_cost': None,
                'message': 'MiniMax 普通 API Key 仅支持本地按 usage_characters 对账；实时余额需 Admin Key',
                'raw': {},
            },
        ]

    today = business_today()
    now_iso = utc_now_iso()
    credits = getattr(app.state, 'credits', None)
    if credits is not None:
        with credits.CreditsSession() as db:
            for item in results:
                existing = db.scalar(
                    select(ProviderReconcileSnapshot).where(
                        ProviderReconcileSnapshot.date == today,
                        ProviderReconcileSnapshot.provider == item['provider'],
                    )
                )
                if existing:
                    existing.remote_balance = item.get('balance')
                    existing.remote_unit = item.get('unit') or ''
                    existing.remote_daily_cost = item.get('daily_cost')
                    existing.raw_summary_json = {
                        'status': item.get('status'),
                        'message': item.get('message'),
                        'data': item.get('raw') or {},
                    }
                    existing.synced_at = now_iso
                else:
                    db.add(
                        ProviderReconcileSnapshot(
                            id=new_id('snap'),
                            date=today,
                            provider=item['provider'],
                            remote_balance=item.get('balance'),
                            remote_unit=item.get('unit') or '',
                            remote_daily_cost=item.get('daily_cost'),
                            raw_summary_json={
                                'status': item.get('status'),
                                'message': item.get('message'),
                                'data': item.get('raw') or {},
                            },
                            synced_at=now_iso,
                        )
                    )
            db.commit()
    return results


def latest_provider_snapshots(credits_session_factory) -> list[dict[str, Any]]:
    with credits_session_factory() as db:
        rows = list(db.scalars(select(ProviderReconcileSnapshot).order_by(desc(ProviderReconcileSnapshot.synced_at))).all())
    seen: dict[str, dict[str, Any]] = {}
    for row in rows:
        if row.provider in seen:
            continue
        meta = dict(row.raw_summary_json or {})
        seen[row.provider] = {
            'provider': row.provider,
            'date': row.date,
            'balance': row.remote_balance,
            'unit': row.remote_unit,
            'daily_cost': row.remote_daily_cost,
            'status': meta.get('status') or 'ok',
            'message': meta.get('message') or '',
            'synced_at': row.synced_at,
        }
    return list(seen.values())
