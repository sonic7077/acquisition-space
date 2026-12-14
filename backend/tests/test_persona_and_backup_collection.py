import json
import httpx
from fastapi.testclient import TestClient

from backend.app.db import Record
from backend.app.integrations.collection import run_collection_job
from backend.app.main import create_app


def _setup(tmp_path):
    app = create_app(tmp_path)
    client = TestClient(app)
    assert client.post('/api/auth/login', json={'username': 'admin', 'password': 'admin'}).status_code == 200
    assert client.put('/api/settings', json={
        'collection': {'api_key': 'tikhub-key', 'enabled': True, 'daily_budget': 50},
    }).status_code == 200
    return app, client


def _seed_insurance_owner_manual(app, owner_id: str):
    with app.state.Session() as db:
        db.add(Record(
            kind='knowledge',
            owner_id=owner_id,
            payload={
                'title': '张总商业保险老板说明书',
                'category_id': 'owner-manual',
                'status': 'verified',
                'text': (
                    '所属行业：商业保险经纪与家庭保单规划。\n'
                    '主营产品：父母百万医疗险、重疾险、意外险、防癌险、储蓄年金险。\n'
                    '不做：车险理赔、农保代缴、社保开户。\n'
                ),
            },
        ))
        db.commit()


def test_persona_context_and_calibration_rule_and_ai(tmp_path):
    app, client = _setup(tmp_path)
    me = client.get('/api/auth/me').json()
    _seed_insurance_owner_manual(app, me['id'])

    ctx = client.get('/api/collection/persona-context')
    assert ctx.status_code == 200, ctx.text
    p = ctx.json()
    assert p['has_persona'] is True
    assert p['has_owner_manual'] is True
    assert p['industry_key'] == 'insurance'
    assert '城乡居民养老保险' in p['default_exclude_terms']
    assert any('车险理赔' in t for t in p['default_exclude_terms'])
    assert p['ai_available'] is False

    # Rule-based calibration without LLM enabled
    cal_rule = client.post('/api/collection/persona-calibrate', json={'keywords': '老人保险怎么买'})
    assert cal_rule.status_code == 200, cal_rule.text
    body = cal_rule.json()
    assert body['mode'] == 'rule'
    assert any('医疗险' in kw or '商业保险' in kw for kw in body['suggested_keywords'])
    assert '城乡居民养老保险' in body['exclude_terms']

    # Enable LLM and verify AI calibration mode
    assert client.put('/api/settings', json={
        'model': {
            'enabled': True,
            'base_url': 'https://llm.example/v1',
            'model': 'gpt-test',
            'api_key': 'llm-secret',
        },
    }).status_code == 200

    def ai_handler(req: httpx.Request):
        assert req.url.host == 'llm.example'
        return httpx.Response(200, json={
            'choices': [{
                'message': {
                    'content': json.dumps({
                        'suggested_keywords': ['父母百万医疗险避坑', '60岁老人商业意外险'],
                        'exclude_terms': ['城乡居民养老保险', '政务大厅'],
                        'rationale': '聚焦商业医疗与意外险，过滤社保缴费内容',
                    }, ensure_ascii=False),
                },
            }],
        })

    app.state.integration_transport = httpx.MockTransport(ai_handler)
    cal_ai = client.post('/api/collection/persona-calibrate', json={'keywords': '老人保险怎么买'})
    assert cal_ai.status_code == 200, cal_ai.text
    ai_body = cal_ai.json()
    assert ai_body['mode'] == 'ai'
    assert ai_body['suggested_keywords'] == ['父母百万医疗险避坑', '60岁老人商业意外险']
    assert '政务大厅' in ai_body['exclude_terms']


