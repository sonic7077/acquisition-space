"""Non-blocking external operation & sub-call recorder with Fail-Open aggregation."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import logging
import queue
import threading
from typing import Any

from sqlalchemy import select

from .cost_driver import CostDriverRegistry, default_cost_drivers
from .db import (
    ACTION_CATALOG_BY_KEY,
    NON_BILLABLE_LABELS,
    ExternalOpRecord,
    ExternalSubCall,
    ProviderFundingBatch,
    new_id,
    utc_now_iso,
)

log = logging.getLogger('acquisition.credits.recorder')


@dataclass
class OpContextState:
    op_id: str
    user_id: str
    user_role: str = 'member'
    team_id: str | None = None
    action_key: str = ''
    action_label: str = ''
    ref_kind: str = ''
    ref_id: str = ''
    channel_mode: str = 'platform_official'
    has_external_usage: bool = False
    sub_call_count: int = 0
    providers: list[str] = field(default_factory=list)
    sub_calls: list[dict[str, Any]] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)


_CURRENT_OP: ContextVar[OpContextState | None] = ContextVar('acquisition_credits_op', default=None)


def get_current_op() -> OpContextState | None:
    return _CURRENT_OP.get()


def merge_usage_summary(sub_calls: list[dict[str, Any]]) -> dict[str, Any]:
    input_tokens = 0
    output_tokens = 0
    cache_read_tokens = 0
    cache_write_tokens = 0
    images = 0
    chars = 0
    seconds = 0.0
    calls = 0
    by_provider: dict[str, dict[str, Any]] = {}

    for item in sub_calls:
        prov = str(item.get('provider') or 'unknown')
        ut = str(item.get('unit_type') or 'calls')
        units = float(item.get('units') or 0.0)
        itok = int(item.get('input_tokens') or 0)
        otok = int(item.get('output_tokens') or 0)
        crtok = int(item.get('cache_read_tokens') or 0)
        cwtok = int(item.get('cache_write_tokens') or 0)

        input_tokens += itok
        output_tokens += otok
        cache_read_tokens += crtok
        cache_write_tokens += cwtok
        calls += 1
        if ut == 'images':
            images += int(round(units))
        elif ut == 'chars':
            chars += int(round(units))
        elif ut == 'seconds':
            seconds += units

        slot = by_provider.setdefault(
            prov,
            {'calls': 0, 'input_tokens': 0, 'output_tokens': 0, 'images': 0, 'chars': 0, 'seconds': 0.0, 'units': 0.0},
        )
        slot['calls'] += 1
        slot['input_tokens'] += itok
        slot['output_tokens'] += otok
        slot['units'] = round(slot['units'] + units, 4)
        if ut == 'images':
            slot['images'] += int(round(units))
        elif ut == 'chars':
            slot['chars'] += int(round(units))
        elif ut == 'seconds':
            slot['seconds'] = round(slot['seconds'] + units, 2)

    return {
        'calls': calls,
        'input_tokens': input_tokens,
        'output_tokens': output_tokens,
        'total_tokens': input_tokens + output_tokens,
        'cache_read_tokens': cache_read_tokens,
        'cache_write_tokens': cache_write_tokens,
        'images': images,
        'chars': chars,
        'seconds': round(seconds, 2),
        'by_provider': by_provider,
    }


def _resolve_label(action_key: str, explicit_label: str = '') -> str:
    if explicit_label:
        return explicit_label
    if action_key in ACTION_CATALOG_BY_KEY:
        return str(ACTION_CATALOG_BY_KEY[action_key]['label'])
    if action_key in NON_BILLABLE_LABELS:
        return NON_BILLABLE_LABELS[action_key]
    return action_key or '未命名外部调用'


class CreditsRecorder:
    """Thread-safe bounded-queue recorder writing ExternalOpRecord & ExternalSubCall to SQLite WAL."""

    def __init__(
        self,
        session_factory,
        cost_drivers: CostDriverRegistry | None = None,
        *,
        max_queue_size: int = 4096,
        async_writer: bool = True,
    ) -> None:
        self.Session = session_factory
        self.cost_drivers = cost_drivers or default_cost_drivers
        self._active_lock = threading.RLock()
        self._active_ops: dict[str, OpContextState] = {}
        self._queue: queue.Queue[dict[str, Any] | None] = queue.Queue(maxsize=max_queue_size)
        self._async_writer = async_writer
        self._stop_event = threading.Event()
        self._writer_thread: threading.Thread | None = None
        if self._async_writer:
            self._writer_thread = threading.Thread(
                target=self._writer_loop,
                name='credits-subcall-writer',
                daemon=True,
            )
            self._writer_thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        self.flush(timeout=timeout)
        self._stop_event.set()
        if self._writer_thread and self._writer_thread.is_alive():
            try:
                self._queue.put_nowait(None)
            except queue.Full:
                pass
            self._writer_thread.join(timeout=timeout)

    def flush(self, timeout: float = 2.0) -> None:
        if not self._async_writer:
            return
        deadline = datetime.now(timezone.utc) + timedelta(seconds=timeout)
        while (not self._queue.empty() or self._queue.unfinished_tasks > 0) and datetime.now(timezone.utc) < deadline:
            threading.Event().wait(0.01)

    def _writer_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                first = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if first is None:
                self._queue.task_done()
                break
            batch = [first]
            for _ in range(63):
                try:
                    nxt = self._queue.get_nowait()
                except queue.Empty:
                    break
                if nxt is None:
                    self._queue.task_done()
                    self._stop_event.set()
                    break
                batch.append(nxt)
            try:
                self._write_batch(batch)
            except Exception as exc:
                log.warning('credits recorder batch write failed (fail-open): %s', exc)
            finally:
                for _ in batch:
                    try:
                        self._queue.task_done()
                    except ValueError:
                        pass

    def _write_batch(self, batch: list[dict[str, Any]]) -> None:
        with self.Session() as db:
            for item in batch:
                kind = item.get('kind')
                if kind == 'sub_call':
                    payload = item['data']
                    op = db.get(ExternalOpRecord, payload['op_id'])
                    if not op and item.get('auto_op'):
                        aop = item['auto_op']
                        op = ExternalOpRecord(
                            id=aop['id'],
                            user_id=aop['user_id'],
                            user_role=aop['user_role'],
                            team_id=aop['team_id'],
                            action_key=aop['action_key'],
                            action_label=aop['action_label'],
                            ref_kind=aop['ref_kind'],
                            ref_id=aop['ref_id'],
                            has_external_usage=True,
                            billing_status='NON_BILLABLE',
                            op_status='succeeded',
                            channel_mode=aop['channel_mode'],
                            started_at=aop['started_at'],
                            finished_at=aop['started_at'],
                        )
                        db.add(op)
                    sc = ExternalSubCall(**payload)
                    db.add(sc)
                    if op:
                        op.has_external_usage = True
                        op.sub_call_count = int(op.sub_call_count or 0) + 1
                        provs = list(op.providers_json or [])
                        if payload['provider'] and payload['provider'] not in provs:
                            provs.append(payload['provider'])
                        op.providers_json = provs
            db.commit()

    def register_active_op(self, state: OpContextState) -> None:
        with self._active_lock:
            self._active_ops[state.op_id] = state

    def get_active_op(self, op_id: str) -> OpContextState | None:
        with self._active_lock:
            return self._active_ops.get(op_id)

    def create_op_record(
        self,
        *,
        op_id: str | None = None,
        user_id: str,
        user_role: str = 'member',
        team_id: str | None = None,
        action_key: str,
        action_label: str = '',
        ref_kind: str = '',
        ref_id: str = '',
        billing_status: str = 'NON_BILLABLE',
        op_status: str = 'running',
        channel_mode: str = 'platform_official',
        blnk_tx_id: str | None = None,
        hold_expires_at: str | None = None,
    ) -> OpContextState:
        oid = op_id or new_id('op')
        label = _resolve_label(action_key, action_label)
        state = OpContextState(
            op_id=oid,
            user_id=str(user_id or 'system'),
            user_role=str(user_role or 'member'),
            team_id=team_id,
            action_key=action_key,
            action_label=label,
            ref_kind=ref_kind,
            ref_id=str(ref_id or ''),
            channel_mode=channel_mode,
        )
        self.register_active_op(state)
        try:
            with self.Session() as db:
                row = ExternalOpRecord(
                    id=oid,
                    user_id=state.user_id,
                    user_role=state.user_role,
                    team_id=state.team_id,
                    action_key=action_key,
                    action_label=label,
                    ref_kind=ref_kind,
                    ref_id=state.ref_id,
                    has_external_usage=False,
                    billing_status=billing_status,
                    op_status=op_status,
                    channel_mode=channel_mode,
                    blnk_tx_id=blnk_tx_id,
                    hold_expires_at=hold_expires_at,
                    started_at=utc_now_iso(),
                )
                db.add(row)
                db.commit()
        except Exception as exc:
            log.warning('create_op_record failed (fail-open): %s', exc)
        return state

    @contextmanager
    def use_op(self, state: OpContextState | None):
        if state is None:
            yield None
            return
        token = _CURRENT_OP.set(state)
        try:
            yield state
        finally:
            _CURRENT_OP.reset(token)

    def bind_op_id(self, op_id: str | None) -> OpContextState | None:
        if not op_id:
            return None
        state = self.get_active_op(op_id)
        if state is not None:
            return state
        try:
            with self.Session() as db:
                row = db.get(ExternalOpRecord, op_id)
                if row:
                    state = OpContextState(
                        op_id=row.id,
                        user_id=row.user_id,
                        user_role=row.user_role,
                        team_id=row.team_id,
                        action_key=row.action_key,
                        action_label=row.action_label,
                        ref_kind=row.ref_kind,
                        ref_id=row.ref_id,
                        channel_mode=row.channel_mode,
                        has_external_usage=bool(row.has_external_usage),
                        sub_call_count=int(row.sub_call_count or 0),
                        providers=list(row.providers_json or []),
                    )
                    self.register_active_op(state)
                    return state
        except Exception as exc:
            log.warning('bind_op_id lookup failed (fail-open): %s', exc)
        return None

    def record_sub_call(
        self,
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
    ) -> str | None:
        """Record a sub-call into the current op context (or auto-create a NON_BILLABLE op if none)."""
        ctx = (self.bind_op_id(op_id) if op_id else None) or get_current_op()
        auto_op = None
        if ctx is None:
            oid = new_id('op')
            now = utc_now_iso()
            label = _resolve_label(action_key, action_label)
            auto_op = {
                'id': oid,
                'user_id': str(user_id or 'system'),
                'user_role': str(user_role or 'member'),
                'team_id': team_id,
                'action_key': action_key,
                'action_label': label,
                'ref_kind': ref_kind or provider,
                'ref_id': str(ref_id or ''),
                'channel_mode': 'personal_credential' if credential_scope == 'personal' else 'platform_official',
                'started_at': now,
            }
        else:
            oid = ctx.op_id
            with ctx.lock:
                ctx.has_external_usage = True
                ctx.sub_call_count += 1
                if provider and provider not in ctx.providers:
                    ctx.providers.append(provider)
                ctx.sub_calls.append(
                    {
                        'provider': provider,
                        'endpoint': endpoint,
                        'model': model,
                        'credential_scope': credential_scope,
                        'input_tokens': int(input_tokens or 0),
                        'output_tokens': int(output_tokens or 0),
                        'cache_read_tokens': int(cache_read_tokens or 0),
                        'cache_write_tokens': int(cache_write_tokens or 0),
                        'units': float(units or 0.0),
                        'unit_type': unit_type,
                    }
                )

        sc_id = new_id('sc')
        payload = {
            'id': sc_id,
            'op_id': oid,
            'provider': provider,
            'endpoint': endpoint[:240],
            'model': (model or '')[:120],
            'credential_scope': credential_scope,
            'request_id': (request_id or '')[:120],
            'input_tokens': int(input_tokens or 0),
            'output_tokens': int(output_tokens or 0),
            'cache_read_tokens': int(cache_read_tokens or 0),
            'cache_write_tokens': int(cache_write_tokens or 0),
            'units': float(units or 0.0),
            'unit_type': unit_type,
            'http_status': int(http_status or 0),
            'duration_ms': int(duration_ms or 0),
            'created_at': utc_now_iso(),
        }
        item = {'kind': 'sub_call', 'data': payload, 'auto_op': auto_op}
        try:
            if self._async_writer:
                self._queue.put_nowait(item)
            else:
                self._write_batch([item])
        except queue.Full:
            log.warning('credits sub_call queue full; falling back to direct fail-open drop for op=%s', oid)
        except Exception as exc:
            log.warning('record_sub_call failed (fail-open): %s', exc)
        return sc_id

    def has_external_usage(self, op_id: str) -> bool:
        state = self.get_active_op(op_id)
        if state is not None and state.has_external_usage:
            return True
        self.flush(timeout=1.0)
        try:
            with self.Session() as db:
                row = db.get(ExternalOpRecord, op_id)
                if row and row.has_external_usage:
                    return True
                cnt = db.scalar(select(ExternalSubCall.id).where(ExternalSubCall.op_id == op_id).limit(1))
                return bool(cnt)
        except Exception as exc:
            log.warning('has_external_usage query failed (fail-open): %s', exc)
            return False

    def finalize_op(
        self,
        op_id: str,
        *,
        billing_status: str,
        op_status: str,
        billed_precise: int = 0,
        lost_precise: int = 0,
        blnk_tx_id: str | None = None,
        error_message: str | None = None,
    ) -> None:
        self.flush(timeout=1.5)
        state = None
        with self._active_lock:
            state = self._active_ops.pop(op_id, None)
        try:
            with self.Session() as db:
                row = db.get(ExternalOpRecord, op_id)
                if not row:
                    return
                sub_rows = list(db.scalars(select(ExternalSubCall).where(ExternalSubCall.op_id == op_id)).all())
                sub_dicts = [
                    {
                        'provider': s.provider,
                        'endpoint': s.endpoint,
                        'model': s.model,
                        'credential_scope': s.credential_scope,
                        'input_tokens': s.input_tokens,
                        'output_tokens': s.output_tokens,
                        'cache_read_tokens': s.cache_read_tokens,
                        'cache_write_tokens': s.cache_write_tokens,
                        'units': s.units,
                        'unit_type': s.unit_type,
                    }
                    for s in sub_rows
                ]
                if state and len(state.sub_calls) > len(sub_dicts):
                    sub_dicts = state.sub_calls
                provs = sorted({str(s.get('provider') or '') for s in sub_dicts if s.get('provider')})
                batches = [
                    {
                        'provider': b.provider,
                        'effective_cny_per_unit': b.effective_cny_per_unit,
                        'billing_mode': b.billing_mode,
                        'purchase_date': b.purchase_date,
                    }
                    for b in db.scalars(select(ProviderFundingBatch)).all()
                ]
                costs = self.cost_drivers.estimate_operation(sub_dicts, batches)

                row.has_external_usage = bool(sub_dicts) or (state.has_external_usage if state else False) or bool(row.has_external_usage)
                row.billing_status = billing_status
                row.op_status = op_status
                row.billed_precise = int(billed_precise or 0)
                row.lost_precise = int(lost_precise or 0)
                if blnk_tx_id:
                    row.blnk_tx_id = blnk_tx_id
                row.sub_call_count = max(len(sub_rows), len(sub_dicts))
                row.providers_json = provs
                row.usage_summary_json = merge_usage_summary(sub_dicts)
                row.ai_cost_cny = costs['ai_cost_cny']
                row.external_cost_cny = costs['external_cost_cny']
                row.total_cost_cny = costs['total_cost_cny']
                if error_message:
                    row.error_message = error_message[:1000]
                row.finished_at = utc_now_iso()
                db.commit()
        except Exception as exc:
            log.warning('finalize_op failed (fail-open) for %s: %s', op_id, exc)
