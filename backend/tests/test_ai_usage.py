"""Admin AI usage panel: route is admin-only and aggregates telemetry per feature/model."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from backend.app import ai_usage


def test_catalog_keys_unique_and_cover_core_ai_features():
    keys = [k for f in ai_usage.AI_FEATURE_CATALOG for k in f['action_keys']]
    assert len(keys) == len(set(keys))
    for must in ('biz_ai_copywriting', 'biz_video_generate', 'biz_ai_image_generate', 'non_billable_crm_ai',
                 'non_billable_crm_vision', 'biz_transcript_extract', 'non_billable_local_workshop'):
        assert must in keys


def test_admin_only_guard():
    from backend.app.security import admin_only
    with pytest.raises(HTTPException):
        admin_only(SimpleNamespace(role='member'))
    admin_only(SimpleNamespace(role='admin'))


def test_aggregate_usage_with_fake_credits_db(tmp_path):
    from backend.app.credits.db import ExternalOpRecord, ExternalSubCall, credits_database

    _engine, Session = credits_database(tmp_path / 'credits_meta.db')
    with Session() as cdb:
        cdb.add(ExternalOpRecord(id='op1', user_id='u1', action_key='biz_ai_copywriting', op_status='succeeded',
                                 billed_precise=500, started_at='2099-01-01T00:00:00+00:00'))
        cdb.add(ExternalSubCall(id='s1', op_id='op1', provider='apikey_fan_text', model='deepseek-flash',
                                input_tokens=1000, output_tokens=400, created_at='2099-01-01T00:00:01+00:00'))
        cdb.add(ExternalSubCall(id='s2', op_id='op1', provider='apikey_fan_text', model='claude-sonnet-5-6',
                                input_tokens=800, output_tokens=600, created_at='2099-01-01T00:00:02+00:00'))
        cdb.add(ExternalOpRecord(id='op2', user_id='u2', action_key='non_billable_author_refresh', op_status='succeeded',
                                 started_at='2099-01-01T00:00:00+00:00'))
        cdb.add(ExternalSubCall(id='s3', op_id='op2', provider='tikhub', created_at='2099-01-01T00:00:03+00:00'))
        cdb.commit()

    app = SimpleNamespace(state=SimpleNamespace(credits=None, credits_Session=Session))
    fake_db = SimpleNamespace(get=lambda *_a, **_k: None)
    data = ai_usage.aggregate_usage(app, fake_db, days=0)
    cw = next(r for r in data['features'] if r['id'] == 'copywriting')
    assert cw['ops'] == 1 and cw['ai_calls'] == 2
    assert cw['input_tokens'] == 1800 and cw['output_tokens'] == 1000
    assert cw['billed_credits'] == 5.0
    assert {m['model'] for m in cw['models_used']} == {'deepseek-flash', 'claude-sonnet-5-6'}
    # pure data API ops (no AI provider) are excluded from the AI panel
    assert not any(r['id'].endswith('non_billable_author_refresh') for r in data['features'])
    assert data['totals']['ai_calls'] == 2