def test_persona_prefilter_drops_off_business_videos_before_comment_calls(tmp_path):
    app, client = _setup(tmp_path)
    me = client.get('/api/auth/me').json()
    _seed_insurance_owner_manual(app, me['id'])

    comment_requested_ids = []

    def handler(req: httpx.Request):
        if 'comments' in req.url.path:
            comment_requested_ids.append(req.url.params.get('aweme_id'))
            return httpx.Response(200, json={'code': 200, 'data': {'status_code': 0, 'comments': [], 'has_more': 0}})
        # Return 3 videos: 1 pure social-security tutorial (should be dropped by persona), 2 commercial insurance videos
        items = [
            {
                'aweme_info': {
                    'aweme_id': '1111111111',
                    'desc': '城乡居民养老保险怎么缴？支付宝缴费步骤教程 #养老保险',
                    'create_time': 1797000000,
                    'author': {'uid': 'a1', 'nickname': '沽源县政务服务中心', 'follower_count': 5000},
                    'statistics': {'digg_count': 800, 'comment_count': 50, 'collect_count': 30, 'share_count': 20},
                    'video': {'duration': 30000},
                },
            },
            {
                'aweme_info': {
                    'aweme_id': '2222222222',
                    'desc': '50岁以上父母保险怎么买？百万医疗险避坑攻略 #老人保险',
                    'create_time': 1797000000,
                    'author': {'uid': 'a2', 'nickname': '玉莹拆解医疗险', 'follower_count': 4000},
                    'statistics': {'digg_count': 1200, 'comment_count': 80, 'collect_count': 90, 'share_count': 40},
                    'video': {'duration': 45000},
                },
            },
            {
                'aweme_info': {
                    'aweme_id': '3333333333',
                    'desc': '城乡居民养老保险和商业年金险怎么选？给老人买保险讲透',
                    'create_time': 1797000000,
                    'author': {'uid': 'a3', 'nickname': '保单规划师', 'follower_count': 6000},
                    'statistics': {'digg_count': 650, 'comment_count': 40, 'collect_count': 50, 'share_count': 25},
                    'video': {'duration': 40000},
                },
            },
        ]
        return httpx.Response(200, json={'code': 200, 'data': {'status_code': 0, 'data': items, 'has_more': 0}})

    app.state.integration_transport = httpx.MockTransport(handler)
    job = client.post('/api/collection/search', json={
        'platforms': ['douyin'],
        'keywords': '老人保险',
        'pages': 1,
        'max_videos': 20,
        'per_word_limit': 20,
        'comment_limit': 20,
        'publish_time': '180',
        'sort_type': '0',
        'douyin_search_mode': 'video',
        'persona_filter_enabled': True,
    }).json()

    run_collection_job(app, job['id'])

    # Off-business video 1111111111 must be dropped BEFORE comment collection!
    assert '1111111111' not in comment_requested_ids
    assert set(comment_requested_ids) == {'2222222222', '3333333333'}

    mats = client.get('/api/records/materials').json()
    pids = {m['platform_id'] for m in mats}
    assert pids == {'2222222222', '3333333333'}

    runs = client.get('/api/collection/runs').json()
    run_row = next(r for r in runs if r['id'] == job['id'])
    assert run_row['skipped_by_persona'] == 1
    assert run_row['materials'] == 2


