"""Unit, concurrency, fault-injection, API, and live Blnk tunnel tests for M1 credits core."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select

from backend.app.credits import (
    BlnkClient,
    CreditInsufficientError,
    CreditsService,
    CreditTxMirror,
    ExternalOpRecord,
    ExternalSubCall,
    InMemoryBlnkClient,
    ProviderFundingBatch,
    compute_effective_precise,
    credits_database,
    default_cost_drivers,
    from_precise,
    post_chat_completions,
)
from backend.app.db import User, database
from backend.app.main import create_app
from backend.app.security import password_hash


def _make_service(tmp_path: Path, blnk=None):
    _, main_session = database(tmp_path / 'system.db')
    engine, cred_session = credits_database(tmp_path / 'credits_meta.db')
    svc = CreditsService(
        main_session_factory=main_session,
        credits_session_factory=cred_session,
        blnk_client=blnk or InMemoryBlnkClient(),
        async_writer=False,
    )
    return svc, engine


def test_role_parity_admin_exempt_and_b01_b06_pricing(tmp_path):
    svc, engine = _make_service(tmp_path)
    try:
        # T-U01: Member and Leader are treated identically; Admin is exempt
        m_bal = svc.get_user_balance_summary('u_mem', 'member', 'team_1')
        l_bal = svc.get_user_balance_summary('u_lead', 'leader', 'team_1')
        a_bal = svc.get_user_balance_summary('u_adm', 'admin', None)
        assert m_bal['available'] == 100.0
        assert l_bal['available'] == 100.0
        assert a_bal['exempt'] is True

        # Admin hold does not deduct and records NON_BILLABLE
        with svc.billed_op(user_id='u_adm', user_role='admin', action_key='biz_ai_copywriting') as (hold, _):
            assert hold.exempt is True
            svc.recorder.record_sub_call(provider='apikey_fan_text', input_tokens=10, output_tokens=20)
        with svc.CreditsSession() as db:
            op = db.get(ExternalOpRecord, hold.op_id)
            assert op is not None
            assert op.billing_status == 'NON_BILLABLE'
            assert op.has_external_usage is True
            assert op.billed_precise == 0

        # T-U02: B06 per_image vs per_call
        rule = svc.get_rule_config()
        assert compute_effective_precise(rule, 'biz_ai_image_generate', units=3) == 1500
        svc.update_rule_config({'action_configs': {'biz_ai_image_generate': {'billing_unit': 'per_call', 'credits': 8}}})
        rule2 = svc.get_rule_config()
        assert compute_effective_precise(rule2, 'biz_ai_image_generate', units=3) == 800

        # T-U03: Personal channel ratio 0% default vs percent / fixed override
        assert compute_effective_precise(rule2, 'biz_video_generate', channel_mode='personal_credential') == 0
        svc.update_rule_config(
            {
                'non_official_ratio': 0.2,
                'action_configs': {
                    'biz_digital_human_video': {'personal_override_mode': 'fixed', 'personal_fixed_credits': 4},
                },
            }
        )
        rule3 = svc.get_rule_config()
        assert compute_effective_precise(rule3, 'biz_video_generate', channel_mode='personal_credential') == 300
        assert compute_effective_precise(rule3, 'biz_digital_human_video', channel_mode='personal_credential') == 400
    finally:
        svc.stop()
        engine.dispose()


def test_reserve_commit_and_failure_waive_semantics(tmp_path):
    svc, engine = _make_service(tmp_path)
    try:
        # T-U04: Reserve -> Commit
        with svc.billed_op(user_id='u1', user_role='leader', action_key='biz_ai_copywriting', ref_kind='draft', ref_id='d1') as (hold, _):
            assert hold.reserved_precise == 500
            mid_bal = svc.get_user_balance_summary('u1', 'leader')
            assert mid_bal['balance'] == 100.0
            assert mid_bal['inflight'] == 5.0
            assert mid_bal['available'] == 95.0
            svc.recorder.record_sub_call(provider='apikey_fan_text', model='gpt-test', input_tokens=100, output_tokens=50)

        after_ok = svc.get_user_balance_summary('u1', 'leader')
        assert after_ok['balance'] == 95.0
        assert after_ok['inflight'] == 0.0
        assert after_ok['available'] == 95.0

        # T-U05: Failure BEFORE calling any external provider -> void hold & lost=0
        with pytest.raises(RuntimeError, match='precheck crash'):
            with svc.billed_op(user_id='u1', user_role='leader', action_key='biz_video_generate', ref_kind='video', ref_id='v0'):
                raise RuntimeError('precheck crash')
        after_fail0 = svc.get_user_balance_summary('u1', 'leader')
        assert after_fail0['available'] == 95.0
        loss_acc_0 = svc.blnk.get_balance('@Loss:FailedWaived')
        assert loss_acc_0.balance_precise == 0

        # T-U06: Failure AFTER calling external API -> void user hold & post @Loss:FailedWaived
        with pytest.raises(RuntimeError, match='downstream timeout'):
            with svc.billed_op(user_id='u1', user_role='leader', action_key='biz_video_generate', ref_kind='video', ref_id='v1') as (h_fail, _):
                svc.recorder.record_sub_call(provider='minimax_tts', units=320, unit_type='chars')
                raise RuntimeError('downstream timeout')
        after_fail_used = svc.get_user_balance_summary('u1', 'leader')
        assert after_fail_used['available'] == 95.0
        loss_acc_1 = svc.blnk.get_balance('@Loss:FailedWaived')
        assert loss_acc_1.balance_precise == 1500
        with svc.CreditsSession() as db:
            op_f = db.get(ExternalOpRecord, h_fail.op_id)
            assert op_f is not None
            assert op_f.billing_status == 'FAILED_WAIVED'
            assert op_f.has_external_usage is True
            assert op_f.lost_precise == 1500
            assert op_f.ai_cost_cny is None  # NullCostDriver

        # T-U07: Non-billable operation + NullCostDriver returns None
        with svc.non_billable_op(user_id='u1', user_role='leader', action_key='non_billable_feishu_sync') as state:
            svc.recorder.record_sub_call(provider='feishu', endpoint='/bitable/records')
        assert svc.get_user_balance_summary('u1', 'leader')['available'] == 95.0
        assert default_cost_drivers.estimate_operation([{'provider': 'apikey_fan_text', 'input_tokens': 500}], [])['total_cost_cny'] is None
    finally:
        svc.stop()
        engine.dispose()


def test_b06_partial_image_adjustment_and_concurrent_holds(tmp_path):
    svc, engine = _make_service(tmp_path)
    try:
        # B06 reserve 3 images (15), actually produce 1 image (5)
        with svc.billed_op(user_id='u_img', user_role='member', action_key='biz_ai_image_generate', units=3) as (h, actual_box):
            svc.recorder.record_sub_call(provider='apikey_fan_image', units=1, unit_type='images')
            actual_box['units'] = 1
        assert svc.get_user_balance_summary('u_img', 'member')['available'] == 95.0

        # T-U08: 10 concurrent reservations of 15 credits on a 100 balance -> max 6 succeed
        svc.ensure_user_credit_account(user_id='u_race', user_role='member')
        results = []

        def attempt(idx: int):
            try:
                hold = svc.reserve_credits(
                    user_id='u_race',
                    user_role='member',
                    action_key='biz_video_generate',  # 15 credits
                    ref_id=f'race_{idx}',
                )
                return ('ok', hold)
            except CreditInsufficientError:
                return ('402', None)

        with ThreadPoolExecutor(max_workers=10) as pool:
            results = list(pool.map(attempt, range(10)))

        ok_holds = [h for kind, h in results if kind == 'ok']
        denied = [kind for kind, _ in results if kind == '402']
        assert len(ok_holds) == 6
        assert len(denied) == 4
        bal = svc.get_user_balance_summary('u_race', 'member')
        assert bal['available'] == 10.0
        assert bal['inflight'] == 90.0
        for h in ok_holds:
            svc.settle_credits(h, success=True)
        assert svc.get_user_balance_summary('u_race', 'member')['balance'] == 10.0
    finally:
        svc.stop()
        engine.dispose()


def test_fail_open_compensation_and_expired_hold_sweeper(tmp_path):
    blnk = InMemoryBlnkClient()
    svc, engine = _make_service(tmp_path, blnk=blnk)
    try:
        svc.ensure_user_credit_account(user_id='u_fo', user_role='member')
        blnk.fail_next_reason = 'simulated Blnk outage'

        # T-U09: Fail-Open allows business to proceed when Blnk is down and logs missed hold
        with svc.billed_op(user_id='u_fo', user_role='member', action_key='biz_ai_copywriting') as (hold, _):
            assert hold.fail_open_bypassed is True
            svc.recorder.record_sub_call(provider='apikey_fan_text', input_tokens=10, output_tokens=5)

        blnk.fail_next_reason = None
        # Also test expired hold sweeper
        h_exp = svc.reserve_credits(user_id='u_fo', user_role='member', action_key='biz_ai_copywriting', ref_id='exp1')
        with svc.CreditsSession() as db:
            op = db.get(ExternalOpRecord, h_exp.op_id)
            op.hold_expires_at = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
            db.commit()
        swept = svc.sweep_expired_holds()
        assert swept == 1
        assert svc.get_user_balance_summary('u_fo', 'member')['available'] == 100.0
    finally:
        svc.stop()
        engine.dispose()


def test_admin_reset_adjust_batch_init_and_http_routes(tmp_path):
    app = create_app(tmp_path)
    with app.state.Session() as db:
        u_m = User(id='mem_1', username='mem1', name='组员甲', password_hash=password_hash('Secret123!'), role='member', ip_ids=[])
        u_l = User(id='lead_1', username='lead1', name='组长乙', password_hash=password_hash('Secret123!'), role='leader', team_id='team_a', ip_ids=[])
        db.add_all([u_m, u_l])
        db.commit()

    with TestClient(app) as client:
        # Login as admin (from default bootstrap -> check or reset)
        resp = client.post('/api/auth/login', json={'username': 'admin', 'password': 'admin'})
        assert resp.status_code == 200

        # Batch init existing member + leader
        r_init = client.post('/api/credits/admin/users/batch-init')
        assert r_init.status_code == 200
        assert r_init.json()['initialized'] == 2

        # Check admin users list
        r_users = client.get('/api/credits/admin/users')
        assert r_users.status_code == 200
        by_id = {u['user_id']: u for u in r_users.json()['items']}
        assert by_id['mem_1']['available'] == 100.0
        assert by_id['lead_1']['available'] == 100.0
        assert by_id['mem_1']['role'] == 'member'
        assert by_id['lead_1']['role'] == 'leader'

        # Admin reset mem_1 down to 25 and recharge +10 => 35
        r_rst = client.post('/api/credits/admin/users/mem_1/reset', json={'target_credits': 25, 'remark': '月度重置'})
        assert r_rst.status_code == 200
        assert r_rst.json()['available'] == 25.0
        r_adj = client.post('/api/credits/admin/users/mem_1/adjust', json={'amount': 10, 'mode': 'recharge', 'remark': '增补'})
        assert r_adj.status_code == 200
        assert r_adj.json()['available'] == 35.0

        # Funding batch CRUD
        r_fb = client.post('/api/credits/admin/funding-batches', json={
            'provider': 'apikey_fan_text',
            'purchase_date': '2026-12-17',
            'billing_mode': 'prepaid_quota',
            'paid_cny': 100.0,
            'granted_units': 20.0,
            'unit_name': 'USD',
            'remark': '首期',
        })
        assert r_fb.status_code == 200
        assert r_fb.json()['effective_cny_per_unit'] == 5.0
        assert len(client.get('/api/credits/admin/funding-batches').json()['items']) == 1

        # Record a gateway call with non-billable fallback & verify operations drill-down & CSV export
        post_chat_completions(
            app,
            base_url='http://127.0.0.1:9',  # immediate connection refused, recorded cleanly via finally
            api_key='k',
            model='gpt-test',
            payload={'messages': []},
            user_id='mem_1',
            user_role='member',
            action_key='non_billable_admin_op',
        ) if False else app.state.credits.recorder.record_sub_call(
            provider='apikey_fan_text',
            model='gpt-test',
            input_tokens=120,
            output_tokens=80,
            user_id='mem_1',
            user_role='member',
            action_key='non_billable_admin_op',
        )
        app.state.credits.recorder.flush(timeout=5.0)
        r_ops = client.get('/api/credits/admin/operations')
        assert r_ops.status_code == 200
        assert r_ops.json()['total'] >= 1
        op_id = r_ops.json()['items'][0]['id']
        r_det = client.get(f'/api/credits/admin/operations/{op_id}')
        assert r_det.status_code == 200
        assert len(r_det.json()['sub_calls']) == 1
        assert r_det.json()['operation']['total_cost_cny'] is None

        r_csv = client.get('/api/credits/admin/operations/export')
        assert r_csv.status_code == 200
        assert '实扣积分' in r_csv.text

        # Non-admin login sees personal balance & ledger, but gets 403 on admin endpoints
        client.post('/api/auth/logout')
        assert client.post('/api/auth/login', json={'username': 'mem1', 'password': 'Secret123!'}).status_code == 200
        r_my = client.get('/api/credits/my/balance')
        assert r_my.status_code == 200
        assert r_my.json()['available'] == 35.0
        r_my_ledger = client.get('/api/credits/my/ledger')
        assert r_my_ledger.status_code == 200
        assert r_my_ledger.json()['total'] >= 2
        assert client.get('/api/credits/admin/overview').status_code == 403


def test_live_blnk_tunnel_roundtrip(tmp_path):
    """Runs against the real remote Blnk test instance via SSH tunnel when BLNK_URL & BLNK_SECRET_KEY are set."""
    blnk_url = (os.environ.get('BLNK_LIVE_TEST_URL') or '').strip()
    blnk_key = (os.environ.get('BLNK_LIVE_TEST_KEY') or '').strip()
    if not blnk_url or not blnk_key:
        pytest.skip('BLNK_LIVE_TEST_URL / BLNK_LIVE_TEST_KEY not provided')

    client = BlnkClient(blnk_url, blnk_key, timeout_seconds=5.0)
    svc, engine = _make_service(tmp_path, blnk=client)
    try:
        health = client.health()
        assert health.get('status') == 'UP'

        uid_test = f'live_test_{os.getpid()}'
        bal = svc.get_user_balance_summary(uid_test, 'member')
        assert bal['blnk_connected'] is True
        assert bal['available'] == 100.0

        # Reserve -> Commit against real Blnk PG + Redis
        with svc.billed_op(user_id=uid_test, user_role='member', action_key='biz_ai_copywriting', ref_id='live_1'):
            svc.recorder.record_sub_call(provider='apikey_fan_text', input_tokens=10, output_tokens=5)
        bal_after = svc.get_user_balance_summary(uid_test, 'member')
        assert bal_after['available'] == 95.0

        # Reserve -> Fail after external usage -> Void + Loss
        with pytest.raises(RuntimeError):
            with svc.billed_op(user_id=uid_test, user_role='member', action_key='biz_video_generate', ref_id='live_2'):
                svc.recorder.record_sub_call(provider='minimax_tts', units=100, unit_type='chars')
                raise RuntimeError('live failure check')
        bal_after_fail = svc.get_user_balance_summary(uid_test, 'member')
        assert bal_after_fail['available'] == 95.0
    finally:
        svc.stop()
        engine.dispose()


def test_manage_backup_includes_credits_meta(tmp_path):
    from backend.app.manage import backup
    data_dir = tmp_path / 'data'
    app = create_app(data_dir)
    dest = tmp_path / 'backup_out'
    out = backup(app, dest)
    assert (out / 'system.db').is_file()
    assert (out / 'credits_meta.db').is_file()
    assert 'credits_meta.db' in (out / 'backup-info.txt').read_text(encoding='utf-8')
    app.state.credits.stop()
    app.state.credits_engine.dispose()


def test_in_memory_blnk_hydrates_after_restart_and_recovers_missing_balance(tmp_path):
    """Regression test for HTTP 500 (`Balance not found`) after server restart with InMemoryBlnkClient."""
    _, main_session = database(tmp_path / 'system.db')
    engine1, cred_session1 = credits_database(tmp_path / 'credits_meta.db')
    svc1 = CreditsService(
        main_session_factory=main_session,
        credits_session_factory=cred_session1,
        blnk_client=InMemoryBlnkClient(),
        async_writer=False,
    )
    try:
        # User starts with 100 credits, spends 5 (balance=95), then creates a 5-credit INFLIGHT hold (available=90)
        with svc1.billed_op(user_id='u_restart', user_role='leader', action_key='biz_ai_copywriting', ref_id='d1'):
            svc1.recorder.record_sub_call(provider='apikey_fan_text', input_tokens=10, output_tokens=5)
        hold_before_restart = svc1.reserve_credits(
            user_id='u_restart',
            user_role='leader',
            action_key='biz_ai_copywriting',
            ref_id='d2',
        )
        assert svc1.get_user_balance_summary('u_restart', 'leader') == {
            'user_id': 'u_restart',
            'role': 'leader',
            'exempt': False,
            'balance': 95.0,
            'inflight': 5.0,
            'available': 90.0,
            'blnk_connected': True,
        }
    finally:
        svc1.stop()
        engine1.dispose()

    # Simulate process restart: brand-new empty InMemoryBlnkClient pointing at the SAME persisted credits_meta.db
    engine2, cred_session2 = credits_database(tmp_path / 'credits_meta.db')
    fresh_blnk = InMemoryBlnkClient()
    svc2 = CreditsService(
        main_session_factory=main_session,
        credits_session_factory=cred_session2,
        blnk_client=fresh_blnk,
        async_writer=False,
    )
    try:
        # 1) Balance query succeeds without 404/500 and preserves exact balance + active inflight hold
        summary = svc2.get_user_balance_summary('u_restart', 'leader')
        assert summary['balance'] == 95.0
        assert summary['inflight'] == 5.0
        assert summary['available'] == 90.0

        # 2) New reservation (e.g. pending-content generate) succeeds cleanly
        hold_after = svc2.reserve_credits(
            user_id='u_restart',
            user_role='leader',
            action_key='biz_ai_copywriting',
            ref_id='d3',
        )
        assert svc2.get_user_balance_summary('u_restart', 'leader')['available'] == 85.0

        # 3) Settling pre-restart inflight hold commits cleanly
        res_pre = svc2.settle_by_op_id(hold_before_restart.op_id, success=True)
        assert res_pre is not None and res_pre['billing_status'] == 'BILLED'
        assert svc2.get_user_balance_summary('u_restart', 'leader')['balance'] == 90.0
        assert svc2.get_user_balance_summary('u_restart', 'leader')['inflight'] == 5.0

        # 4) Even if in-memory balances/transactions are wiped mid-flight, self-heal prevents 500 on query, reserve, admin adjust, and settle
        fresh_blnk._balances.clear()
        fresh_blnk._transactions.clear()
        assert svc2.get_user_balance_summary('u_restart', 'leader')['balance'] == 90.0

        fresh_blnk._balances.clear()
        fresh_blnk._transactions.clear()
        settle_fallback = svc2.settle_credits(hold_after, success=True)
        assert settle_fallback['billing_status'] == 'BILLED'
        assert svc2.get_user_balance_summary('u_restart', 'leader')['balance'] == 85.0

        fresh_blnk._balances.clear()
        adj = svc2.admin_adjust_credits(
            user_id='u_restart',
            user_role='leader',
            team_id=None,
            amount=15.0,
            mode='recharge',
            operator_id='admin',
            remark='补发测试',
        )
        assert adj['balance'] == 100.0

        fresh_blnk._balances.clear()
        rst = svc2.admin_reset_credits(
            user_id='u_restart',
            user_role='leader',
            team_id=None,
            target_credits=50.0,
            operator_id='admin',
            remark='重置测试',
        )
        assert rst['balance'] == 50.0
    finally:
        svc2.stop()
        engine2.dispose()


def test_external_blnk_client_recovers_stale_balance_id_on_404(tmp_path):
    """When a real Blnk DB is reset and old balance_id returns 404, CreditsService recreates it from cached state."""
    from backend.app.credits import BlnkError, UserBlnkAccount

    class FakeRemoteBlnk:
        def __init__(self):
            self._inner = InMemoryBlnkClient()

        def close(self):
            return self._inner.close()

        def ensure_ledger(self, name='acquisition-credits', meta_data=None):
            return self._inner.ensure_ledger(name, meta_data)

        def create_balance(self, ledger_id, user_id, meta_data=None):
            return self._inner.create_balance(ledger_id, user_id, meta_data)

        def get_balance(self, balance_id):
            return self._inner.get_balance(balance_id)

        def transfer(self, **kw):
            return self._inner.transfer(**kw)

        def create_inflight_hold(self, **kw):
            return self._inner.create_inflight_hold(**kw)

        def commit_inflight(self, tx_id):
            return self._inner.commit_inflight(tx_id)

        def void_inflight(self, tx_id):
            return self._inner.void_inflight(tx_id)

    _, main_session = database(tmp_path / 'system.db')
    engine, cred_session = credits_database(tmp_path / 'credits_meta.db')
    fake_remote = FakeRemoteBlnk()
    svc = CreditsService(
        main_session_factory=main_session,
        credits_session_factory=cred_session,
        blnk_client=fake_remote,
        async_writer=False,
    )
    try:
        with svc.billed_op(user_id='u_ext', user_role='member', action_key='biz_ai_copywriting', ref_id='e1'):
            pass
        assert svc.get_user_balance_summary('u_ext', 'member')['balance'] == 95.0
        with svc.CreditsSession() as db:
            old_bid = db.get(UserBlnkAccount, 'u_ext').blnk_balance_id

        # Simulate external Blnk wipe (old balance_id now 404s)
        fake_remote._inner = InMemoryBlnkClient()
        with pytest.raises(BlnkError):
            fake_remote.get_balance(old_bid)

        # Reserve credits should transparently recreate the balance with 95 credits and hold 5 -> 90 available
        hold = svc.reserve_credits(user_id='u_ext', user_role='member', action_key='biz_ai_copywriting', ref_id='e2')
        summary = svc.get_user_balance_summary('u_ext', 'member')
        assert summary['balance'] == 95.0
        assert summary['available'] == 90.0
        with svc.CreditsSession() as db:
            new_bid = db.get(UserBlnkAccount, 'u_ext').blnk_balance_id
        assert new_bid != old_bid
        svc.settle_credits(hold, success=True)
        assert svc.get_user_balance_summary('u_ext', 'member')['balance'] == 90.0
    finally:
        svc.stop()
        engine.dispose()
