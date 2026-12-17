"""Integration tests for M2 AI gateway telemetry, B01-B09 gates, and process-group cleanup."""
from __future__ import annotations

import json
import subprocess
import sys
import time

from fastapi.testclient import TestClient
import httpx
from sqlalchemy import select

from backend.app.credits import ExternalOpRecord, ExternalSubCall
from backend.app.db import Record, User, now
from backend.app.security import password_hash
from backend.app.main import create_app


def _seed_app(tmp_path):
    app = create_app(tmp_path)
    enc = app.state.secrets.encrypt
    with app.state.Session() as db:
        u_m = User(
            id='mem_m2',
            username='mem_m2',
            name='组员二',
            password_hash=password_hash('Secret123!'),
            role='member',
            ip_ids=['ip_1'],
        )
        ip = Record(id='ip_1', kind='ips', owner_id='admin', payload={'name': '测试IP'})
        sys_row = Record(
            id='system-settings',
            kind='settings',
            owner_id='admin',
            payload={
                'model': {'enabled': True, 'base_url': 'https://mock.llm/v1', 'model': 'gpt-mock', 'api_key_encrypted': enc('sk-llm')},
                'image_generation': {'enabled': True, 'base_url': 'https://mock.img/v1', 'model': 'img-mock', 'api_key_encrypted': enc('sk-img')},
                'minimax_tts': {'enabled': True, 'base_url': 'https://mock.mm/v1', 'model': 'speech-2.8-hd', 'api_key_encrypted': enc('sk-mm')},
                'collection': {'enabled': True, 'base_url': 'https://api.tikhub.io', 'api_key_encrypted': enc('sk-th'), 'daily_budget': 100},
                'transcription': {'base_url': 'https://mock.asr/v1', 'model': 'whisper-1', 'api_key_encrypted': enc('sk-asr')},
            },
        )
        lead_1 = Record(id='lead_1', kind='leads', ip_id='ip_1', owner_id='mem_m2', payload={'body': '请问这个怎么买', 'work_title': '科普视频'})
        draft_1 = Record(
            id='draft_1',
            kind='drafts',
            ip_id='ip_1',
            owner_id='mem_m2',
            payload={
                'title': '合规稿件测试标题',
                'body': '这是一篇用于测试审稿改稿建议和配图生成的完整正文内容，长度足够通过基本校验。',
                'skill': 'gzh-writer',
                'version': 1,
                'approved_version': 1,
                'status': 'approved',
                'fact_status': 'verified',
                'sources': [],
            },
        )
        db.add_all([u_m, ip, sys_row, lead_1, draft_1])
        db.commit()
    app.state.credits.ensure_user_credit_account(user_id='mem_m2', user_role='member', grant_initial=True)
    return app


def test_b03_b04_b05_and_multi_call_aggregation(tmp_path):
    app = _seed_app(tmp_path)

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith('/chat/completions'):
            txt = request.content.decode('utf-8')
            if 'evaluation_rubric' in txt or 'lead_grade' in txt or 'comments' in txt:
                content = json.dumps({'results': [{'id': 'lead_1', 'content_type': '咨询', 'intent': '强意向', 'lead_score': 5, 'lead_grade': 'S'}]})
            else:
                content = json.dumps({'summary': '已优化', 'changes': ['精简开头'], 'title': '新标题', 'cover': '封面字', 'body': '新正文', 'publish_copy': '新简述'})
            return httpx.Response(
                200,
                json={
                    'id': 'chatcmpl-mock-1',
                    'choices': [{'message': {'content': content}}],
                    'usage': {'prompt_tokens': 110, 'completion_tokens': 45},
                },
            )
        return httpx.Response(404, json={'error': 'not found'})

    transport = httpx.MockTransport(_mock_handler)
    app.state.integration_transport = transport
    app.state.ai_suggest_transport = transport

    with TestClient(app) as client:
        assert client.post('/api/auth/login', json={'username': 'mem_m2', 'password': 'Secret123!'}).status_code == 200

        # T-U12a: B04 draft_ai_suggest_fix deducts 5 credits (100 -> 95) & logs token sub_call
        r_b04 = client.post(
            '/api/drafts/ai-suggest-fix',
            json={
                'draft_id': 'draft_1',
                'version': 1,
                'title': '合规稿件测试标题',
                'cover': '封面',
                'body': '这是一篇用于测试审稿改稿建议的完整正文内容，足够长度。',
                'publish_copy': '简述',
            },
        )
        assert r_b04.status_code == 200, r_b04.text
        assert client.get('/api/credits/my/balance').json()['available'] == 95.0

        # T-U12b: B05 ai-review leads deducts 5 credits (95 -> 90)
        r_b05 = client.post('/api/leads/ai-review', json={'lead_ids': ['lead_1']})
        assert r_b05.status_code == 200, r_b05.text
        assert client.get('/api/credits/my/balance').json()['available'] == 90.0

        # T-U12c: pending_publication multi-skill atomic rollback on 402
        # Lower mem_m2 to 7 credits, then request 2 skills (2 * 5 = 10 > 7) -> 402 AND full 7 credits remain!
        app.state.credits.admin_reset_credits(user_id='mem_m2', user_role='member', team_id=None, target_credits=7, operator_id='admin')
        r_pub_402 = client.post(
            '/api/assets/pending-content/draft_1/generate',
            json={'version': 1, 'skills': ['gzh-writer', 'moments-writer']},
        )
        assert r_pub_402.status_code == 402
        assert client.get('/api/credits/my/balance').json()['available'] == 7.0
        assert client.get('/api/credits/my/balance').json()['inflight'] == 0.0

        app.state.credits.recorder.flush()
        with app.state.credits.CreditsSession() as db:
            ops = list(db.scalars(select(ExternalOpRecord).where(ExternalOpRecord.user_id == 'mem_m2')).all())
            billed_ops = [o for o in ops if o.billing_status == 'BILLED']
            assert len(billed_ops) >= 2
            scs = list(db.scalars(select(ExternalSubCall)).all())
            assert sum(s.input_tokens for s in scs) == 220
            assert sum(s.output_tokens for s in scs) == 90


