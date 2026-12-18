"""Blnk REST API client and thread-safe in-memory Blnk simulator for tests."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import threading
from typing import Any
from uuid import uuid4

import httpx

from .db import CREDITS_CURRENCY, CREDITS_PRECISION, LEDGER_NAME, from_precise, to_precise


class BlnkError(RuntimeError):
    """Base error raised for Blnk communication or ledger failures."""

    def __init__(self, message: str, *, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


class BlnkUnavailableError(BlnkError):
    """Raised when Blnk is unreachable, times out, or returns a 5xx error."""


class InsufficientCreditsError(BlnkError):
    """Raised when user available balance cannot cover the requested hold or debit."""


@dataclass(frozen=True)
class BlnkBalance:
    balance_id: str
    ledger_id: str
    balance_precise: int
    inflight_debit_precise: int
    credit_balance_precise: int
    debit_balance_precise: int

    @property
    def available_precise(self) -> int:
        return int(self.balance_precise) - int(self.inflight_debit_precise)


@dataclass(frozen=True)
class BlnkTransaction:
    transaction_id: str
    status: str
    reference: str
    source: str
    destination: str
    amount_precise: int
    parent_transaction: str | None = None


def _iso_expiry(minutes: int) -> str:
    dt = datetime.now(timezone.utc) + timedelta(minutes=max(1, int(minutes)))
    return dt.strftime('%Y-%m-%dT%H:%M:%SZ')


def _is_internal_account(account: str) -> bool:
    return str(account or '').startswith('@')


class BlnkClient:
    """Synchronous HTTP client for Blnk Ledger API (with X-Blnk-Key auth and skip_queue)."""

    def __init__(
        self,
        base_url: str,
        secret_key: str = '',
        *,
        timeout_seconds: float = 3.0,
    ) -> None:
        self.base_url = base_url.rstrip('/')
        self.secret_key = (secret_key or '').strip()
        self.timeout_seconds = timeout_seconds
        headers: dict[str, str] = {'Content-Type': 'application/json'}
        if self.secret_key:
            headers['X-Blnk-Key'] = self.secret_key
        self._client = httpx.Client(
            base_url=self.base_url,
            headers=headers,
            timeout=httpx.Timeout(timeout_seconds, connect=min(2.0, timeout_seconds)),
            trust_env=False,
        )

    def close(self) -> None:
        self._client.close()

    def _request(self, method: str, path: str, json_body: dict[str, Any] | None = None) -> Any:
        try:
            resp = self._client.request(method, path, json=json_body)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise BlnkUnavailableError(f'Blnk transport error on {method} {path}: {exc}') from exc

        if resp.status_code >= 500:
            raise BlnkUnavailableError(
                f'Blnk 5xx ({resp.status_code}) on {method} {path}: {resp.text[:300]}',
                status_code=resp.status_code,
            )
        if resp.status_code >= 400:
            text = resp.text[:500]
            lowered = text.lower()
            if 'insufficient' in lowered:
                raise InsufficientCreditsError(f'Insufficient credits in Blnk: {text}', status_code=resp.status_code)
            raise BlnkError(f'Blnk error {resp.status_code} on {method} {path}: {text}', status_code=resp.status_code)
        if not resp.text:
            return {}
        return resp.json()

    def health(self) -> dict[str, Any]:
        try:
            resp = self._client.get('/health')
            resp.raise_for_status()
            return resp.json()
        except Exception as exc:
            raise BlnkUnavailableError(f'Blnk health check failed: {exc}') from exc

    def ensure_ledger(self, name: str = LEDGER_NAME, meta_data: dict[str, Any] | None = None) -> str:
        payload = self._request('GET', '/ledgers')
        rows = payload if isinstance(payload, list) else payload.get('data') or []
        for item in rows:
            if isinstance(item, dict) and item.get('name') == name and item.get('ledger_id'):
                return str(item['ledger_id'])
        created = self._request('POST', '/ledgers', {'name': name, 'meta_data': meta_data or {'app': 'acquisition-space'}})
        return str(created['ledger_id'])

    def create_balance(self, ledger_id: str, user_id: str, meta_data: dict[str, Any] | None = None) -> str:
        body = {
            'ledger_id': ledger_id,
            'currency': CREDITS_CURRENCY,
            'meta_data': {'user_id': user_id, **(meta_data or {})},
        }
        created = self._request('POST', '/balances', body)
        return str(created['balance_id'])

    def get_balance(self, balance_id: str) -> BlnkBalance:
        data = self._request('GET', f'/balances/{balance_id}')
        return BlnkBalance(
            balance_id=str(data.get('balance_id') or balance_id),
            ledger_id=str(data.get('ledger_id') or ''),
            balance_precise=int(data.get('balance') or 0),
            inflight_debit_precise=int(data.get('inflight_debit_balance') or 0),
            credit_balance_precise=int(data.get('credit_balance') or 0),
            debit_balance_precise=int(data.get('debit_balance') or 0),
        )

    def transfer(
        self,
        *,
        source: str,
        destination: str,
        amount_precise: int,
        reference: str,
        description: str,
        allow_overdraft: bool | None = None,
        meta_data: dict[str, Any] | None = None,
    ) -> BlnkTransaction:
        if amount_precise <= 0:
            raise ValueError('amount_precise must be > 0')
        if allow_overdraft is None:
            allow_overdraft = _is_internal_account(source)
        body = {
            'amount': from_precise(amount_precise),
            'precision': CREDITS_PRECISION,
            'currency': CREDITS_CURRENCY,
            'reference': reference,
            'source': source,
            'destination': destination,
            'description': description,
            'allow_overdraft': bool(allow_overdraft),
            'skip_queue': True,
            'inflight': False,
            'meta_data': meta_data or {},
        }
        data = self._request('POST', '/transactions', body)
        return BlnkTransaction(
            transaction_id=str(data['transaction_id']),
            status=str(data.get('status') or 'APPLIED'),
            reference=str(data.get('reference') or reference),
            source=str(data.get('source') or source),
            destination=str(data.get('destination') or destination),
            amount_precise=int(data.get('precise_amount') or amount_precise),
            parent_transaction=data.get('parent_transaction'),
        )

    def create_inflight_hold(
        self,
        *,
        source: str,
        destination: str,
        amount_precise: int,
        reference: str,
        description: str,
        expiry_minutes: int = 30,
        meta_data: dict[str, Any] | None = None,
    ) -> BlnkTransaction:
        if amount_precise <= 0:
            raise ValueError('amount_precise must be > 0')
        body = {
            'amount': from_precise(amount_precise),
            'precision': CREDITS_PRECISION,
            'currency': CREDITS_CURRENCY,
            'reference': reference,
            'source': source,
            'destination': destination,
            'description': description,
            'allow_overdraft': _is_internal_account(source),
            'skip_queue': True,
            'inflight': True,
            'inflight_expiry_date': _iso_expiry(expiry_minutes),
            'meta_data': meta_data or {},
        }
        data = self._request('POST', '/transactions', body)
        return BlnkTransaction(
            transaction_id=str(data['transaction_id']),
            status=str(data.get('status') or 'INFLIGHT'),
            reference=str(data.get('reference') or reference),
            source=str(data.get('source') or source),
            destination=str(data.get('destination') or destination),
            amount_precise=int(data.get('precise_amount') or amount_precise),
            parent_transaction=data.get('parent_transaction'),
        )

    def commit_inflight(self, transaction_id: str) -> BlnkTransaction:
        data = self._request('PUT', f'/transactions/inflight/{transaction_id}', {'status': 'commit', 'skip_queue': True})
        return BlnkTransaction(
            transaction_id=str(data['transaction_id']),
            status=str(data.get('status') or 'APPLIED'),
            reference=str(data.get('reference') or ''),
            source=str(data.get('source') or ''),
            destination=str(data.get('destination') or ''),
            amount_precise=int(data.get('precise_amount') or 0),
            parent_transaction=data.get('parent_transaction') or transaction_id,
        )

    def void_inflight(self, transaction_id: str) -> BlnkTransaction:
        data = self._request('PUT', f'/transactions/inflight/{transaction_id}', {'status': 'void', 'skip_queue': True})
        return BlnkTransaction(
            transaction_id=str(data['transaction_id']),
            status=str(data.get('status') or 'VOID'),
            reference=str(data.get('reference') or ''),
            source=str(data.get('source') or ''),
            destination=str(data.get('destination') or ''),
            amount_precise=int(data.get('precise_amount') or 0),
            parent_transaction=data.get('parent_transaction') or transaction_id,
        )


class InMemoryBlnkClient:
    """Thread-safe in-memory Blnk engine matching Blnk precision=100 and inflight semantics."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._ledgers: dict[str, dict[str, Any]] = {}
        self._balances: dict[str, dict[str, Any]] = {}
        self._transactions: dict[str, dict[str, Any]] = {}
        self._references: set[str] = set()
        self.fail_next_reason: str | None = None

    def _maybe_fail(self) -> None:
        if self.fail_next_reason:
            msg = self.fail_next_reason
            raise BlnkUnavailableError(msg)

    def close(self) -> None:
        return None

    def health(self) -> dict[str, Any]:
        with self._lock:
            self._maybe_fail()
            return {'status': 'UP'}

    def ensure_ledger(self, name: str = LEDGER_NAME, meta_data: dict[str, Any] | None = None) -> str:
        with self._lock:
            self._maybe_fail()
            for lid, item in self._ledgers.items():
                if item['name'] == name:
                    return lid
            lid = f'ldg_{uuid4().hex[:16]}'
            self._ledgers[lid] = {'ledger_id': lid, 'name': name, 'meta_data': meta_data or {}}
            return lid

    def create_balance(self, ledger_id: str, user_id: str, meta_data: dict[str, Any] | None = None) -> str:
        with self._lock:
            self._maybe_fail()
            bid = f'bln_{uuid4().hex[:16]}'
            self._balances[bid] = {
                'balance_id': bid,
                'ledger_id': ledger_id,
                'balance': 0,
                'inflight_debit_balance': 0,
                'inflight_credit_balance': 0,
                'credit_balance': 0,
                'debit_balance': 0,
                'meta_data': {'user_id': user_id, **(meta_data or {})},
            }
            return bid

    def hydrate_ledger(self, ledger_id: str, name: str = LEDGER_NAME, meta_data: dict[str, Any] | None = None) -> None:
        if not ledger_id:
            return
        with self._lock:
            if ledger_id not in self._ledgers:
                self._ledgers[ledger_id] = {'ledger_id': ledger_id, 'name': name, 'meta_data': meta_data or {}}

    def hydrate_balance(
        self,
        *,
        ledger_id: str,
        balance_id: str,
        user_id: str,
        balance_precise: int,
        inflight_debit_precise: int = 0,
        meta_data: dict[str, Any] | None = None,
    ) -> None:
        if not balance_id:
            return
        with self._lock:
            if ledger_id:
                self.hydrate_ledger(ledger_id)
            if balance_id not in self._balances:
                bal = int(balance_precise or 0)
                self._balances[balance_id] = {
                    'balance_id': balance_id,
                    'ledger_id': ledger_id or 'default',
                    'balance': bal,
                    'inflight_debit_balance': max(0, int(inflight_debit_precise or 0)),
                    'inflight_credit_balance': 0,
                    'credit_balance': max(0, bal),
                    'debit_balance': max(0, -bal),
                    'meta_data': {'user_id': user_id, **(meta_data or {})},
                }

    def hydrate_reference(self, reference: str) -> None:
        if not reference:
            return
        with self._lock:
            self._references.add(reference)

    def hydrate_inflight_hold(
        self,
        *,
        transaction_id: str,
        reference: str,
        source: str,
        destination: str,
        amount_precise: int,
        description: str = '',
        meta_data: dict[str, Any] | None = None,
    ) -> None:
        if not transaction_id or int(amount_precise or 0) <= 0:
            return
        with self._lock:
            if transaction_id in self._transactions:
                return
            if not _is_internal_account(source) and source not in self._balances:
                return
            amt = int(amount_precise)
            src = self._get_acc(source)
            dst = self._get_acc(destination)
            src['inflight_debit_balance'] += amt
            dst['inflight_credit_balance'] += amt
            if reference:
                self._references.add(reference)
            self._transactions[transaction_id] = {
                'transaction_id': transaction_id,
                'status': 'INFLIGHT',
                'reference': reference,
                'source': source,
                'destination': destination,
                'amount_precise': amt,
                'description': description,
                'meta_data': meta_data or {},
            }

    def _ensure_system_balance(self, account: str) -> dict[str, Any]:
        if account not in self._balances:
            self._balances[account] = {
                'balance_id': account,
                'ledger_id': 'system',
                'balance': 0,
                'inflight_debit_balance': 0,
                'inflight_credit_balance': 0,
                'credit_balance': 0,
                'debit_balance': 0,
                'meta_data': {'system': True},
            }
        return self._balances[account]

    def _get_acc(self, account: str) -> dict[str, Any]:
        if _is_internal_account(account):
            return self._ensure_system_balance(account)
        if account not in self._balances:
            raise BlnkError(f'Balance not found: {account}', status_code=404)
        return self._balances[account]

    def get_balance(self, balance_id: str) -> BlnkBalance:
        with self._lock:
            self._maybe_fail()
            b = self._get_acc(balance_id)
            return BlnkBalance(
                balance_id=b['balance_id'],
                ledger_id=b['ledger_id'],
                balance_precise=b['balance'],
                inflight_debit_precise=b['inflight_debit_balance'],
                credit_balance_precise=b['credit_balance'],
                debit_balance_precise=b['debit_balance'],
            )

    def transfer(
        self,
        *,
        source: str,
        destination: str,
        amount_precise: int,
        reference: str,
        description: str,
        allow_overdraft: bool | None = None,
        meta_data: dict[str, Any] | None = None,
    ) -> BlnkTransaction:
        with self._lock:
            self._maybe_fail()
            if amount_precise <= 0:
                raise ValueError('amount_precise must be > 0')
            if reference in self._references:
                raise BlnkError(f'reference {reference} has already been used', status_code=400)
            src = self._get_acc(source)
            dst = self._get_acc(destination)
            if allow_overdraft is None:
                allow_overdraft = _is_internal_account(source)
            avail = src['balance'] - src['inflight_debit_balance']
            if not allow_overdraft and avail < amount_precise:
                raise InsufficientCreditsError(
                    f'insufficient funds on {source}: available={avail}, requested={amount_precise}',
                    status_code=400,
                )
            src['debit_balance'] += amount_precise
            src['balance'] -= amount_precise
            dst['credit_balance'] += amount_precise
            dst['balance'] += amount_precise
            tx_id = f'txn_{uuid4().hex[:16]}'
            self._references.add(reference)
            self._transactions[tx_id] = {
                'transaction_id': tx_id,
                'status': 'APPLIED',
                'reference': reference,
                'source': source,
                'destination': destination,
                'amount_precise': amount_precise,
                'description': description,
                'meta_data': meta_data or {},
            }
            return BlnkTransaction(
                transaction_id=tx_id,
                status='APPLIED',
                reference=reference,
                source=source,
                destination=destination,
                amount_precise=amount_precise,
            )

    def create_inflight_hold(
        self,
        *,
        source: str,
        destination: str,
        amount_precise: int,
        reference: str,
        description: str,
        expiry_minutes: int = 30,
        meta_data: dict[str, Any] | None = None,
    ) -> BlnkTransaction:
        with self._lock:
            self._maybe_fail()
            if amount_precise <= 0:
                raise ValueError('amount_precise must be > 0')
            if reference in self._references:
                raise BlnkError(f'reference {reference} has already been used', status_code=400)
            src = self._get_acc(source)
            dst = self._get_acc(destination)
            allow_overdraft = _is_internal_account(source)
            avail = src['balance'] - src['inflight_debit_balance']
            if not allow_overdraft and avail < amount_precise:
                raise InsufficientCreditsError(
                    f'insufficient funds on {source}: available={avail}, requested={amount_precise}',
                    status_code=400,
                )
            src['inflight_debit_balance'] += amount_precise
            dst['inflight_credit_balance'] += amount_precise
            tx_id = f'txn_{uuid4().hex[:16]}'
            self._references.add(reference)
            self._transactions[tx_id] = {
                'transaction_id': tx_id,
                'status': 'INFLIGHT',
                'reference': reference,
                'source': source,
                'destination': destination,
                'amount_precise': amount_precise,
                'description': description,
                'expiry_minutes': expiry_minutes,
                'meta_data': meta_data or {},
            }
            return BlnkTransaction(
                transaction_id=tx_id,
                status='INFLIGHT',
                reference=reference,
                source=source,
                destination=destination,
                amount_precise=amount_precise,
            )

    def commit_inflight(self, transaction_id: str) -> BlnkTransaction:
        with self._lock:
            self._maybe_fail()
            tx = self._transactions.get(transaction_id)
            if not tx:
                raise BlnkError(f'Transaction not found: {transaction_id}', status_code=404)
            if tx['status'] != 'INFLIGHT':
                raise BlnkError(f'Transaction {transaction_id} is {tx["status"]}, not INFLIGHT', status_code=400)
            amt = tx['amount_precise']
            src = self._get_acc(tx['source'])
            dst = self._get_acc(tx['destination'])
            src['inflight_debit_balance'] -= amt
            dst['inflight_credit_balance'] -= amt
            src['debit_balance'] += amt
            src['balance'] -= amt
            dst['credit_balance'] += amt
            dst['balance'] += amt
            tx['status'] = 'COMMITTED'
            child_id = f'txn_{uuid4().hex[:16]}'
            self._transactions[child_id] = {
                'transaction_id': child_id,
                'status': 'APPLIED',
                'reference': f'{tx["reference"]}_commit',
                'source': tx['source'],
                'destination': tx['destination'],
                'amount_precise': amt,
                'parent_transaction': transaction_id,
            }
            return BlnkTransaction(
                transaction_id=child_id,
                status='APPLIED',
                reference=f'{tx["reference"]}_commit',
                source=tx['source'],
                destination=tx['destination'],
                amount_precise=amt,
                parent_transaction=transaction_id,
            )

    def void_inflight(self, transaction_id: str) -> BlnkTransaction:
        with self._lock:
            self._maybe_fail()
            tx = self._transactions.get(transaction_id)
            if not tx:
                raise BlnkError(f'Transaction not found: {transaction_id}', status_code=404)
            if tx['status'] != 'INFLIGHT':
                raise BlnkError(f'Transaction {transaction_id} is {tx["status"]}, not INFLIGHT', status_code=400)
            amt = tx['amount_precise']
            src = self._get_acc(tx['source'])
            dst = self._get_acc(tx['destination'])
            src['inflight_debit_balance'] -= amt
            dst['inflight_credit_balance'] -= amt
            tx['status'] = 'VOID'
            child_id = f'txn_{uuid4().hex[:16]}'
            self._transactions[child_id] = {
                'transaction_id': child_id,
                'status': 'VOID',
                'reference': f'{tx["reference"]}_void',
                'source': tx['source'],
                'destination': tx['destination'],
                'amount_precise': amt,
                'parent_transaction': transaction_id,
            }
            return BlnkTransaction(
                transaction_id=child_id,
                status='VOID',
                reference=f'{tx["reference"]}_void',
                source=tx['source'],
                destination=tx['destination'],
                amount_precise=amt,
                parent_transaction=transaction_id,
            )


def sanitize_precise(val: int | float) -> int:
    return to_precise(from_precise(int(val)))
