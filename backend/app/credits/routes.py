"""FastAPI routes for personal credits view and admin credits management workbench."""
from __future__ import annotations

import csv
from datetime import datetime, timezone
import io
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import desc, func, or_, select

from ..db import Record, User
from ..security import admin_only
from .db import (
    ACTION_CATALOG,
    ACTION_CATALOG_BY_KEY,
    NON_BILLABLE_LABELS,
    CreditRuleConfig,
    CreditsCompensation,
    CreditTxMirror,
    ExternalOpRecord,
    ExternalSubCall,
    ProviderFundingBatch,
    UserBlnkAccount,
    from_precise,
    new_id,
    utc_now_iso,
)
from .gate import CreditsService
from .reconcile import latest_provider_snapshots, sync_provider_balances


class AdminResetInput(BaseModel):
    target_credits: float = Field(ge=0, le=10000000)
    remark: str = ''


class AdminAdjustInput(BaseModel):
    amount: float = Field(gt=0, le=10000000)
    mode: Literal['recharge', 'grant', 'deduct'] = 'recharge'
    remark: str = ''


class RuleUpdateInput(BaseModel):
    enabled: bool | None = None
    fail_open: bool | None = None
    new_user_default_credits: float | None = Field(default=None, ge=0, le=1000000)
    non_official_ratio: float | None = Field(default=None, ge=0, le=10)
    rounding_mode: Literal['round_2', 'ceil', 'round'] | None = None
    action_configs: dict[str, dict[str, Any]] | None = None


class FundingBatchCreateInput(BaseModel):
    provider: str = Field(min_length=1, max_length=60)
    purchase_date: str = Field(min_length=4, max_length=32)
    billing_mode: Literal['prepaid_quota', 'subscription'] = 'prepaid_quota'
    paid_cny: float = Field(ge=0, le=10000000)
    granted_units: float = Field(gt=0, le=1000000000)
    unit_name: str = Field(default='USD', min_length=1, max_length=32)
    valid_from: str | None = None
    valid_until: str | None = None
    effective_cny_per_unit: float | None = Field(default=None, ge=0)
    remark: str = ''


def _csv_cell(val: Any) -> str:
    s = '' if val is None else str(val)
    if s and s[0] in ('=', '+', '-', '@', '\t', '\r'):
        if not (s[0] == '-' and s[1:].replace('.', '', 1).isdigit()):
            return "'" + s
    return s


def _date_bounds(start_date: str | None, end_date: str | None) -> tuple[str | None, str | None]:
    s = f'{start_date.strip()}T00:00:00' if start_date and len(start_date.strip()) == 10 else (start_date.strip() if start_date else None)
    e = f'{end_date.strip()}T23:59:59.999999+99:99' if end_date and len(end_date.strip()) == 10 else (end_date.strip() if end_date else None)
    return s, e


def _serialize_tx(tx: CreditTxMirror, user_map: dict[str, dict] | None = None) -> dict[str, Any]:
    u = (user_map or {}).get(tx.user_id, {})
    return {
        'id': tx.id,
        'blnk_tx_id': tx.blnk_tx_id,
        'user_id': tx.user_id,
        'user_name': u.get('name') or tx.user_id,
        'username': u.get('username') or '',
        'user_role': tx.user_role,
        'team_id': tx.team_id,
        'entry_type': tx.entry_type,
        'status': tx.status,
        'action_key': tx.action_key,
        'action_label': tx.action_label,
        'channel_mode': tx.channel_mode,
        'op_id': tx.op_id,
        'amount': from_precise(tx.amount_precise),
        'signed_delta': round(tx.signed_delta_precise / 100.0, 2),
        'balance_after': from_precise(tx.balance_after_precise),
        'lost_credits': from_precise(tx.lost_credits_precise),
        'operator_id': tx.operator_id,
        'operator_name': (user_map or {}).get(tx.operator_id or '', {}).get('name') if tx.operator_id else None,
        'remark': tx.remark,
        'created_at': tx.created_at,
        'settled_at': tx.settled_at,
    }