def test_backup_provider_failover_justoneapi_and_302ai(tmp_path):
    app, client = _setup(tmp_path)

    # Configure JustOneAPI backup
    saved = client.put('/api/settings', json={
        'collection': {
            'backup_provider': 'justoneapi',
            'backup_api_key': 'justone-secret-key',
            'backup_enabled': True,
        },
    })
    assert saved.status_code == 200, saved.text
    s_body = saved.json()['collection']
    assert s_body['backup_provider'] == 'justoneapi'
    assert s_body['backup_enabled'] is True
    assert s_body['backup_api_key_configured'] is True
    assert 'backup_api_key_encrypted' not in s_body

    status = client.get('/api/collection/status').json()
    assert status['backup_configured'] is True
    assert 'JustOneAPI' in status['backup_label']

    seen = []

    def failover_handler(req: httpx.Request):
        seen.append((req.url.host, req.url.path))
        if req.url.host == 'api.tikhub.dev':
            raise httpx.ReadTimeout('tikhub timed out', request=req)
        if req.url.host == 'api.justoneapi.com':
            return httpx.Response(200, json={
                'code': 0,
                'data': {
                    'has_more': False,
                    'data': [{
                        'aweme_info': {
                            'aweme_id': '999888777',
                            'desc': '父母百万医疗险怎么买最划算 #老人保险',
                            'create_time': 1797000000,
                            'author': {'uid': 'b1', 'nickname': '保险老张', 'follower_count': 8000},
                            'statistics': {'digg_count': 900, 'comment_count': 55, 'collect_count': 60, 'share_count': 30},
                            'video': {'duration': 35000},
                        },
                    }],
                },
            })
        raise AssertionError(f'Unexpected request: {req.url}')

    app.state.integration_transport = httpx.MockTransport(failover_handler)
    job = client.post('/api/collection/search', json={
        'platforms': ['douyin'],
        'keywords': '父母百万医疗险',
        'pages': 1,
        'max_videos': 10,
        'per_word_limit': 10,
        'comment_limit': 0,
        'publish_time': '180',
        'sort_type': '0',
        'douyin_search_mode': 'video',
    }).json()

    run_collection_job(app, job['id'])

    # TikHub timed out (refunded!) -> automatically failed over to JustOneAPI (1 call billed)
    assert ('api.tikhub.dev', '/api/v1/douyin/search/fetch_video_search_v1') in seen
    assert ('api.justoneapi.com', '/api/douyin/search-video/v4') in seen
    assert client.get('/api/collection/status').json()['today_calls'] == 1

    runs = client.get('/api/collection/runs').json()
    r = next(x for x in runs if x['id'] == job['id'])
    assert r['status'] == 'completed'
    assert r['materials'] == 1
    assert 'JustOneAPI' in (r.get('used_backup_provider') or '')

    # Now switch backup to 302.ai and verify Xiaohongshu failover
    assert client.put('/api/settings', json={
        'collection': {
            'backup_provider': '302ai',
            'backup_api_key': 'sk-302-secret',
            'backup_enabled': True,
        },
    }).status_code == 200

    seen_xhs = []

    def xhs_failover(req: httpx.Request):
        seen_xhs.append((req.url.host, req.url.path))
        if req.url.host == 'api.tikhub.dev':
            raise httpx.ReadTimeout('tikhub xhs timeout', request=req)
        if req.url.host == 'api.302.ai':
            return httpx.Response(200, json={
                'code': 200,
                'data': {
                    'items': [{
                        'id': '66aa77bb88cc99dd00ee1122',
                        'note_card': {
                            'display_title': '给爸妈买商业医疗险避坑指南',
                            'user': {'user_id': 'u1234567890abcdef1234567', 'nickname': '家庭保单笔记'},
                            'interact_info': {'liked_count': '520', 'comment_count': '38', 'collected_count': '110'},
                        },
                    }],
                },
            })
        raise AssertionError(f'Unexpected request: {req.url}')

    app.state.integration_transport = httpx.MockTransport(xhs_failover)
    job2 = client.post('/api/collection/search', json={
        'platforms': ['xiaohongshu'],
        'keywords': '商业医疗险',
        'pages': 1,
        'max_videos': 10,
        'per_word_limit': 10,
        'comment_limit': 0,
        'publish_time': '180',
        'sort_type': '0',
    }).json()
    run_collection_job(app, job2['id'])

    assert ('api.302.ai', '/tools/xiaohongshu/web/search_notes') in seen_xhs
    runs2 = client.get('/api/collection/runs').json()
    r2 = next(x for x in runs2 if x['id'] == job2['id'])
    assert r2['status'] == 'completed'
    assert r2['materials'] == 1
    assert '302.ai' in (r2.get('used_backup_provider') or '')
