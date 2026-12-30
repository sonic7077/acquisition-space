"""Blnk-backed credits system & unified external resource telemetry."""
from __future__ import annotations

import os
from pathlib import Path

from fastapi import FastAPI

from .ai_gateway import post_chat_completions, record_chat_response, record_provider_call, set_default_credits_service
from .blnk_client import (
    BlnkBalance,
    BlnkClient,
    BlnkError,
    BlnkTransaction,
    BlnkUnavailableError,
    InMemoryBlnkClient,
    InsufficientCreditsError,
)
from .cost_driver import CostDriver, CostDriverRegistry, CostEstimate, NullCostDriver, default_cost_drivers
from .db import (
    ACTION_CATALOG,
    ACTION_CATALOG_BY_KEY,
    CREDITS_CURRENCY,
    CREDITS_PRECISION,
    NON_BILLABLE_LABELS,
    CreditRuleConfig,
    CreditsCompensation,
    CreditTxMirror,
    ExternalOpRecord,
    ExternalSubCall,
    ProviderFundingBatch,
    ProviderReconcileSnapshot,
    UserBlnkAccount,
    credits_database,
    from_precise,
    to_precise,
)
from .gate import CreditHold, CreditInsufficientError, CreditsService, compute_effective_precise
from .recorder import CreditsRecorder, OpContextState, get_current_op
from .routes import register_credit_routes


def init_credits(
    app: FastAPI,
    folder: Path,
    main_session_factory,
    *,
    blnk_client: BlnkClient | InMemoryBlnkClient | None = None,
    async_writer: bool | None = None,
) -> CreditsService:
    if async_writer is None:
        async_writer = os.environ.get('ACQUISITION_TEST_SYNC_CREDITS') != '1'
    engine, CreditsSession = credits_database(Path(folder) / 'credits_meta.db')
    service = CreditsService(
        main_session_factory=main_session_factory,
        credits_session_factory=CreditsSession,
        blnk_client=blnk_client,
        async_writer=async_writer,
    )
    app.state.credits_engine = engine
    app.state.credits_Session = CreditsSession
    app.state.credits = service
    set_default_credits_service(service)
    return service


__all__ = [
    'ACTION_CATALOG',
    'ACTION_CATALOG_BY_KEY',
    'CREDITS_CURRENCY',
    'CREDITS_PRECISION',
    'NON_BILLABLE_LABELS',
    'BlnkBalance',
    'BlnkClient',
    'BlnkError',
    'BlnkTransaction',
    'BlnkUnavailableError',
    'CostDriver',
    'CostDriverRegistry',
    'CostEstimate',
    'CreditHold',
    'CreditInsufficientError',
    'CreditRuleConfig',
    'CreditsCompensation',
    'CreditsRecorder',
    'CreditsService',
    'CreditTxMirror',
    'ExternalOpRecord',
    'ExternalSubCall',
    'InMemoryBlnkClient',
    'InsufficientCreditsError',
    'NullCostDriver',
    'OpContextState',
    'ProviderFundingBatch',
    'ProviderReconcileSnapshot',
    'UserBlnkAccount',
    'compute_effective_precise',
    'credits_database',
    'default_cost_drivers',
    'from_precise',
    'get_current_op',
    'init_credits',
    'post_chat_completions',
    'record_chat_response',
    'record_provider_call',
    'register_credit_routes',
    'to_precise',
]