def _serialize_op(op: ExternalOpRecord, user_map: dict[str, dict] | None = None, team_map: dict[str, str] | None = None) -> dict[str, Any]:
    u = (user_map or {}).get(op.user_id, {})
    return {
        'id': op.id,
        'user_id': op.user_id,
        'user_name': u.get('name') or ('系统' if op.user_id == 'system' else op.user_id),
        'username': u.get('username') or '',
        'user_role': op.user_role,
        'team_id': op.team_id,
        'team_name': (team_map or {}).get(op.team_id or '', ''),
        'action_key': op.action_key,
        'action_label': op.action_label,
        'ref_kind': op.ref_kind,
        'ref_id': op.ref_id,
        'has_external_usage': bool(op.has_external_usage),
        'billing_status': op.billing_status,
        'op_status': op.op_status,
        'channel_mode': op.channel_mode,
        'billed_credits': from_precise(op.billed_precise),
        'lost_credits': from_precise(op.lost_precise),
        'blnk_tx_id': op.blnk_tx_id,
        'sub_call_count': int(op.sub_call_count or 0),
        'providers': list(op.providers_json or []),
        'usage_summary': dict(op.usage_summary_json or {}),
        'ai_cost_cny': op.ai_cost_cny,
        'external_cost_cny': op.external_cost_cny,
        'total_cost_cny': op.total_cost_cny,
        'error_message': op.error_message,
        'started_at': op.started_at,
        'finished_at': op.finished_at,
    }


def _serialize_sub_call(sc: ExternalSubCall) -> dict[str, Any]:
    return {
        'id': sc.id,
        'op_id': sc.op_id,
        'provider': sc.provider,
        'endpoint': sc.endpoint,
        'model': sc.model,
        'credential_scope': sc.credential_scope,
        'request_id': sc.request_id,
        'input_tokens': sc.input_tokens,
        'output_tokens': sc.output_tokens,
        'cache_read_tokens': sc.cache_read_tokens,
        'cache_write_tokens': sc.cache_write_tokens,
        'units': sc.units,
        'unit_type': sc.unit_type,
        'http_status': sc.http_status,
        'duration_ms': sc.duration_ms,
        'driver_cost_raw': sc.driver_cost_raw,
        'created_at': sc.created_at,
    }


