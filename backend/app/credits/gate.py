"""Core Blnk-backed credits gate, settlement, reset, compensation, and user initialization."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import logging
import math
import os
import threading
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func, select

from .blnk_client import (
    BlnkClient,
    BlnkError,
    BlnkUnavailableError,
    InMemoryBlnkClient,
    InsufficientCreditsError,
)
from .db import (
    ACTION_CATALOG,
    ACTION_CATALOG_BY_KEY,
    LEDGER_NAME,
    CreditRuleConfig,
    CreditsCompensation,
    CreditTxMirror,
    ExternalOpRecord,
    UserBlnkAccount,
    default_action_configs,
    from_precise,
    new_id,
    to_precise,
    utc_now_iso,
)
from .recorder import CreditsRecorder, OpContextState

log = logging.getLogger('acquisition.credits.gate')


class CreditInsufficientError(HTTPException):
    """HTTP 402 raised when available credits cannot cover an action hold."""

    def __init__(self, *, action_key: str, action_label: str, available: float, required: float):
        detail = {
            'code': 'INSUFFICIENT_CREDITS',
            'message': f'积分不足：当前可用 {available:g} 积分，「{action_label}」需要 {required:g} 积分，请联系管理员重置或充值',
            'action_key': action_key,
            'action_label': action_label,
            'available_credits': available,
            'required_credits': required,
        }
        super().__init__(status_code=402, detail=detail)
        self.available_credits = available
        self.required_credits = required


@dataclass
class CreditHold:
    op_id: str
    op_state: OpContextState
    user_id: str
    user_role: str
    team_id: str | None
    action_key: str
    action_label: str
    channel_mode: str
    reserved_precise: int
    exempt: bool = False
    fail_open_bypassed: bool = False
    blnk_tx_id: str | None = None
    blnk_balance_id: str | None = None
    settled: bool = False


def _apply_rounding(credits_float: float, rounding_mode: str) -> int:
    val = max(0.0, float(credits_float or 0.0))
    if val == 0.0:
        return 0
    if rounding_mode == 'ceil':
        return int(math.ceil(val)) * 100
    if rounding_mode == 'round':
        return int(round(val)) * 100
    return to_precise(val)


def compute_effective_precise(
    rule: CreditRuleConfig,
    action_key: str,
    *,
    channel_mode: str = 'platform_official',
    units: float = 1.0,
) -> int:
    if not rule.enabled:
        return 0
    cfg = (rule.action_configs_json or {}).get(action_key)
    if not cfg or not cfg.get('enabled', True):
        return 0
    base = float(cfg.get('credits') or 0.0)
    if action_key == 'biz_ai_image_generate' and cfg.get('billing_unit') == 'per_image':
        base = base * max(1.0, float(units or 1.0))

    if channel_mode == 'personal_credential':
        mode = str(cfg.get('personal_override_mode') or 'inherit_global')
        if mode == 'fixed':
            amt = float(cfg.get('personal_fixed_credits') or 0.0)
        elif mode == 'percent':
            amt = base * max(0.0, float(cfg.get('personal_percent') or 0.0))
        else:
            amt = base * max(0.0, float(rule.non_official_ratio or 0.0))
    else:
        amt = base
    return _apply_rounding(amt, str(rule.rounding_mode or 'round_2'))


def _is_not_found_error(exc: Exception) -> bool:
    if not isinstance(exc, BlnkError) or isinstance(exc, (BlnkUnavailableError, InsufficientCreditsError)):
        return False
    if exc.status_code == 404:
        return True
    return 'not found' in str(exc).lower()


class CreditsService:
    """Orchestrates Blnk double-entry holds, settlements, resets, compensations, and recorder."""

    def __init__(
        self,
        *,
        main_session_factory,
        credits_session_factory,
        blnk_client: BlnkClient | InMemoryBlnkClient | None = None,
        recorder: CreditsRecorder | None = None,
        async_writer: bool = True,
    ) -> None:
        self.MainSession = main_session_factory
        self.CreditsSession = credits_session_factory
        if blnk_client is not None:
            self.blnk = blnk_client
        else:
            blnk_url = (os.environ.get('BLNK_URL') or '').strip()
            blnk_key = (os.environ.get('BLNK_SECRET_KEY') or '').strip()
            if blnk_url:
                self.blnk = BlnkClient(blnk_url, blnk_key)
            else:
                self.blnk = InMemoryBlnkClient()
        self.recorder = recorder or CreditsRecorder(credits_session_factory, async_writer=async_writer)
        self._ledger_lock = threading.Lock()
        self._user_locks_guard = threading.Lock()
        self._user_locks: dict[str, threading.RLock] = {}
        self._ledger_id: str | None = (os.environ.get('BLNK_LEDGER_ID') or '').strip() or None
        self._stop_event = threading.Event()
        self._sweeper_thread: threading.Thread | None = None
        if isinstance(self.blnk, InMemoryBlnkClient):
            self._hydrate_in_memory_blnk()

    def _hydrate_in_memory_blnk(self, only_user_id: str | None = None) -> None:
        """Restore InMemoryBlnkClient ledgers, balances, and active INFLIGHT holds from credits_meta.db."""
        if not isinstance(self.blnk, InMemoryBlnkClient):
            return
        try:
            with self.CreditsSession() as db:
                cfg = db.get(CreditRuleConfig, 'default')
                if cfg and cfg.blnk_ledger_id:
                    self.blnk.hydrate_ledger(cfg.blnk_ledger_id, LEDGER_NAME, {'app': 'acquisition-space'})
                    if not self._ledger_id:
                        self._ledger_id = cfg.blnk_ledger_id
                if only_user_id is not None:
                    row = db.get(UserBlnkAccount, str(only_user_id))
                    acc_rows = [row] if row is not None else []
                else:
                    acc_rows = list(db.scalars(select(UserBlnkAccount)).all())
                balance_by_user: dict[str, str] = {}
                for acc in acc_rows:
                    self.blnk.hydrate_balance(
                        ledger_id=acc.blnk_ledger_id or self._ledger_id or LEDGER_NAME,
                        balance_id=acc.blnk_balance_id,
                        user_id=acc.user_id,
                        balance_precise=int(acc.cached_balance_precise or 0),
                        inflight_debit_precise=0,
                    )
                    balance_by_user[acc.user_id] = acc.blnk_balance_id
                if not balance_by_user:
                    return
                tx_query = select(CreditTxMirror)
                if only_user_id is not None:
                    tx_query = tx_query.where(CreditTxMirror.user_id == str(only_user_id))
                for tx_row in db.scalars(tx_query).all():
                    if tx_row.idempotency_key:
                        self.blnk.hydrate_reference(tx_row.idempotency_key)
                    if tx_row.status == 'INFLIGHT' and tx_row.blnk_tx_id and int(tx_row.amount_precise or 0) > 0:
                        bid = balance_by_user.get(tx_row.user_id)
                        if bid:
                            self.blnk.hydrate_inflight_hold(
                                transaction_id=tx_row.blnk_tx_id,
                                reference=tx_row.idempotency_key or f'hold:{tx_row.op_id or tx_row.id}',
                                source=bid,
                                destination='@Revenue:Usage',
                                amount_precise=int(tx_row.amount_precise),
                                description=tx_row.remark or '',
                                meta_data={'user_id': tx_row.user_id, 'op_id': tx_row.op_id or ''},
                            )
        except Exception as exc:
            log.warning('hydrate in-memory blnk state skipped: %s', exc)

    def _refresh_ledger(self) -> str:
        with self._ledger_lock:
            self._ledger_id = None
            lid = self.blnk.ensure_ledger(LEDGER_NAME, {'app': 'acquisition-space'})
            self._ledger_id = lid
            with self.CreditsSession() as db:
                cfg = db.get(CreditRuleConfig, 'default')
                if cfg:
                    cfg.blnk_ledger_id = lid
                    db.commit()
            return lid

    def _recover_missing_balance(
        self,
        *,
        user_id: str,
        user_role: str = 'member',
        team_id: str | None = None,
        acc: UserBlnkAccount,
    ) -> UserBlnkAccount:
        """Self-heal when a persisted blnk_balance_id returns 404 (in-memory restart or reset Blnk DB)."""
        uid = str(user_id)
        with self._user_lock(uid):
            with self.CreditsSession() as db:
                cur = db.get(UserBlnkAccount, uid)
            if cur is not None and cur.blnk_balance_id != acc.blnk_balance_id:
                return cur
            target = cur or acc
            if isinstance(self.blnk, InMemoryBlnkClient):
                log.warning('recovering missing in-memory blnk balance %s for user=%s', target.blnk_balance_id, uid)
                self._hydrate_in_memory_blnk(only_user_id=uid)
                return target
            log.warning(
                'blnk balance %s missing for user=%s; recreating balance from cached state (%s)',
                target.blnk_balance_id,
                uid,
                target.cached_balance_precise,
            )
            ledger_id = self._refresh_ledger()
            new_bid = self.blnk.create_balance(ledger_id, uid, {'role': user_role, 'recovered_from': target.blnk_balance_id})
            restore_amt = int(target.cached_balance_precise or 0)
            if restore_amt == 0 and not target.initialized_at and user_role != 'admin':
                rule = self.get_rule_config()
                restore_amt = int(rule.new_user_default_precise or 0)
            if restore_amt > 0:
                self.blnk.transfer(
                    source='@Grant:Init',
                    destination=new_bid,
                    amount_precise=restore_amt,
                    reference=f'recover_bal:{uid}:{new_id()}',
                    description='积分账本余额自动恢复',
                    allow_overdraft=True,
                    meta_data={'user_id': uid, 'entry_type': 'RECOVER_BALANCE', 'old_balance_id': target.blnk_balance_id},
                )
            with self.CreditsSession() as db:
                row = db.get(UserBlnkAccount, uid)
                if row:
                    row.blnk_balance_id = new_bid
                    row.blnk_ledger_id = ledger_id
                    row.cached_balance_precise = restore_amt
                    row.cached_inflight_precise = 0
                    if restore_amt > 0 and not row.initialized_at:
                        row.initialized_at = utc_now_iso()
                    row.updated_at = utc_now_iso()
                    db.commit()
                    db.refresh(row)
                    return row
            return target

    def _user_lock(self, user_id: str) -> threading.RLock:
        with self._user_locks_guard:
            lock = self._user_locks.get(user_id)
            if lock is None:
                lock = threading.RLock()
                self._user_locks[user_id] = lock
            return lock

    def start_background_tasks(self, interval_seconds: int = 60) -> None:
        if self._sweeper_thread and self._sweeper_thread.is_alive():
            return
        self._stop_event.clear()

        def _loop():
            while not self._stop_event.wait(interval_seconds):
                try:
                    self.sweep_expired_holds()
                    self.retry_compensations()
                except Exception as exc:
                    log.warning('credits sweeper iteration failed (fail-open): %s', exc)

        self._sweeper_thread = threading.Thread(target=_loop, name='credits-sweeper', daemon=True)
        self._sweeper_thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._sweeper_thread and self._sweeper_thread.is_alive():
            self._sweeper_thread.join(timeout=2.0)
        self.recorder.stop(timeout=2.0)
        try:
            self.blnk.close()
        except Exception:
            pass

    def get_rule_config(self) -> CreditRuleConfig:
        with self.CreditsSession() as db:
            cfg = db.get(CreditRuleConfig, 'default')
            if not cfg:
                cfg = CreditRuleConfig(id='default', action_configs_json=default_action_configs())
                db.add(cfg)
                db.commit()
                db.refresh(cfg)
            return cfg

    def update_rule_config(self, updates: dict[str, Any]) -> CreditRuleConfig:
        with self.CreditsSession() as db:
            cfg = db.get(CreditRuleConfig, 'default')
            if not cfg:
                cfg = CreditRuleConfig(id='default', action_configs_json=default_action_configs())
                db.add(cfg)
                db.flush()
            if 'enabled' in updates:
                cfg.enabled = bool(updates['enabled'])
            if 'fail_open' in updates:
                cfg.fail_open = bool(updates['fail_open'])
            if 'new_user_default_credits' in updates:
                cfg.new_user_default_precise = max(0, to_precise(updates['new_user_default_credits']))
            if 'non_official_ratio' in updates:
                cfg.non_official_ratio = max(0.0, float(updates['non_official_ratio']))
            if 'rounding_mode' in updates and updates['rounding_mode'] in ('round_2', 'ceil', 'round'):
                cfg.rounding_mode = updates['rounding_mode']
            if 'action_configs' in updates and isinstance(updates['action_configs'], dict):
                merged = dict(cfg.action_configs_json or default_action_configs())
                for k, v in updates['action_configs'].items():
                    if k not in ACTION_CATALOG_BY_KEY or not isinstance(v, dict):
                        continue
                    slot = dict(merged.get(k) or {})
                    if 'enabled' in v:
                        slot['enabled'] = bool(v['enabled'])
                    if 'credits' in v:
                        slot['credits'] = max(0.0, round(float(v['credits']), 2))
                    if 'billing_unit' in v and ACTION_CATALOG_BY_KEY[k].get('supports_per_unit'):
                        if v['billing_unit'] in ('per_image', 'per_call'):
                            slot['billing_unit'] = v['billing_unit']
                    if 'personal_override_mode' in v and v['personal_override_mode'] in ('inherit_global', 'percent', 'fixed'):
                        slot['personal_override_mode'] = v['personal_override_mode']
                    if 'personal_percent' in v:
                        slot['personal_percent'] = max(0.0, float(v['personal_percent']))
                    if 'personal_fixed_credits' in v:
                        slot['personal_fixed_credits'] = max(0.0, round(float(v['personal_fixed_credits']), 2))
                    merged[k] = slot
                cfg.action_configs_json = merged
            cfg.updated_at = utc_now_iso()
            db.commit()
            db.refresh(cfg)
            return cfg

    def ensure_ledger(self) -> str:
        if self._ledger_id:
            return self._ledger_id
        with self._ledger_lock:
            if self._ledger_id:
                return self._ledger_id
            with self.CreditsSession() as db:
                cfg = db.get(CreditRuleConfig, 'default')
                if cfg and cfg.blnk_ledger_id:
                    self._ledger_id = cfg.blnk_ledger_id
                    return self._ledger_id
            lid = self.blnk.ensure_ledger(LEDGER_NAME, {'app': 'acquisition-space'})
            self._ledger_id = lid
            with self.CreditsSession() as db:
                cfg = db.get(CreditRuleConfig, 'default')
                if cfg:
                    cfg.blnk_ledger_id = lid
                    db.commit()
            return lid

    def _enqueue_compensation(self, kind: str, payload: dict[str, Any], error_message: str) -> None:
        try:
            with self.CreditsSession() as db:
                db.add(
                    CreditsCompensation(
                        id=new_id('comp'),
                        kind=kind,
                        payload_json=payload,
                        status='pending',
                        error_message=error_message[:500],
                        created_at=utc_now_iso(),
                    )
                )
                db.commit()
        except Exception as exc:
            log.warning('enqueue_compensation failed: %s', exc)

    def _sync_account_cache(self, user_id: str, balance_id: str) -> tuple[int, int]:
        bal = self.blnk.get_balance(balance_id)
        with self.CreditsSession() as db:
            acc = db.get(UserBlnkAccount, user_id)
            if acc:
                acc.cached_balance_precise = bal.balance_precise
                acc.cached_inflight_precise = bal.inflight_debit_precise
                acc.updated_at = utc_now_iso()
                db.commit()
        return bal.balance_precise, bal.inflight_debit_precise

    def ensure_user_credit_account(
        self,
        *,
        user_id: str,
        user_role: str = 'member',
        team_id: str | None = None,
        grant_initial: bool = True,
    ) -> UserBlnkAccount | None:
        """Idempotently create a user's Blnk balance and credit initial quota (non-admin)."""
        uid = str(user_id)
        with self._user_lock(uid):
            with self.CreditsSession() as db:
                existing = db.get(UserBlnkAccount, uid)
                if existing:
                    return existing
            try:
                ledger_id = self.ensure_ledger()
                try:
                    balance_id = self.blnk.create_balance(ledger_id, uid, {'role': user_role})
                except BlnkError as exc:
                    if not _is_not_found_error(exc):
                        raise
                    ledger_id = self._refresh_ledger()
                    balance_id = self.blnk.create_balance(ledger_id, uid, {'role': user_role})
                rule = self.get_rule_config()
                init_amt = int(rule.new_user_default_precise or 0) if (grant_initial and user_role != 'admin') else 0

                with self.CreditsSession() as db:
                    again = db.get(UserBlnkAccount, uid)
                    if again:
                        return again
                    acc = UserBlnkAccount(
                        user_id=uid,
                        blnk_balance_id=balance_id,
                        blnk_ledger_id=ledger_id,
                        cached_balance_precise=0,
                        cached_inflight_precise=0,
                        initialized_at=utc_now_iso() if init_amt > 0 else None,
                        updated_at=utc_now_iso(),
                    )
                    db.add(acc)
                    db.commit()
                    db.refresh(acc)

                if init_amt > 0:
                    ref = f'init_grant:{uid}'
                    with self.CreditsSession() as db:
                        already_tx = db.scalar(select(CreditTxMirror).where(CreditTxMirror.idempotency_key == ref))
                    if not already_tx:
                        tx = self.blnk.transfer(
                            source='@Grant:Init',
                            destination=balance_id,
                            amount_precise=init_amt,
                            reference=ref,
                            description='新会员默认初始积分发放',
                            allow_overdraft=True,
                            meta_data={'user_id': uid, 'entry_type': 'INIT_GRANT'},
                        )
                        bal_p, inf_p = self._sync_account_cache(uid, balance_id)
                        with self.CreditsSession() as db:
                            db.add(
                                CreditTxMirror(
                                    id=new_id('txm'),
                                    blnk_tx_id=tx.transaction_id,
                                    idempotency_key=ref,
                                    user_id=uid,
                                    user_role=user_role,
                                    team_id=team_id,
                                    entry_type='INIT_GRANT',
                                    status='APPLIED',
                                    action_key='init_grant',
                                    action_label='初始发放',
                                    channel_mode='platform_official',
                                    amount_precise=init_amt,
                                    signed_delta_precise=init_amt,
                                    balance_after_precise=bal_p,
                                    remark='新会员默认初始积分发放',
                                    created_at=utc_now_iso(),
                                    settled_at=utc_now_iso(),
                                )
                            )
                            db.commit()
                with self.CreditsSession() as db:
                    return db.get(UserBlnkAccount, uid)
            except BlnkUnavailableError as exc:
                self._enqueue_compensation(
                    'init_account',
                    {'user_id': uid, 'user_role': user_role, 'team_id': team_id, 'grant_initial': grant_initial},
                    str(exc),
                )
                return None

    def batch_init_existing_users(self, users: list[dict[str, Any]]) -> dict[str, int]:
        """Ensure existing active non-admin users each have a Blnk balance & initial grant."""
        initialized = 0
        skipped = 0
        failed = 0
        for u in users:
            uid = str(u.get('id') or '')
            role = str(u.get('role') or 'member')
            team_id = u.get('team_id')
            if not uid or role == 'admin':
                skipped += 1
                continue
            with self.CreditsSession() as db:
                acc = db.get(UserBlnkAccount, uid)
                if acc and acc.initialized_at:
                    skipped += 1
                    continue
            res = self.ensure_user_credit_account(user_id=uid, user_role=role, team_id=team_id, grant_initial=True)
            if res is not None:
                initialized += 1
            else:
                failed += 1
        return {'initialized': initialized, 'skipped': skipped, 'failed': failed}

    def get_user_balance_summary(self, user_id: str, user_role: str = 'member', team_id: str | None = None) -> dict[str, Any]:
        uid = str(user_id)
        if user_role == 'admin':
            return {
                'user_id': uid,
                'role': 'admin',
                'exempt': True,
                'balance': 0.0,
                'inflight': 0.0,
                'available': 0.0,
                'blnk_connected': True,
            }
        acc = self.ensure_user_credit_account(user_id=uid, user_role=user_role, team_id=team_id, grant_initial=True)
        if acc is None:
            with self.CreditsSession() as db:
                cached = db.get(UserBlnkAccount, uid)
            bal_p = cached.cached_balance_precise if cached else 0
            inf_p = cached.cached_inflight_precise if cached else 0
            return {
                'user_id': uid,
                'role': user_role,
                'exempt': False,
                'balance': from_precise(bal_p),
                'inflight': from_precise(inf_p),
                'available': from_precise(bal_p - inf_p),
                'blnk_connected': False,
            }
        try:
            try:
                bal_p, inf_p = self._sync_account_cache(uid, acc.blnk_balance_id)
            except BlnkError as exc:
                if not _is_not_found_error(exc):
                    raise
                acc = self._recover_missing_balance(user_id=uid, user_role=user_role, team_id=team_id, acc=acc)
                bal_p, inf_p = self._sync_account_cache(uid, acc.blnk_balance_id)
            return {
                'user_id': uid,
                'role': user_role,
                'exempt': False,
                'balance': from_precise(bal_p),
                'inflight': from_precise(inf_p),
                'available': from_precise(bal_p - inf_p),
                'blnk_connected': True,
            }
        except BlnkUnavailableError:
            return {
                'user_id': uid,
                'role': user_role,
                'exempt': False,
                'balance': from_precise(acc.cached_balance_precise),
                'inflight': from_precise(acc.cached_inflight_precise),
                'available': from_precise(acc.cached_balance_precise - acc.cached_inflight_precise),
                'blnk_connected': False,
            }

    def reserve_credits(
        self,
        *,
        user_id: str,
        user_role: str = 'member',
        team_id: str | None = None,
        action_key: str,
        ref_kind: str = '',
        ref_id: str = '',
        channel_mode: str = 'platform_official',
        units: float = 1.0,
        op_id: str | None = None,
    ) -> CreditHold:
        """Reserve inflight credits in Blnk before starting a billable action (or exempt/fail-open)."""
        uid = str(user_id or 'system')
        oid = op_id or new_id('op')
        meta = ACTION_CATALOG_BY_KEY.get(action_key, {})
        label = str(meta.get('label') or action_key)
        ttl_min = int(meta.get('hold_ttl_minutes') or 30)
        expires_at = (datetime.now(timezone.utc) + timedelta(minutes=ttl_min)).isoformat()

        if user_role == 'admin':
            state = self.recorder.create_op_record(
                op_id=oid,
                user_id=uid,
                user_role=user_role,
                team_id=team_id,
                action_key=action_key,
                action_label=label,
                ref_kind=ref_kind,
                ref_id=ref_id,
                billing_status='NON_BILLABLE',
                op_status='running',
                channel_mode=channel_mode,
            )
            return CreditHold(
                op_id=oid,
                op_state=state,
                user_id=uid,
                user_role=user_role,
                team_id=team_id,
                action_key=action_key,
                action_label=label,
                channel_mode=channel_mode,
                reserved_precise=0,
                exempt=True,
            )

        rule = self.get_rule_config()
        reserved_precise = compute_effective_precise(rule, action_key, channel_mode=channel_mode, units=units)
        if reserved_precise <= 0:
            state = self.recorder.create_op_record(
                op_id=oid,
                user_id=uid,
                user_role=user_role,
                team_id=team_id,
                action_key=action_key,
                action_label=label,
                ref_kind=ref_kind,
                ref_id=ref_id,
                billing_status='NON_BILLABLE',
                op_status='running',
                channel_mode=channel_mode,
            )
            return CreditHold(
                op_id=oid,
                op_state=state,
                user_id=uid,
                user_role=user_role,
                team_id=team_id,
                action_key=action_key,
                action_label=label,
                channel_mode=channel_mode,
                reserved_precise=0,
                exempt=True,
            )

        acc = self.ensure_user_credit_account(user_id=uid, user_role=user_role, team_id=team_id, grant_initial=True)
        if acc is None:
            if not rule.fail_open:
                raise HTTPException(503, '积分账本服务暂不可用，请稍后重试')
            self._enqueue_compensation(
                'missed_hold',
                {'op_id': oid, 'user_id': uid, 'action_key': action_key, 'amount_precise': reserved_precise},
                'Blnk account unavailable during reserve',
            )
            state = self.recorder.create_op_record(
                op_id=oid,
                user_id=uid,
                user_role=user_role,
                team_id=team_id,
                action_key=action_key,
                action_label=label,
                ref_kind=ref_kind,
                ref_id=ref_id,
                billing_status='BILLED',
                op_status='running',
                channel_mode=channel_mode,
                hold_expires_at=expires_at,
            )
            return CreditHold(
                op_id=oid,
                op_state=state,
                user_id=uid,
                user_role=user_role,
                team_id=team_id,
                action_key=action_key,
                action_label=label,
                channel_mode=channel_mode,
                reserved_precise=reserved_precise,
                fail_open_bypassed=True,
            )

        try:
            ref = f'hold:{oid}'
            try:
                tx = self.blnk.create_inflight_hold(
                    source=acc.blnk_balance_id,
                    destination='@Revenue:Usage',
                    amount_precise=reserved_precise,
                    reference=ref,
                    description=f'{label} 预扣冻结',
                    expiry_minutes=ttl_min,
                    meta_data={'user_id': uid, 'op_id': oid, 'action_key': action_key, 'ref_id': str(ref_id or '')},
                )
            except BlnkError as exc:
                if not _is_not_found_error(exc):
                    raise
                acc = self._recover_missing_balance(user_id=uid, user_role=user_role, team_id=team_id, acc=acc)
                tx = self.blnk.create_inflight_hold(
                    source=acc.blnk_balance_id,
                    destination='@Revenue:Usage',
                    amount_precise=reserved_precise,
                    reference=ref,
                    description=f'{label} 预扣冻结',
                    expiry_minutes=ttl_min,
                    meta_data={'user_id': uid, 'op_id': oid, 'action_key': action_key, 'ref_id': str(ref_id or '')},
                )
            bal_p, _inf_p = self._sync_account_cache(uid, acc.blnk_balance_id)
        except InsufficientCreditsError:
            avail = 0.0
            try:
                bal = self.blnk.get_balance(acc.blnk_balance_id)
                avail = from_precise(bal.available_precise)
            except Exception:
                avail = from_precise(acc.cached_balance_precise - acc.cached_inflight_precise)
            raise CreditInsufficientError(
                action_key=action_key,
                action_label=label,
                available=avail,
                required=from_precise(reserved_precise),
            )
        except BlnkUnavailableError as exc:
            if not rule.fail_open:
                raise HTTPException(503, '积分账本服务暂不可用，请稍后重试')
            self._enqueue_compensation(
                'missed_hold',
                {'op_id': oid, 'user_id': uid, 'action_key': action_key, 'amount_precise': reserved_precise},
                str(exc),
            )
            state = self.recorder.create_op_record(
                op_id=oid,
                user_id=uid,
                user_role=user_role,
                team_id=team_id,
                action_key=action_key,
                action_label=label,
                ref_kind=ref_kind,
                ref_id=ref_id,
                billing_status='BILLED',
                op_status='running',
                channel_mode=channel_mode,
                hold_expires_at=expires_at,
            )
            return CreditHold(
                op_id=oid,
                op_state=state,
                user_id=uid,
                user_role=user_role,
                team_id=team_id,
                action_key=action_key,
                action_label=label,
                channel_mode=channel_mode,
                reserved_precise=reserved_precise,
                fail_open_bypassed=True,
                blnk_balance_id=acc.blnk_balance_id,
            )

        with self.CreditsSession() as db:
            db.add(
                CreditTxMirror(
                    id=new_id('txm'),
                    blnk_tx_id=tx.transaction_id,
                    idempotency_key=f'hold:{oid}',
                    user_id=uid,
                    user_role=user_role,
                    team_id=team_id,
                    entry_type='CONSUME_HOLD',
                    status='INFLIGHT',
                    action_key=action_key,
                    action_label=label,
                    channel_mode=channel_mode,
                    op_id=oid,
                    amount_precise=reserved_precise,
                    signed_delta_precise=0,
                    balance_after_precise=bal_p,
                    remark=f'{label} 预扣冻结',
                    created_at=utc_now_iso(),
                )
            )
            db.commit()

        state = self.recorder.create_op_record(
            op_id=oid,
            user_id=uid,
            user_role=user_role,
            team_id=team_id,
            action_key=action_key,
            action_label=label,
            ref_kind=ref_kind,
            ref_id=ref_id,
            billing_status='BILLED',
            op_status='running',
            channel_mode=channel_mode,
            blnk_tx_id=tx.transaction_id,
            hold_expires_at=expires_at,
        )
        return CreditHold(
            op_id=oid,
            op_state=state,
            user_id=uid,
            user_role=user_role,
            team_id=team_id,
            action_key=action_key,
            action_label=label,
            channel_mode=channel_mode,
            reserved_precise=reserved_precise,
            blnk_tx_id=tx.transaction_id,
            blnk_balance_id=acc.blnk_balance_id,
        )

    def settle_credits(
        self,
        hold: CreditHold,
        *,
        success: bool,
        actual_units: float | None = None,
        error_message: str = '',
        op_status: str | None = None,
    ) -> dict[str, Any]:
        """Commit (if succeeded) or release + record waived loss (if failed) a reserved hold."""
        if hold.settled:
            return {'op_id': hold.op_id, 'already_settled': True}
        hold.settled = True

        if hold.exempt or hold.reserved_precise <= 0:
            self.recorder.finalize_op(
                hold.op_id,
                billing_status='NON_BILLABLE',
                op_status=op_status or ('succeeded' if success else 'failed'),
                error_message=error_message,
            )
            return {'op_id': hold.op_id, 'billing_status': 'NON_BILLABLE', 'billed': 0.0, 'lost': 0.0}

        if hold.fail_open_bypassed or not hold.blnk_tx_id or not hold.blnk_balance_id:
            final_bs = 'BILLED' if success else 'FAILED_WAIVED'
            self.recorder.finalize_op(
                hold.op_id,
                billing_status=final_bs,
                op_status=op_status or ('succeeded' if success else 'failed'),
                billed_precise=hold.reserved_precise if success else 0,
                error_message=error_message,
            )
            return {'op_id': hold.op_id, 'billing_status': final_bs, 'fail_open': True}

        rule = self.get_rule_config()
        actual_precise = hold.reserved_precise
        if success and actual_units is not None:
            actual_precise = compute_effective_precise(
                rule,
                hold.action_key,
                channel_mode=hold.channel_mode,
                units=actual_units,
            )

        if success:
            try:
                target_bid = hold.blnk_balance_id
                try:
                    if actual_precise == hold.reserved_precise:
                        tx = self.blnk.commit_inflight(hold.blnk_tx_id)
                    elif actual_precise <= 0:
                        tx = self.blnk.void_inflight(hold.blnk_tx_id)
                    else:
                        self.blnk.void_inflight(hold.blnk_tx_id)
                        tx = self.blnk.transfer(
                            source=target_bid,
                            destination='@Revenue:Usage',
                            amount_precise=actual_precise,
                            reference=f'commit_adj:{hold.op_id}',
                            description=f'{hold.action_label} 实扣结算',
                            allow_overdraft=True,
                            meta_data={'user_id': hold.user_id, 'op_id': hold.op_id, 'action_key': hold.action_key},
                        )
                except BlnkError as exc:
                    if not _is_not_found_error(exc) or actual_precise <= 0:
                        raise
                    log.warning('commit_inflight 404 for op=%s tx=%s; falling back to direct debit', hold.op_id, hold.blnk_tx_id)
                    with self.CreditsSession() as db:
                        acc_row = db.get(UserBlnkAccount, hold.user_id)
                    if acc_row is not None:
                        target_bid = acc_row.blnk_balance_id
                    try:
                        tx = self.blnk.transfer(
                            source=target_bid,
                            destination='@Revenue:Usage',
                            amount_precise=actual_precise,
                            reference=f'commit_fallback:{hold.op_id}',
                            description=f'{hold.action_label} 实扣补记',
                            allow_overdraft=True,
                            meta_data={'user_id': hold.user_id, 'op_id': hold.op_id, 'action_key': hold.action_key},
                        )
                    except BlnkError as inner_exc:
                        if not _is_not_found_error(inner_exc) or acc_row is None:
                            raise
                        acc_row = self._recover_missing_balance(
                            user_id=hold.user_id,
                            user_role=hold.user_role,
                            team_id=hold.team_id,
                            acc=acc_row,
                        )
                        target_bid = acc_row.blnk_balance_id
                        tx = self.blnk.transfer(
                            source=target_bid,
                            destination='@Revenue:Usage',
                            amount_precise=actual_precise,
                            reference=f'commit_fallback:{hold.op_id}:r1',
                            description=f'{hold.action_label} 实扣补记',
                            allow_overdraft=True,
                            meta_data={'user_id': hold.user_id, 'op_id': hold.op_id, 'action_key': hold.action_key},
                        )
                bal_p, _ = self._sync_account_cache(hold.user_id, target_bid)
                with self.CreditsSession() as db:
                    mirror = db.scalar(select(CreditTxMirror).where(CreditTxMirror.op_id == hold.op_id))
                    if mirror:
                        mirror.entry_type = 'CONSUME_COMMIT' if actual_precise > 0 else 'HOLD_VOID_REFUND'
                        mirror.status = 'APPLIED' if actual_precise > 0 else 'VOID'
                        mirror.blnk_tx_id = tx.transaction_id
                        mirror.amount_precise = actual_precise
                        mirror.signed_delta_precise = -actual_precise
                        mirror.balance_after_precise = bal_p
                        mirror.remark = f'{hold.action_label} 实扣确认'
                        mirror.settled_at = utc_now_iso()
                        db.commit()
                self.recorder.finalize_op(
                    hold.op_id,
                    billing_status='BILLED' if actual_precise > 0 else 'NON_BILLABLE',
                    op_status=op_status or 'succeeded',
                    billed_precise=actual_precise,
                    blnk_tx_id=tx.transaction_id,
                    error_message=error_message,
                )
                return {'op_id': hold.op_id, 'billing_status': 'BILLED', 'billed': from_precise(actual_precise), 'lost': 0.0}
            except BlnkUnavailableError as exc:
                self._enqueue_compensation(
                    'commit_hold',
                    {'op_id': hold.op_id, 'blnk_tx_id': hold.blnk_tx_id, 'actual_precise': actual_precise, 'user_id': hold.user_id},
                    str(exc),
                )
                self.recorder.finalize_op(
                    hold.op_id,
                    billing_status='BILLED',
                    op_status=op_status or 'succeeded',
                    billed_precise=actual_precise,
                    error_message=error_message,
                )
                return {'op_id': hold.op_id, 'billing_status': 'BILLED', 'fail_open': True}
            except BlnkError as exc:
                log.warning('commit_inflight non-transient error for op=%s: %s', hold.op_id, exc)
                self.recorder.finalize_op(
                    hold.op_id,
                    billing_status='BILLED' if actual_precise > 0 else 'NON_BILLABLE',
                    op_status=op_status or 'succeeded',
                    billed_precise=actual_precise,
                    error_message=error_message,
                )
                return {'op_id': hold.op_id, 'billing_status': 'BILLED', 'billed': from_precise(actual_precise), 'lost': 0.0}

        # Failure path: void hold & check whether external resources were actually touched
        has_usage = self.recorder.has_external_usage(hold.op_id)
        lost_precise = hold.reserved_precise if has_usage else 0
        try:
            void_tx = self.blnk.void_inflight(hold.blnk_tx_id)
            if lost_precise > 0:
                self.blnk.transfer(
                    source='@Loss:Origin',
                    destination='@Loss:FailedWaived',
                    amount_precise=lost_precise,
                    reference=f'loss:{hold.op_id}',
                    description=f'{hold.action_label} 失败免扣损费',
                    allow_overdraft=True,
                    meta_data={'user_id': hold.user_id, 'op_id': hold.op_id, 'action_key': hold.action_key},
                )
            bal_p, _ = self._sync_account_cache(hold.user_id, hold.blnk_balance_id)
            with self.CreditsSession() as db:
                mirror = db.scalar(select(CreditTxMirror).where(CreditTxMirror.op_id == hold.op_id))
                if mirror:
                    mirror.entry_type = 'HOLD_VOID_REFUND'
                    mirror.status = 'VOID'
                    mirror.blnk_tx_id = void_tx.transaction_id
                    mirror.signed_delta_precise = 0
                    mirror.balance_after_precise = bal_p
                    mirror.lost_credits_precise = lost_precise
                    mirror.remark = f'{hold.action_label} 执行失败释放预扣' + ('（含失败损耗）' if lost_precise > 0 else '（未调外部接口）')
                    mirror.settled_at = utc_now_iso()
                    db.commit()
        except BlnkUnavailableError as exc:
            self._enqueue_compensation(
                'void_hold',
                {'op_id': hold.op_id, 'blnk_tx_id': hold.blnk_tx_id, 'lost_precise': lost_precise, 'user_id': hold.user_id},
                str(exc),
            )
        except BlnkError as exc:
            log.warning('void_inflight non-transient error for op=%s: %s', hold.op_id, exc)

        self.recorder.finalize_op(
            hold.op_id,
            billing_status='FAILED_WAIVED',
            op_status=op_status or 'failed',
            billed_precise=0,
            lost_precise=lost_precise,
            error_message=error_message,
        )
        return {
            'op_id': hold.op_id,
            'billing_status': 'FAILED_WAIVED',
            'billed': 0.0,
            'lost': from_precise(lost_precise),
            'has_external_usage': has_usage,
        }

    @contextmanager
    def billed_op(
        self,
        *,
        user_id: str,
        user_role: str = 'member',
        team_id: str | None = None,
        action_key: str,
        ref_kind: str = '',
        ref_id: str = '',
        channel_mode: str = 'platform_official',
        units: float = 1.0,
    ):
        hold = self.reserve_credits(
            user_id=user_id,
            user_role=user_role,
            team_id=team_id,
            action_key=action_key,
            ref_kind=ref_kind,
            ref_id=ref_id,
            channel_mode=channel_mode,
            units=units,
        )
        actual_box: dict[str, Any] = {'units': None}
        try:
            with self.recorder.use_op(hold.op_state):
                yield hold, actual_box
        except Exception as exc:
            self.settle_credits(hold, success=False, error_message=str(exc))
            raise
        else:
            self.settle_credits(hold, success=True, actual_units=actual_box.get('units'))

    @contextmanager
    def non_billable_op(
        self,
        *,
        user_id: str = 'system',
        user_role: str = 'member',
        team_id: str | None = None,
        action_key: str,
        action_label: str = '',
        ref_kind: str = '',
        ref_id: str = '',
        channel_mode: str = 'platform_official',
    ):
        state = self.recorder.create_op_record(
            user_id=user_id,
            user_role=user_role,
            team_id=team_id,
            action_key=action_key,
            action_label=action_label,
            ref_kind=ref_kind,
            ref_id=ref_id,
            billing_status='NON_BILLABLE',
            op_status='running',
            channel_mode=channel_mode,
        )
        try:
            with self.recorder.use_op(state):
                yield state
        except Exception as exc:
            self.recorder.finalize_op(state.op_id, billing_status='NON_BILLABLE', op_status='failed', error_message=str(exc))
            raise
        else:
            self.recorder.finalize_op(state.op_id, billing_status='NON_BILLABLE', op_status='succeeded')

    def admin_reset_credits(
        self,
        *,
        user_id: str,
        user_role: str,
        team_id: str | None,
        target_credits: float,
        operator_id: str,
        remark: str = '',
    ) -> dict[str, Any]:
        uid = str(user_id)
        if user_role == 'admin':
            raise HTTPException(400, '管理员账号免积分扣费，无需重置积分')
        target_p = max(0, to_precise(target_credits))
        acc = self.ensure_user_credit_account(user_id=uid, user_role=user_role, team_id=team_id, grant_initial=False)
        if acc is None:
            raise HTTPException(503, '积分账本服务暂不可用，无法执行重置')
        with self._user_lock(uid):
            try:
                bal = self.blnk.get_balance(acc.blnk_balance_id)
            except BlnkError as exc:
                if not _is_not_found_error(exc):
                    raise
                acc = self._recover_missing_balance(user_id=uid, user_role=user_role, team_id=team_id, acc=acc)
                bal = self.blnk.get_balance(acc.blnk_balance_id)
            diff = target_p - bal.balance_precise
            ref = f'admin_reset:{uid}:{new_id()}'
            tx_id = None
            if diff > 0:
                tx = self.blnk.transfer(
                    source='@Admin:Reset',
                    destination=acc.blnk_balance_id,
                    amount_precise=diff,
                    reference=ref,
                    description=remark or f'管理员重置积分至 {from_precise(target_p):g}',
                    allow_overdraft=True,
                    meta_data={'user_id': uid, 'operator_id': operator_id, 'entry_type': 'ADMIN_RESET'},
                )
                tx_id = tx.transaction_id
            elif diff < 0:
                tx = self.blnk.transfer(
                    source=acc.blnk_balance_id,
                    destination='@Admin:Reset',
                    amount_precise=abs(diff),
                    reference=ref,
                    description=remark or f'管理员重置积分至 {from_precise(target_p):g}',
                    allow_overdraft=True,
                    meta_data={'user_id': uid, 'operator_id': operator_id, 'entry_type': 'ADMIN_RESET'},
                )
                tx_id = tx.transaction_id

            bal_p, inf_p = self._sync_account_cache(uid, acc.blnk_balance_id)
            with self.CreditsSession() as db:
                acc_row = db.get(UserBlnkAccount, uid)
                if acc_row and not acc_row.initialized_at:
                    acc_row.initialized_at = utc_now_iso()
                db.add(
                    CreditTxMirror(
                        id=new_id('txm'),
                        blnk_tx_id=tx_id,
                        idempotency_key=ref,
                        user_id=uid,
                        user_role=user_role,
                        team_id=team_id,
                        entry_type='ADMIN_RESET',
                        status='APPLIED',
                        action_key='admin_reset',
                        action_label='管理员重置',
                        amount_precise=abs(diff),
                        signed_delta_precise=diff,
                        balance_after_precise=bal_p,
                        operator_id=operator_id,
                        remark=remark or f'重置至 {from_precise(target_p):g}',
                        created_at=utc_now_iso(),
                        settled_at=utc_now_iso(),
                    )
                )
                db.commit()
            return {
                'user_id': uid,
                'balance': from_precise(bal_p),
                'inflight': from_precise(inf_p),
                'available': from_precise(bal_p - inf_p),
                'delta': from_precise(diff),
            }

    def admin_adjust_credits(
        self,
        *,
        user_id: str,
        user_role: str,
        team_id: str | None,
        amount: float,
        mode: str,  # recharge | grant | deduct
        operator_id: str,
        remark: str = '',
    ) -> dict[str, Any]:
        uid = str(user_id)
        if user_role == 'admin':
            raise HTTPException(400, '管理员账号免积分扣费，无需调整积分')
        amt_p = to_precise(abs(float(amount)))
        if amt_p <= 0:
            raise HTTPException(400, '调整积分必须大于 0')
        acc = self.ensure_user_credit_account(user_id=uid, user_role=user_role, team_id=team_id, grant_initial=True)
        if acc is None:
            raise HTTPException(503, '积分账本服务暂不可用，无法执行调整')

        ref = f'admin_{mode}:{uid}:{new_id()}'
        with self._user_lock(uid):
            def _do_adjust(balance_id: str):
                if mode == 'deduct':
                    return (
                        self.blnk.transfer(
                            source=balance_id,
                            destination='@Admin:Adjust',
                            amount_precise=amt_p,
                            reference=ref,
                            description=remark or f'管理员扣减 {from_precise(amt_p):g} 积分',
                            allow_overdraft=True,
                            meta_data={'user_id': uid, 'operator_id': operator_id, 'entry_type': 'ADMIN_ADJUST'},
                        ),
                        'ADMIN_ADJUST',
                        '管理员扣减',
                        -amt_p,
                    )
                if mode == 'grant':
                    return (
                        self.blnk.transfer(
                            source='@Admin:Grant',
                            destination=balance_id,
                            amount_precise=amt_p,
                            reference=ref,
                            description=remark or f'管理员赠送 {from_precise(amt_p):g} 积分',
                            allow_overdraft=True,
                            meta_data={'user_id': uid, 'operator_id': operator_id, 'entry_type': 'ADMIN_GRANT'},
                        ),
                        'ADMIN_GRANT',
                        '管理员赠送',
                        amt_p,
                    )
                return (
                    self.blnk.transfer(
                        source='@Admin:Recharge',
                        destination=balance_id,
                        amount_precise=amt_p,
                        reference=ref,
                        description=remark or f'管理员充值 {from_precise(amt_p):g} 积分',
                        allow_overdraft=True,
                        meta_data={'user_id': uid, 'operator_id': operator_id, 'entry_type': 'ADMIN_RECHARGE'},
                    ),
                    'ADMIN_RECHARGE',
                    '管理员充值',
                    amt_p,
                )

            try:
                tx, entry_type, label, signed = _do_adjust(acc.blnk_balance_id)
            except BlnkError as exc:
                if not _is_not_found_error(exc):
                    raise
                acc = self._recover_missing_balance(user_id=uid, user_role=user_role, team_id=team_id, acc=acc)
                tx, entry_type, label, signed = _do_adjust(acc.blnk_balance_id)

            bal_p, inf_p = self._sync_account_cache(uid, acc.blnk_balance_id)
            with self.CreditsSession() as db:
                db.add(
                    CreditTxMirror(
                        id=new_id('txm'),
                        blnk_tx_id=tx.transaction_id,
                        idempotency_key=ref,
                        user_id=uid,
                        user_role=user_role,
                        team_id=team_id,
                        entry_type=entry_type,
                        status='APPLIED',
                        action_key=f'admin_{mode}',
                        action_label=label,
                        amount_precise=amt_p,
                        signed_delta_precise=signed,
                        balance_after_precise=bal_p,
                        operator_id=operator_id,
                        remark=remark or label,
                        created_at=utc_now_iso(),
                        settled_at=utc_now_iso(),
                    )
                )
                db.commit()
            return {
                'user_id': uid,
                'balance': from_precise(bal_p),
                'inflight': from_precise(inf_p),
                'available': from_precise(bal_p - inf_p),
                'delta': from_precise(signed),
            }

    def sweep_expired_holds(self) -> int:
        now_iso = utc_now_iso()
        swept = 0
        with self.CreditsSession() as db:
            expired_ops = list(
                db.scalars(
                    select(ExternalOpRecord).where(
                        ExternalOpRecord.op_status == 'running',
                        ExternalOpRecord.hold_expires_at.is_not(None),
                        ExternalOpRecord.hold_expires_at < now_iso,
                    )
                ).all()
            )
        for op in expired_ops:
            hold = CreditHold(
                op_id=op.id,
                op_state=OpContextState(op_id=op.id, user_id=op.user_id, user_role=op.user_role, team_id=op.team_id, action_key=op.action_key, action_label=op.action_label),
                user_id=op.user_id,
                user_role=op.user_role,
                team_id=op.team_id,
                action_key=op.action_key,
                action_label=op.action_label,
                channel_mode=op.channel_mode,
                reserved_precise=0,
                blnk_tx_id=op.blnk_tx_id,
            )
            with self.CreditsSession() as db:
                acc = db.get(UserBlnkAccount, op.user_id)
                mirror = db.scalar(select(CreditTxMirror).where(CreditTxMirror.op_id == op.id))
                if acc:
                    hold.blnk_balance_id = acc.blnk_balance_id
                if mirror and mirror.status == 'INFLIGHT':
                    hold.reserved_precise = int(mirror.amount_precise or 0)
            self.settle_credits(hold, success=False, op_status='failed', error_message='任务超时自动释放预扣冻结')
            swept += 1
        return swept

    def retry_compensations(self) -> int:
        resolved = 0
        with self.CreditsSession() as db:
            pending = list(
                db.scalars(select(CreditsCompensation).where(CreditsCompensation.status == 'pending').limit(50)).all()
            )
        for item in pending:
            payload = dict(item.payload_json or {})
            try:
                if item.kind == 'init_account':
                    res = self.ensure_user_credit_account(
                        user_id=payload['user_id'],
                        user_role=payload.get('user_role', 'member'),
                        team_id=payload.get('team_id'),
                        grant_initial=bool(payload.get('grant_initial', True)),
                    )
                    if res is None:
                        continue
                elif item.kind == 'void_hold' and payload.get('blnk_tx_id'):
                    self.blnk.void_inflight(payload['blnk_tx_id'])
                    lost_p = int(payload.get('lost_precise') or 0)
                    if lost_p > 0:
                        self.blnk.transfer(
                            source='@Loss:Origin',
                            destination='@Loss:FailedWaived',
                            amount_precise=lost_p,
                            reference=f'loss_comp:{item.id}',
                            description='失败免扣损费补偿入账',
                            allow_overdraft=True,
                        )
                elif item.kind == 'commit_hold' and payload.get('blnk_tx_id'):
                    self.blnk.commit_inflight(payload['blnk_tx_id'])
                with self.CreditsSession() as db:
                    row = db.get(CreditsCompensation, item.id)
                    if row:
                        row.status = 'resolved'
                        row.resolved_at = utc_now_iso()
                        db.commit()
                resolved += 1
            except BlnkUnavailableError:
                break
            except Exception as exc:
                with self.CreditsSession() as db:
                    row = db.get(CreditsCompensation, item.id)
                    if row:
                        row.error_message = str(exc)[:500]
                        db.commit()
        return resolved

    def hold_from_op_id(self, op_id: str | None) -> CreditHold | None:
        if not op_id:
            return None
        with self.CreditsSession() as db:
            op = db.get(ExternalOpRecord, op_id)
            if not op:
                return None
            acc = db.get(UserBlnkAccount, op.user_id)
            mirror = db.scalar(select(CreditTxMirror).where(CreditTxMirror.op_id == op.id))
            if mirror and mirror.status in ('APPLIED', 'VOID'):
                return None
            reserved_p = int(mirror.amount_precise or 0) if mirror else 0
            state = self.recorder.bind_op_id(op.id) or OpContextState(
                op_id=op.id,
                user_id=op.user_id,
                user_role=op.user_role,
                team_id=op.team_id,
                action_key=op.action_key,
                action_label=op.action_label,
                ref_kind=op.ref_kind,
                ref_id=op.ref_id,
                channel_mode=op.channel_mode,
                has_external_usage=bool(op.has_external_usage),
            )
            return CreditHold(
                op_id=op.id,
                op_state=state,
                user_id=op.user_id,
                user_role=op.user_role,
                team_id=op.team_id,
                action_key=op.action_key,
                action_label=op.action_label,
                channel_mode=op.channel_mode,
                reserved_precise=reserved_p,
                exempt=(reserved_p <= 0 or op.billing_status == 'NON_BILLABLE'),
                fail_open_bypassed=(reserved_p > 0 and not op.blnk_tx_id),
                blnk_tx_id=op.blnk_tx_id,
                blnk_balance_id=acc.blnk_balance_id if acc else None,
            )

    def settle_by_op_id(
        self,
        op_id: str | None,
        *,
        success: bool,
        actual_units: float | None = None,
        error_message: str = '',
        op_status: str | None = None,
    ) -> dict[str, Any] | None:
        hold = self.hold_from_op_id(op_id)
        if hold is None:
            return None
        return self.settle_credits(
            hold,
            success=success,
            actual_units=actual_units,
            error_message=error_message,
            op_status=op_status,
        )