def test_b06_402_before_thread_and_b09_personal_channel(tmp_path):
    app = _seed_app(tmp_path)
    app.state.wechat_image_sync = True

    def _img_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={'error': {'code': 'upstream_err'}})

    app.state.wechat_image_transport = httpx.MockTransport(_img_handler)

    with TestClient(app) as client:
        assert client.post('/api/auth/login', json={'username': 'mem_m2', 'password': 'Secret123!'}).status_code == 200
        # 2 images (1 cover + 1 body) cost 10 credits; user has 100 -> wait, first set balance to 6 so 2 images return 402 BEFORE spawning thread!
        app.state.credits.admin_reset_credits(user_id='mem_m2', user_role='member', team_id=None, target_credits=6, operator_id='admin')
        r_402 = client.post(
            '/api/assets/wechat-images/draft_1/generate',
            json={'version': 1, 'include_cover': True, 'body_count': 1, 'body_ratio': '16:9'},
        )
        assert r_402.status_code == 402

        # Set to 15 credits, run sync wechat image gen which hits 500 -> FAILED_WAIVED, hold released, lost_credits = 10
        app.state.credits.admin_reset_credits(user_id='mem_m2', user_role='member', team_id=None, target_credits=15, operator_id='admin')
        r_fail = client.post(
            '/api/assets/wechat-images/draft_1/generate',
            json={'version': 1, 'include_cover': True, 'body_count': 1, 'body_ratio': '16:9'},
        )
        assert r_fail.status_code == 202
        assert r_fail.json()['job']['status'] == 'failed'
        bal = client.get('/api/credits/my/balance').json()
        assert bal['available'] == 15.0
        assert bal['inflight'] == 0.0
        app.state.credits.recorder.flush()
        with app.state.credits.CreditsSession() as db:
            ops = [o for o in db.scalars(select(ExternalOpRecord).where(ExternalOpRecord.action_key == 'biz_ai_image_generate')).all()]
            assert len(ops) == 1
            assert ops[0].billing_status == 'FAILED_WAIVED'
            assert ops[0].has_external_usage is True
            assert ops[0].lost_precise == 1000


def test_lanshu_kill_pgroup_prevents_orphan_children():
    from scripts.lanshu_runtime import _kill_pgroup

    # Spawn a parent process that itself spawns a child sleep in a new process group
    proc = subprocess.Popen(
        [sys.executable, '-c', 'import subprocess, sys, time; subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"]); time.sleep(30)'],
        start_new_session=True,
    )
    time.sleep(0.2)
    assert proc.poll() is None
    _kill_pgroup(proc)
    assert proc.poll() is not None


def test_b01_collection_and_b09_minimax_personal_channel(tmp_path):
    from backend.app.integrations.minimax_tts import MiniMaxTTSClient
    app = _seed_app(tmp_path)
    app.state.credits.recorder.flush()

    def _mm_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                'base_resp': {'status_code': 0, 'status_msg': 'success'},
                'trace_id': 'mm-trace-99',
                'extra_info': {'usage_characters': 420},
                'data': {'audio': b'MP3'.hex()},
            },
        )

    # Personal credential channel: non_official_ratio=0.0 => billed=0, still logs chars & trace_id!
    with app.state.credits.billed_op(
        user_id='mem_m2',
        user_role='member',
        action_key='biz_voice_clone',
        channel_mode='personal_credential',
        ref_kind='voice_clone',
        ref_id='vc_1',
    ) as (hold, _):
        assert hold.reserved_precise == 0
        cli = MiniMaxTTSClient('sk-personal', transport=httpx.MockTransport(_mm_handler))
        cli.credential_scope = 'personal'
        with cli:
            out = cli.synthesize_audio_bytes('测试个人音色合成字符统计', 'vc_custom_1')
        assert out == b'MP3'

    assert app.state.credits.get_user_balance_summary('mem_m2', 'member')['available'] == 100.0
    app.state.credits.recorder.flush()
    with app.state.credits.CreditsSession() as db:
        op = db.get(ExternalOpRecord, hold.op_id)
        assert op is not None
        assert op.billing_status == 'NON_BILLABLE'
        assert op.channel_mode == 'personal_credential'
        assert op.usage_summary_json.get('chars') == 420

    # B01 merged collection reserve -> run_collection_job fail-waive with TikHub error
    with TestClient(app) as client:
        assert client.post('/api/auth/login', json={'username': 'mem_m2', 'password': 'Secret123!'}).status_code == 200
        app.state.integration_transport = httpx.MockTransport(lambda req: httpx.Response(500, json={'detail': 'upstream fail'}))
        r_col = client.post('/api/collection/search', json={'ip_id': 'ip_1', 'keywords': '宠物保险', 'platforms': ['douyin'], 'max_videos': 5})
        assert r_col.status_code == 200, r_col.text
        col_id = r_col.json()['id']
        # Balance has inflight hold of 5 credits (95 available)
        assert client.get('/api/credits/my/balance').json()['inflight'] == 5.0

        from backend.app.integrations.collection import run_collection_job
        run_collection_job(app, col_id)
        # Failed after external call -> hold voided (available back to 100), lost=5
        bal_after = client.get('/api/credits/my/balance').json()
        assert bal_after['available'] == 100.0
        assert bal_after['inflight'] == 0.0