def register_credit_routes(app: FastAPI, *, current, get_db, audit) -> None:
    def _credits() -> CreditsService:
        svc = getattr(app.state, 'credits', None)
        if svc is None:
            raise HTTPException(503, '积分服务未初始化')
        return svc

    def _load_users_and_teams(db) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
        umap = {}
        for u in db.scalars(select(User)):
            umap[u.id] = {
                'id': u.id,
                'name': u.name,
                'username': u.username,
                'role': u.role,
                'team_id': u.team_id,
                'active': bool(u.active),
            }
        tmap = {}
        for t in db.scalars(select(Record).where(Record.kind == 'teams')):
            tmap[t.id] = str((t.payload or {}).get('name') or t.id)
        return umap, tmap

    # ── Client Endpoints ──────────────────────────────────────────────────────────

    @app.get('/api/credits/my/balance')
    def my_balance(user=Depends(current)):
        svc = _credits()
        summary = svc.get_user_balance_summary(user.id, user.role, user.team_id)
        rule = svc.get_rule_config()
        summary['credits_enabled'] = bool(rule.enabled)
        summary['fail_open'] = bool(rule.fail_open)
        summary['actions'] = {
            k: {
                'label': ACTION_CATALOG_BY_KEY[k]['label'],
                'credits': v.get('credits', 0),
                'billing_unit': v.get('billing_unit', 'per_call'),
                'enabled': v.get('enabled', True),
            }
            for k, v in (rule.action_configs_json or {}).items()
            if k in ACTION_CATALOG_BY_KEY
        }
        return summary

    @app.get('/api/credits/my/ledger')
    def my_ledger(
        category: str = Query('all'),
        start_date: str | None = Query(None),
        end_date: str | None = Query(None),
        page: int = Query(1, ge=1),
        page_size: int = Query(20, ge=1, le=100),
        user=Depends(current),
    ):
        svc = _credits()
        s_bound, e_bound = _date_bounds(start_date, end_date)
        with svc.CreditsSession() as cdb:
            stmt = select(CreditTxMirror).where(CreditTxMirror.user_id == user.id)
            if category == 'consume':
                stmt = stmt.where(CreditTxMirror.entry_type.in_(['CONSUME_COMMIT', 'ADMIN_ADJUST']))
            elif category == 'hold':
                stmt = stmt.where(CreditTxMirror.entry_type == 'CONSUME_HOLD')
            elif category == 'refund':
                stmt = stmt.where(CreditTxMirror.entry_type == 'HOLD_VOID_REFUND')
            elif category == 'recharge':
                stmt = stmt.where(CreditTxMirror.entry_type.in_(['ADMIN_RECHARGE', 'ADMIN_GRANT', 'ADMIN_RESET', 'INIT_GRANT']))
            if s_bound:
                stmt = stmt.where(CreditTxMirror.created_at >= s_bound)
            if e_bound:
                stmt = stmt.where(CreditTxMirror.created_at <= e_bound)
            total = cdb.scalar(select(func.count()).select_from(stmt.subquery())) or 0
            rows = list(
                cdb.scalars(
                    stmt.order_by(desc(CreditTxMirror.created_at)).offset((page - 1) * page_size).limit(page_size)
                ).all()
            )
        return {
            'total': int(total),
            'page': page,
            'page_size': page_size,
            'items': [_serialize_tx(r) for r in rows],
        }

    @app.get('/api/credits/my/operations')
    def my_operations(
        billing_status: str = Query('all'),
        action_key: str = Query(''),
        start_date: str | None = Query(None),
        end_date: str | None = Query(None),
        page: int = Query(1, ge=1),
        page_size: int = Query(20, ge=1, le=100),
        user=Depends(current),
    ):
        svc = _credits()
        s_bound, e_bound = _date_bounds(start_date, end_date)
        with svc.CreditsSession() as cdb:
            stmt = select(ExternalOpRecord).where(ExternalOpRecord.user_id == user.id)
            if billing_status and billing_status != 'all':
                stmt = stmt.where(ExternalOpRecord.billing_status == billing_status)
            if action_key:
                stmt = stmt.where(ExternalOpRecord.action_key == action_key)
            if s_bound:
                stmt = stmt.where(ExternalOpRecord.started_at >= s_bound)
            if e_bound:
                stmt = stmt.where(ExternalOpRecord.started_at <= e_bound)
            total = cdb.scalar(select(func.count()).select_from(stmt.subquery())) or 0
            rows = list(
                cdb.scalars(
                    stmt.order_by(desc(ExternalOpRecord.started_at)).offset((page - 1) * page_size).limit(page_size)
                ).all()
            )
        return {
            'total': int(total),
            'page': page,
            'page_size': page_size,
            'items': [_serialize_op(r) for r in rows],
        }

    @app.get('/api/credits/my/operations/{op_id}')
    def my_operation_detail(op_id: str, user=Depends(current)):
        svc = _credits()
        with svc.CreditsSession() as cdb:
            op = cdb.get(ExternalOpRecord, op_id)
            if not op:
                raise HTTPException(404, '操作明细不存在')
            if op.user_id != user.id and user.role != 'admin':
                raise HTTPException(403, '无权查看他人操作明细')
            sub_calls = list(
                cdb.scalars(select(ExternalSubCall).where(ExternalSubCall.op_id == op_id).order_by(ExternalSubCall.created_at)).all()
            )
            tx = cdb.scalar(select(CreditTxMirror).where(CreditTxMirror.op_id == op_id))
        return {
            'operation': _serialize_op(op),
            'sub_calls': [_serialize_sub_call(sc) for sc in sub_calls],
            'ledger_tx': _serialize_tx(tx) if tx else None,
        }

    # ── Admin Endpoints ───────────────────────────────────────────────────────────

    @app.get('/api/credits/admin/overview')
    def admin_overview(
        start_date: str | None = Query(None),
        end_date: str | None = Query(None),
        user=Depends(current),
        db=Depends(get_db),
    ):
        admin_only(user)
        svc = _credits()
        umap, tmap = _load_users_and_teams(db)
        s_bound, e_bound = _date_bounds(start_date, end_date)
        rule = svc.get_rule_config()

        blnk_ok = True
        try:
            svc.blnk.health()
        except Exception:
            blnk_ok = False

        with svc.CreditsSession() as cdb:
            stmt = select(ExternalOpRecord)
            if s_bound:
                stmt = stmt.where(ExternalOpRecord.started_at >= s_bound)
            if e_bound:
                stmt = stmt.where(ExternalOpRecord.started_at <= e_bound)
            ops = list(cdb.scalars(stmt).all())
            pending_comp = cdb.scalar(select(func.count()).select_from(CreditsCompensation).where(CreditsCompensation.status == 'pending')) or 0

        billed_p = 0
        lost_p = 0
        billed_count = 0
        non_billable_count = 0
        failed_waived_count = 0
        by_action: dict[str, dict[str, Any]] = {}
        by_user: dict[str, dict[str, Any]] = {}

        for op in ops:
            billed_p += int(op.billed_precise or 0)
            lost_p += int(op.lost_precise or 0)
            if op.billing_status == 'BILLED':
                billed_count += 1
            elif op.billing_status == 'FAILED_WAIVED':
                failed_waived_count += 1
            else:
                non_billable_count += 1

            act_slot = by_action.setdefault(
                op.action_key,
                {'action_key': op.action_key, 'action_label': op.action_label, 'count': 0, 'billed': 0, 'lost': 0, 'failed_waived': 0},
            )
            act_slot['count'] += 1
            act_slot['billed'] += int(op.billed_precise or 0)
            act_slot['lost'] += int(op.lost_precise or 0)
            if op.billing_status == 'FAILED_WAIVED':
                act_slot['failed_waived'] += 1

            u_info = umap.get(op.user_id, {})
            u_slot = by_user.setdefault(
                op.user_id,
                {
                    'user_id': op.user_id,
                    'user_name': u_info.get('name') or ('系统' if op.user_id == 'system' else op.user_id),
                    'user_role': u_info.get('role') or op.user_role,
                    'team_name': tmap.get(u_info.get('team_id') or op.team_id or '', ''),
                    'count': 0,
                    'billed': 0,
                    'lost': 0,
                },
            )
            u_slot['count'] += 1
            u_slot['billed'] += int(op.billed_precise or 0)
            u_slot['lost'] += int(op.lost_precise or 0)

        top_actions = sorted(
            [
                {**v, 'billed': from_precise(v['billed']), 'lost': from_precise(v['lost'])}
                for v in by_action.values()
            ],
            key=lambda x: (x['billed'], x['count']),
            reverse=True,
        )[:10]
        top_users = sorted(
            [
                {**v, 'billed': from_precise(v['billed']), 'lost': from_precise(v['lost'])}
                for v in by_user.values()
            ],
            key=lambda x: (x['billed'], x['count']),
            reverse=True,
        )[:10]

        return {
            'blnk_healthy': blnk_ok,
            'credits_enabled': bool(rule.enabled),
            'fail_open': bool(rule.fail_open),
            'pending_compensations': int(pending_comp),
            'cost_driver_enabled': False,
            'kpis': {
                'total_ops': len(ops),
                'billed_ops': billed_count,
                'non_billable_ops': non_billable_count,
                'failed_waived_ops': failed_waived_count,
                'total_consumed_credits': from_precise(billed_p),
                'total_lost_credits': from_precise(lost_p),
            },
            'provider_snapshots': latest_provider_snapshots(svc.CreditsSession),
            'top_actions': top_actions,
            'top_users': top_users,
        }

    @app.post('/api/credits/admin/reconcile/sync')
    def admin_sync_providers(user=Depends(current), db=Depends(get_db)):
        admin_only(user)
        snapshots = sync_provider_balances(app)
        audit(db, user, '同步外部供应商余额快照')
        return {'snapshots': snapshots, 'synced_at': utc_now_iso()}

    @app.get('/api/credits/admin/users')
    def admin_users(
        search: str = Query(''),
        role: str = Query(''),
        start_date: str | None = Query(None),
        end_date: str | None = Query(None),
        user=Depends(current),
        db=Depends(get_db),
    ):
        admin_only(user)
        svc = _credits()
        umap, tmap = _load_users_and_teams(db)
        s_bound, e_bound = _date_bounds(start_date, end_date)

        with svc.CreditsSession() as cdb:
            acc_map = {a.user_id: a for a in cdb.scalars(select(UserBlnkAccount)).all()}
            op_stmt = select(ExternalOpRecord)
            if s_bound:
                op_stmt = op_stmt.where(ExternalOpRecord.started_at >= s_bound)
            if e_bound:
                op_stmt = op_stmt.where(ExternalOpRecord.started_at <= e_bound)
            ops = list(cdb.scalars(op_stmt).all())

        stats_by_user: dict[str, dict[str, Any]] = {}
        for op in ops:
            slot = stats_by_user.setdefault(
                op.user_id,
                {'op_count': 0, 'billed': 0, 'lost': 0, 'failed_waived_count': 0, 'non_billable_count': 0},
            )
            slot['op_count'] += 1
            slot['billed'] += int(op.billed_precise or 0)
            slot['lost'] += int(op.lost_precise or 0)
            if op.billing_status == 'FAILED_WAIVED':
                slot['failed_waived_count'] += 1
            elif op.billing_status == 'NON_BILLABLE':
                slot['non_billable_count'] += 1

        q = search.strip().lower()
        rows = []
        for uid_val, u in umap.items():
            if role and u['role'] != role:
                continue
            if q and q not in (u['name'] or '').lower() and q not in (u['username'] or '').lower():
                continue
            acc = acc_map.get(uid_val)
            bal_p = int(acc.cached_balance_precise or 0) if acc else 0
            inf_p = int(acc.cached_inflight_precise or 0) if acc else 0
            st = stats_by_user.get(uid_val, {})
            rows.append(
                {
                    'user_id': uid_val,
                    'name': u['name'],
                    'username': u['username'],
                    'role': u['role'],
                    'team_id': u['team_id'],
                    'team_name': tmap.get(u['team_id'] or '', ''),
                    'active': u['active'],
                    'exempt': u['role'] == 'admin',
                    'initialized': bool(acc and acc.initialized_at),
                    'blnk_balance_id': acc.blnk_balance_id if acc else None,
                    'balance': from_precise(bal_p),
                    'inflight': from_precise(inf_p),
                    'available': from_precise(bal_p - inf_p),
                    'op_count': st.get('op_count', 0),
                    'consumed_credits': from_precise(st.get('billed', 0)),
                    'lost_credits': from_precise(st.get('lost', 0)),
                    'failed_waived_count': st.get('failed_waived_count', 0),
                    'non_billable_count': st.get('non_billable_count', 0),
                }
            )
        rows.sort(key=lambda item: (item['role'] == 'admin', -item['consumed_credits'], item['name']))
        return {'items': rows}

    @app.post('/api/credits/admin/users/batch-init')
    def admin_batch_init_users(user=Depends(current), db=Depends(get_db)):
        admin_only(user)
        svc = _credits()
        all_users = [
            {'id': u.id, 'role': u.role, 'team_id': u.team_id}
            for u in db.scalars(select(User).where(User.active.is_(True)))
        ]
        result = svc.batch_init_existing_users(all_users)
        audit(db, user, '批量初始化存量用户积分账户', f"initialized={result['initialized']}")
        return result

    @app.post('/api/credits/admin/users/{user_id}/reset')
    def admin_reset_user(user_id: str, data: AdminResetInput, user=Depends(current), db=Depends(get_db)):
        admin_only(user)
        target = db.get(User, user_id)
        if not target:
            raise HTTPException(404, '用户不存在')
        res = _credits().admin_reset_credits(
            user_id=target.id,
            user_role=target.role,
            team_id=target.team_id,
            target_credits=data.target_credits,
            operator_id=user.id,
            remark=data.remark,
        )
        audit(db, user, f'重置用户积分为 {data.target_credits:g}', target.id)
        return res

    @app.post('/api/credits/admin/users/{user_id}/adjust')
    def admin_adjust_user(user_id: str, data: AdminAdjustInput, user=Depends(current), db=Depends(get_db)):
        admin_only(user)
        target = db.get(User, user_id)
        if not target:
            raise HTTPException(404, '用户不存在')
        res = _credits().admin_adjust_credits(
            user_id=target.id,
            user_role=target.role,
            team_id=target.team_id,
            amount=data.amount,
            mode=data.mode,
            operator_id=user.id,
            remark=data.remark,
        )
        audit(db, user, f'调整用户积分 ({data.mode} {data.amount:g})', target.id)
        return res

    @app.get('/api/credits/admin/actions')
    def admin_actions(
        start_date: str | None = Query(None),
        end_date: str | None = Query(None),
        user=Depends(current),
    ):
        admin_only(user)
        svc = _credits()
        rule = svc.get_rule_config()
        s_bound, e_bound = _date_bounds(start_date, end_date)

        with svc.CreditsSession() as cdb:
            stmt = select(ExternalOpRecord)
            if s_bound:
                stmt = stmt.where(ExternalOpRecord.started_at >= s_bound)
            if e_bound:
                stmt = stmt.where(ExternalOpRecord.started_at <= e_bound)
            ops = list(cdb.scalars(stmt).all())

        agg: dict[str, dict[str, Any]] = {}
        for item in ACTION_CATALOG:
            cfg = (rule.action_configs_json or {}).get(item['action_key'], {})
            agg[item['action_key']] = {
                'action_key': item['action_key'],
                'code': item['code'],
                'action_label': item['label'],
                'category': item['category'],
                'billable_rule': True,
                'enabled': bool(cfg.get('enabled', True)),
                'configured_credits': float(cfg.get('credits', item['default_credits'])),
                'billing_unit': cfg.get('billing_unit', item['billing_unit']),
                'op_count': 0,
                'succeeded_count': 0,
                'failed_waived_count': 0,
                'non_billable_count': 0,
                'billed_credits': 0,
                'lost_credits': 0,
                'input_tokens': 0,
                'output_tokens': 0,
                'images': 0,
                'chars': 0,
                'sub_calls': 0,
            }
        for k, label in NON_BILLABLE_LABELS.items():
            agg[k] = {
                'action_key': k,
                'code': 'NB',
                'action_label': label,
                'category': '收费外调用',
                'billable_rule': False,
                'enabled': True,
                'configured_credits': 0.0,
                'billing_unit': 'non_billable',
                'op_count': 0,
                'succeeded_count': 0,
                'failed_waived_count': 0,
                'non_billable_count': 0,
                'billed_credits': 0,
                'lost_credits': 0,
                'input_tokens': 0,
                'output_tokens': 0,
                'images': 0,
                'chars': 0,
                'sub_calls': 0,
            }

        for op in ops:
            slot = agg.setdefault(
                op.action_key,
                {
                    'action_key': op.action_key,
                    'code': 'EXT',
                    'action_label': op.action_label or op.action_key,
                    'category': '其他',
                    'billable_rule': op.action_key in ACTION_CATALOG_BY_KEY,
                    'enabled': True,
                    'configured_credits': 0.0,
                    'billing_unit': 'per_call',
                    'op_count': 0,
                    'succeeded_count': 0,
                    'failed_waived_count': 0,
                    'non_billable_count': 0,
                    'billed_credits': 0,
                    'lost_credits': 0,
                    'input_tokens': 0,
                    'output_tokens': 0,
                    'images': 0,
                    'chars': 0,
                    'sub_calls': 0,
                },
            )
            slot['op_count'] += 1
            if op.op_status == 'succeeded':
                slot['succeeded_count'] += 1
            if op.billing_status == 'FAILED_WAIVED':
                slot['failed_waived_count'] += 1
            elif op.billing_status == 'NON_BILLABLE':
                slot['non_billable_count'] += 1
            slot['billed_credits'] += int(op.billed_precise or 0)
            slot['lost_credits'] += int(op.lost_precise or 0)
            slot['sub_calls'] += int(op.sub_call_count or 0)
            usg = op.usage_summary_json or {}
            slot['input_tokens'] += int(usg.get('input_tokens') or 0)
            slot['output_tokens'] += int(usg.get('output_tokens') or 0)
            slot['images'] += int(usg.get('images') or 0)
            slot['chars'] += int(usg.get('chars') or 0)

        items = [
            {
                **v,
                'billed_credits': from_precise(v['billed_credits']),
                'lost_credits': from_precise(v['lost_credits']),
            }
            for v in agg.values()
        ]
        return {'items': items}

    def _build_ops_query(
        *,
        user_id: str,
        action_key: str,
        billing_status: str,
        op_status: str,
        channel_mode: str,
        provider: str,
        has_external_usage: str,
        start_date: str | None,
        end_date: str | None,
        search: str,
    ):
        stmt = select(ExternalOpRecord)
        s_bound, e_bound = _date_bounds(start_date, end_date)
        if user_id:
            stmt = stmt.where(ExternalOpRecord.user_id == user_id)
        if action_key:
            stmt = stmt.where(ExternalOpRecord.action_key == action_key)
        if billing_status and billing_status != 'all':
            stmt = stmt.where(ExternalOpRecord.billing_status == billing_status)
        if op_status and op_status != 'all':
            stmt = stmt.where(ExternalOpRecord.op_status == op_status)
        if channel_mode and channel_mode != 'all':
            stmt = stmt.where(ExternalOpRecord.channel_mode == channel_mode)
        if has_external_usage in ('true', 'false'):
            stmt = stmt.where(ExternalOpRecord.has_external_usage.is_(has_external_usage == 'true'))
        if s_bound:
            stmt = stmt.where(ExternalOpRecord.started_at >= s_bound)
        if e_bound:
            stmt = stmt.where(ExternalOpRecord.started_at <= e_bound)
        if search:
            q = f'%{search.strip()}%'
            stmt = stmt.where(
                or_(
                    ExternalOpRecord.id.ilike(q),
                    ExternalOpRecord.action_label.ilike(q),
                    ExternalOpRecord.ref_id.ilike(q),
                    ExternalOpRecord.error_message.ilike(q),
                )
            )
        return stmt, provider.strip().lower()

    @app.get('/api/credits/admin/operations')
    def admin_operations(
        user_id: str = Query(''),
        action_key: str = Query(''),
        billing_status: str = Query('all'),
        op_status: str = Query('all'),
        channel_mode: str = Query('all'),
        provider: str = Query(''),
        has_external_usage: str = Query('all'),
        start_date: str | None = Query(None),
        end_date: str | None = Query(None),
        search: str = Query(''),
        page: int = Query(1, ge=1),
        page_size: int = Query(20, ge=1, le=100),
        user=Depends(current),
        db=Depends(get_db),
    ):
        admin_only(user)
        svc = _credits()
        umap, tmap = _load_users_and_teams(db)
        stmt, prov_filter = _build_ops_query(
            user_id=user_id,
            action_key=action_key,
            billing_status=billing_status,
            op_status=op_status,
            channel_mode=channel_mode,
            provider=provider,
            has_external_usage=has_external_usage,
            start_date=start_date,
            end_date=end_date,
            search=search,
        )
        with svc.CreditsSession() as cdb:
            if prov_filter:
                all_rows = [r for r in cdb.scalars(stmt.order_by(desc(ExternalOpRecord.started_at))).all() if prov_filter in [str(p).lower() for p in (r.providers_json or [])]]
                total = len(all_rows)
                rows = all_rows[(page - 1) * page_size : page * page_size]
            else:
                total = cdb.scalar(select(func.count()).select_from(stmt.subquery())) or 0
                rows = list(
                    cdb.scalars(
                        stmt.order_by(desc(ExternalOpRecord.started_at)).offset((page - 1) * page_size).limit(page_size)
                    ).all()
                )
        return {
            'total': int(total),
            'page': page,
            'page_size': page_size,
            'items': [_serialize_op(r, umap, tmap) for r in rows],
        }

    @app.get('/api/credits/admin/operations/export')
    def admin_operations_export(
        user_id: str = Query(''),
        action_key: str = Query(''),
        billing_status: str = Query('all'),
        op_status: str = Query('all'),
        channel_mode: str = Query('all'),
        provider: str = Query(''),
        has_external_usage: str = Query('all'),
        start_date: str | None = Query(None),
        end_date: str | None = Query(None),
        search: str = Query(''),
        user=Depends(current),
        db=Depends(get_db),
    ):
        admin_only(user)
        svc = _credits()
        umap, tmap = _load_users_and_teams(db)
        stmt, prov_filter = _build_ops_query(
            user_id=user_id,
            action_key=action_key,
            billing_status=billing_status,
            op_status=op_status,
            channel_mode=channel_mode,
            provider=provider,
            has_external_usage=has_external_usage,
            start_date=start_date,
            end_date=end_date,
            search=search,
        )
        with svc.CreditsSession() as cdb:
            rows = list(cdb.scalars(stmt.order_by(desc(ExternalOpRecord.started_at)).limit(5000)).all())
            if prov_filter:
                rows = [r for r in rows if prov_filter in [str(p).lower() for p in (r.providers_json or [])]]

        buf = io.StringIO()
        buf.write('\ufeff')
        writer = csv.writer(buf)
        writer.writerow([
            '记录ID', '时间', '用户', '角色', '团队', '操作项', '计费分类', '执行状态', '通道模式',
            '实扣积分', '失败免扣损耗积分', '是否触发外部资源', '子调用数', '外部供应商',
            '输入Tokens', '输出Tokens', '生图数', 'TTS字符数', 'AI成本(¥)', '外部成本(¥)', '总成本(¥)', '关联对象ID', '错误信息',
        ])
        for op in rows:
            s = _serialize_op(op, umap, tmap)
            usg = s['usage_summary']
            writer.writerow([
                _csv_cell(s['id']),
                _csv_cell(s['started_at']),
                _csv_cell(s['user_name']),
                _csv_cell(s['user_role']),
                _csv_cell(s['team_name']),
                _csv_cell(s['action_label']),
                _csv_cell(s['billing_status']),
                _csv_cell(s['op_status']),
                _csv_cell(s['channel_mode']),
                s['billed_credits'],
                s['lost_credits'],
                '是' if s['has_external_usage'] else '否',
                s['sub_call_count'],
                _csv_cell(','.join(s['providers'])),
                usg.get('input_tokens', 0),
                usg.get('output_tokens', 0),
                usg.get('images', 0),
                usg.get('chars', 0),
                '—' if s['ai_cost_cny'] is None else s['ai_cost_cny'],
                '—' if s['external_cost_cny'] is None else s['external_cost_cny'],
                '—' if s['total_cost_cny'] is None else s['total_cost_cny'],
                _csv_cell(s['ref_id']),
                _csv_cell(s['error_message'] or ''),
            ])
        audit(db, user, '导出外部操作与成本明细 CSV', str(len(rows)))
        filename = f"credits-operations-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}.csv"
        return StreamingResponse(
            iter([buf.getvalue()]),
            media_type='text/csv; charset=utf-8',
            headers={'Content-Disposition': f'attachment; filename="{filename}"'},
        )

    @app.get('/api/credits/admin/operations/{op_id}')
    def admin_operation_detail(op_id: str, user=Depends(current), db=Depends(get_db)):
        admin_only(user)
        svc = _credits()
        umap, tmap = _load_users_and_teams(db)
        with svc.CreditsSession() as cdb:
            op = cdb.get(ExternalOpRecord, op_id)
            if not op:
                raise HTTPException(404, '操作明细不存在')
            sub_calls = list(
                cdb.scalars(select(ExternalSubCall).where(ExternalSubCall.op_id == op_id).order_by(ExternalSubCall.created_at)).all()
            )
            tx = cdb.scalar(select(CreditTxMirror).where(CreditTxMirror.op_id == op_id))
        return {
            'operation': _serialize_op(op, umap, tmap),
            'sub_calls': [_serialize_sub_call(sc) for sc in sub_calls],
            'ledger_tx': _serialize_tx(tx, umap) if tx else None,
        }

    @app.get('/api/credits/admin/rules')
    def admin_get_rules(user=Depends(current)):
        admin_only(user)
        rule = _credits().get_rule_config()
        return {
            'enabled': bool(rule.enabled),
            'fail_open': bool(rule.fail_open),
            'new_user_default_credits': from_precise(rule.new_user_default_precise),
            'non_official_ratio': float(rule.non_official_ratio or 0.0),
            'rounding_mode': rule.rounding_mode,
            'action_configs': rule.action_configs_json,
            'catalog': ACTION_CATALOG,
            'non_billable_labels': NON_BILLABLE_LABELS,
            'updated_at': rule.updated_at,
        }

    @app.put('/api/credits/admin/rules')
    def admin_update_rules(data: RuleUpdateInput, user=Depends(current), db=Depends(get_db)):
        admin_only(user)
        rule = _credits().update_rule_config(data.model_dump(exclude_none=True))
        audit(db, user, '更新积分系统计费规则配置')
        return {
            'enabled': bool(rule.enabled),
            'fail_open': bool(rule.fail_open),
            'new_user_default_credits': from_precise(rule.new_user_default_precise),
            'non_official_ratio': float(rule.non_official_ratio or 0.0),
            'rounding_mode': rule.rounding_mode,
            'action_configs': rule.action_configs_json,
            'updated_at': rule.updated_at,
        }

    @app.get('/api/credits/admin/funding-batches')
    def admin_list_funding_batches(user=Depends(current)):
        admin_only(user)
        with _credits().CreditsSession() as cdb:
            rows = list(cdb.scalars(select(ProviderFundingBatch).order_by(desc(ProviderFundingBatch.purchase_date), desc(ProviderFundingBatch.created_at))).all())
        return {
            'items': [
                {
                    'id': b.id,
                    'provider': b.provider,
                    'purchase_date': b.purchase_date,
                    'billing_mode': b.billing_mode,
                    'paid_cny': b.paid_cny,
                    'granted_units': b.granted_units,
                    'unit_name': b.unit_name,
                    'valid_from': b.valid_from,
                    'valid_until': b.valid_until,
                    'effective_cny_per_unit': b.effective_cny_per_unit,
                    'remark': b.remark,
                    'created_by': b.created_by,
                    'created_at': b.created_at,
                }
                for b in rows
            ]
        }

    @app.post('/api/credits/admin/funding-batches')
    def admin_create_funding_batch(data: FundingBatchCreateInput, user=Depends(current), db=Depends(get_db)):
        admin_only(user)
        rate = (
            float(data.effective_cny_per_unit)
            if data.effective_cny_per_unit is not None
            else round(float(data.paid_cny) / float(data.granted_units), 6)
        )
        batch = ProviderFundingBatch(
            id=new_id('fb'),
            provider=data.provider.strip(),
            purchase_date=data.purchase_date.strip(),
            billing_mode=data.billing_mode,
            paid_cny=float(data.paid_cny),
            granted_units=float(data.granted_units),
            unit_name=data.unit_name.strip(),
            valid_from=data.valid_from,
            valid_until=data.valid_until,
            effective_cny_per_unit=rate,
            remark=data.remark,
            created_by=user.id,
            created_at=utc_now_iso(),
        )
        with _credits().CreditsSession() as cdb:
            cdb.add(batch)
            cdb.commit()
            cdb.refresh(batch)
        audit(db, user, f'登记采购充值批次 {batch.provider}', batch.id)
        return {'id': batch.id, 'effective_cny_per_unit': batch.effective_cny_per_unit}

    @app.delete('/api/credits/admin/funding-batches/{batch_id}')
    def admin_delete_funding_batch(batch_id: str, user=Depends(current), db=Depends(get_db)):
        admin_only(user)
        with _credits().CreditsSession() as cdb:
            row = cdb.get(ProviderFundingBatch, batch_id)
            if not row:
                raise HTTPException(404, '采购批次不存在')
            cdb.delete(row)
            cdb.commit()
        audit(db, user, '删除采购充值批次', batch_id)
        return {'ok': True}

    @app.post('/api/credits/admin/compensations/retry')
    def admin_retry_compensations(user=Depends(current), db=Depends(get_db)):
        admin_only(user)
        svc = _credits()
        swept = svc.sweep_expired_holds()
        resolved = svc.retry_compensations()
        with svc.CreditsSession() as cdb:
            pending = cdb.scalar(select(func.count()).select_from(CreditsCompensation).where(CreditsCompensation.status == 'pending')) or 0
        audit(db, user, '执行积分补偿与超时回收重试')
        return {'swept_holds': swept, 'resolved_compensations': resolved, 'remaining_pending': int(pending)}
