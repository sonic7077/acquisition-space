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


def test_xhs_low_fan_month_and_half_year_failover_justoneapi_v2_and_circuit_breaker(tmp_path):
    import time
    from backend.app.integrations import platforms

    app, client = _setup(tmp_path)
    # 1) Verify kindergarten domain segmentation & unconfigured generic user persona
    assert platforms._keyword_parts('幼儿园怎么选') == (['幼儿园'], False)
    assert platforms._keyword_parts('幼儿园避坑') == (['幼儿园'], False)
    assert platforms._keyword_parts('入园分离焦虑') == (['入园', '分离焦虑'], False)

    ctx = client.get('/api/collection/persona-context').json()
    assert ctx['industry'] == '通用'
    assert ctx['industry_key'] == 'generic'

    # 2) Multi-keyword XHS upstream 400 WITHOUT backup configured:
    #    Keyword 1 retries 4x, Keywords 2-4 fast-probe 1x each (7 refunded calls total, not 16), 0 net quota charged.
    no_backup_calls = []

    def all_400_handler(req: httpx.Request):
        no_backup_calls.append((req.url.host, req.url.path, req.url.params.get('keyword')))
        return httpx.Response(400, json={
            'detail': {
                'code': 400,
                'message': "Request failed. Please retry. You won't be charged for this request.",
                'message_zh': '请求失败，请重试。本次请求不会被扣费。',
            },
        })

    app.state.integration_transport = httpx.MockTransport(all_400_handler)
    job_no_backup = client.post('/api/collection/search', json={
        'platforms': ['xiaohongshu'],
        'keywords': '幼儿园怎么选，幼儿园避坑，入园准备，入园分离焦虑',
        'pages': 1,
        'max_videos': 20,
        'comment_limit': 0,
        'publish_time': '30',
        'low_fan_only': True,
    }).raise_for_status().json()
    run_collection_job(app, job_no_backup['id'])

    assert len(no_backup_calls) == 7
    assert client.get('/api/collection/status').json()['today_calls'] == 0
    failed_run = next(r for r in client.get('/api/collection/runs').json() if r['id'] == job_no_backup['id'])
    assert failed_run['status'] == 'failed'
    assert 'HTTP 400' in (failed_run.get('error') or '')
    assert '备用采集源' in (failed_run.get('error') or '')

    # 3) Enable JustOneAPI backup -> verify connect failover to China direct host (47.117.133.51:30015),
    #    v2 endpoint + noteTime=_3, circuit-breaker skipping broken TikHub on keywords 2..4,
    #    relative time parsing ('5天前' vs '45天前' vs 240 days old), and low_fan_only admission for 30d vs 180d.
    assert client.put('/api/settings', json={
        'collection': {
            'backup_provider': 'justoneapi',
            'backup_api_key': 'joa-live-token',
            'backup_enabled': True,
        },
    }).status_code == 200

    now_ts = int(time.time())
    old_240d_ts = now_ts - 240 * 86400
    call_trace = []
    first_v2_attempt = {'done': False}

    def xhs_backup_handler(req: httpx.Request):
        call_trace.append((req.url.host, req.url.path, req.url.params.get('keyword'), req.url.params.get('noteTime')))
        if req.url.host in ('api.tikhub.dev', 'api.tikhub.io'):
            if req.url.path.endswith('fetch_user_info'):
                return httpx.Response(200, json={
                    'code': 200,
                    'data': {'user_info': {'user_id': req.url.params.get('user_id'), 'nickname': '幼教林老师', 'fans': 3200}},
                })
            return httpx.Response(400, json={
                'detail': {
                    'code': 400,
                    'message': "Request failed. Please retry. You won't be charged for this request.",
                    'message_zh': '请求失败，请重试。本次请求不会被扣费。',
                },
            })
        if req.url.host == 'api.justoneapi.com':
            raise httpx.ConnectTimeout('global domain timeout -> failover to CN host', request=req)
        if req.url.host == '47.117.133.51':
            assert req.url.path == '/api/xiaohongshu/search-note/v2'
            assert req.url.params.get('noteTime') == '_3'
            if not first_v2_attempt['done']:
                first_v2_attempt['done'] = True
                return httpx.Response(200, json={'code': 301, 'data': None, 'message': 'COLLECT FAILED, SEND REQUEST AGAIN'})
            kw = req.url.params.get('keyword') or '幼儿园怎么选'
            return httpx.Response(200, json={
                'code': 0,
                'data': {
                    'items': [
                        {
                            'model_type': 'note',
                            'note': {
                                'note_id': f'note5d_{hash(kw) & 0xffff:04x}',
                                'title': f'{kw}实地考察必看6个细节',
                                'desc': f'家长必读：{kw}全攻略',
                                'corner_tag_info': [{'type': 'publish_time', 'text': '5天前 广东'}],
                                'liked_count': 360,
                                'comments_count': 28,
                                'collected_count': 190,
                                'user': {'userid': '5f112233445566778899aabb', 'nickname': '幼教林老师'},
                            },
                        },
                        {
                            'model_type': 'note',
                            'note': {
                                'note_id': f'note45d_{hash(kw) & 0xffff:04x}',
                                'title': f'{kw}四十五天前干货笔记',
                                'desc': f'{kw}经验总结',
                                'corner_tag_info': [{'type': 'publish_time', 'text': '45天前'}],
                                'liked_count': 410,
                                'comments_count': 31,
                                'collected_count': 210,
                                'user': {'userid': '5f112233445566778899aabb', 'nickname': '幼教林老师'},
                            },
                        },
                        {
                            'model_type': 'note',
                            'note': {
                                'note_id': f'note240d_{hash(kw) & 0xffff:04x}',
                                'title': f'{kw}往年老帖',
                                'desc': f'{kw}旧帖',
                                'timestamp': old_240d_ts,
                                'liked_count': 800,
                                'comments_count': 50,
                                'user': {'userid': '5f112233445566778899aabb', 'nickname': '幼教林老师'},
                            },
                        },
                    ],
                },
            })
        raise AssertionError(f'Unexpected request: {req.url}')

    app.state.integration_transport = httpx.MockTransport(xhs_backup_handler)

    # Month search ('30'): admits ONLY the 5-day-old notes across all 4 keywords (4 notes), skipping 45d & 240d!
    job_30 = client.post('/api/collection/search', json={
        'platforms': ['xiaohongshu'],
        'keywords': '幼儿园怎么选，幼儿园避坑，入园准备，入园分离焦虑',
        'pages': 1,
        'max_videos': 20,
        'comment_limit': 0,
        'enrich_authors': True,
        'publish_time': '30',
        'low_fan_only': True,
    }).raise_for_status().json()
    run_collection_job(app, job_30['id'])

    tikhub_search_hits = [c for c in call_trace if c[1].endswith('search_notes')]
    # Keyword 1 tried TikHub 4x, then Keywords 2-4 circuit-broke directly to JustOneAPI!
    assert len(tikhub_search_hits) == 4
    run_30 = next(r for r in client.get('/api/collection/runs').json() if r['id'] == job_30['id'])
    assert run_30['status'] == 'completed', run_30
    assert run_30['materials'] == 4
    assert run_30['skipped_by_time'] == 8  # 45d + 240d dropped for all 4 keywords

    # Half-year search ('180'): admits BOTH 5d and 45d notes (8 total across 4 keywords)!
    job_180 = client.post('/api/collection/search', json={
        'platforms': ['xiaohongshu'],
        'keywords': '幼儿园怎么选，幼儿园避坑，入园准备，入园分离焦虑',
        'pages': 1,
        'max_videos': 20,
        'comment_limit': 0,
        'enrich_authors': True,
        'publish_time': '180',
        'low_fan_only': True,
    }).raise_for_status().json()
    run_collection_job(app, job_180['id'])

    run_180 = next(r for r in client.get('/api/collection/runs').json() if r['id'] == job_180['id'])
    assert run_180['status'] == 'completed', run_180
    assert run_180['materials'] >= 8
    mats = client.get('/api/records/materials').json()
    assert any('四十五天前' in m['title'] for m in mats)

    # 4) When backup fails with code=601 INSUFFICIENT BALANCE, combined error surfaces BOTH primary 400 and balance message
    def balance_601_handler(req: httpx.Request):
        if req.url.host in ('api.tikhub.dev', 'api.tikhub.io'):
            return httpx.Response(400, json={
                'detail': {
                    'code': 400,
                    'message': "Request failed. Please retry. You won't be charged for this request.",
                    'message_zh': '请求失败，请重试。本次请求不会被扣费。',
                },
            })
        return httpx.Response(200, json={'code': 601, 'data': None, 'message': 'INSUFFICIENT BALANCE'})

    app.state.integration_transport = httpx.MockTransport(balance_601_handler)
    job_601 = client.post('/api/collection/search', json={
        'platforms': ['xiaohongshu'],
        'keywords': '幼儿园怎么选',
        'pages': 1,
        'max_videos': 5,
        'comment_limit': 0,
        'publish_time': '180',
        'low_fan_only': True,
    }).raise_for_status().json()
    run_collection_job(app, job_601['id'])
    run_601 = next(r for r in client.get('/api/collection/runs').json() if r['id'] == job_601['id'])
    assert run_601['status'] == 'failed'
    assert 'HTTP 400' in (run_601.get('error') or '')
    assert '余额不足' in (run_601.get('error') or '')


def test_product_keyword_segmentation_matching_and_rule_expansion(tmp_path):
    from backend.app.integrations import platforms
    from backend.app.integrations.routes import SearchInput

    # Default duration_filter must be 'all' so 5+ min product explainers are never silently dropped
    assert SearchInput(keywords='尊享e生').duration_filter == 'all'

    # Atomic mixed-script product tokenization (never split into ['尊享', 'e', '生'])
    assert platforms._keyword_parts('尊享e生')[0] == ['尊享e生']
    assert platforms.is_specific_product_keyword('尊享e生') is True
    assert platforms.is_specific_product_keyword('尊享e生2026') is True
    assert platforms.is_specific_product_keyword('老人保险怎么买') is False

    # Trailing edition/year token stays optional when flagship product matches
    assert platforms.keyword_matches_text('尊享e生2026', '众安尊享e生中高端测评，保费相差20%') is True
    assert platforms.keyword_matches_text('尊享e生2026', '尊享e生2026版深度拆解') is True
    assert platforms.keyword_matches_text('尊享e生', '汽车车险理赔避坑指南') is False

    # Rule fallback without LLM or TikHub suggest still expands specific product into 4 buyer-decision terms
    app, client = _setup(tmp_path)
    me = client.get('/api/auth/me').json()
    _seed_insurance_owner_manual(app, me['id'])

    res = client.post('/api/collection/persona-calibrate', json={'keywords': '尊享e生'}).raise_for_status().json()
    assert res['mode'] == 'rule'
    assert res['is_product_query'] is True
    assert res['suggested_keywords'][0] == '尊享e生'
    assert '尊享e生2026' in res['suggested_keywords']
    assert '尊享e生中高端' in res['suggested_keywords']
    assert len(res['suggested_keywords']) >= 3


def test_persona_calibrate_with_tikhub_platform_suggestions_and_v1_fallback(tmp_path):
    app, client = _setup(tmp_path)
    me = client.get('/api/auth/me').json()
    _seed_insurance_owner_manual(app, me['id'])

    seen: list[tuple[str, str]] = []

    def suggest_ok_handler(req: httpx.Request):
        seen.append((req.method, req.url.path))
        if req.url.path == '/api/v1/douyin/search/fetch_search_suggest_v2':
            body = json.loads(req.content)
            assert body == {'keyword': '尊享e生'}
            return httpx.Response(200, json={
                'code': 200,
                'data': {
                    'words': [
                        {'content': '尊享e生2026'},
                        {'content': '尊享e生中高端'},
                        {'content': '尊享e生续保规则'},
                        {'content': '车险尊享e生'},
                    ],
                },
            })
        if req.url.path == '/api/v1/xiaohongshu/web_v3/fetch_search_suggest':
            assert req.url.params.get('keyword') == '尊享e生'
            return httpx.Response(200, json={
                'code': 200,
                'data': {
                    'sug_items': [
                        {'text': '尊享e生2026'},
                        {'text': '尊享e生价格表'},
                    ],
                },
            })
        raise AssertionError(f'Unexpected request: {req.method} {req.url}')

    app.state.integration_transport = httpx.MockTransport(suggest_ok_handler)
    res = client.post('/api/collection/persona-calibrate', json={
        'keywords': '尊享e生',
        'include_platform_suggest': True,
        'platforms': ['douyin', 'xiaohongshu'],
    }).raise_for_status().json()

    assert res['is_product_query'] is True
    assert res['suggest_sources'] == ['抖音', '小红书']
    # Shared suggestion across both platforms ranks first; hard-excluded '车险尊享e生' is filtered out
    assert res['platform_suggestions'][0] == {'term': '尊享e生2026', 'platforms': ['抖音', '小红书']}
    assert not any('车险' in item['term'] for item in res['platform_suggestions'])
    assert res['suggested_keywords'][0] == '尊享e生'
    assert '尊享e生2026' in res['suggested_keywords']
    assert client.get('/api/collection/status').json()['today_calls'] == 2

    # Verify Douyin V2 failure falls back cleanly to V1, while XHS HTTP 400 degrades silently without billing
    fallback_seen: list[str] = []

    def suggest_fallback_handler(req: httpx.Request):
        fallback_seen.append(req.url.path)
        if req.url.path == '/api/v1/douyin/search/fetch_search_suggest_v2':
            return httpx.Response(400, json={'detail': {'code': 400, 'message': 'Retry'}})
        if req.url.path == '/api/v1/douyin/search/fetch_search_suggest':
            return httpx.Response(200, json={
                'code': 200,
                'data': {'sug_list': [{'content': '众安尊享e生2026'}, {'content': '尊享e生怎么买'}]},
            })
        if req.url.path == '/api/v1/xiaohongshu/web_v3/fetch_search_suggest':
            return httpx.Response(400, json={'detail': {'code': 400, 'message': 'Retry'}})
        raise AssertionError(f'Unexpected request: {req.url}')

    app.state.integration_transport = httpx.MockTransport(suggest_fallback_handler)
    res2 = client.post('/api/collection/persona-calibrate', json={
        'keywords': '尊享e生',
        'include_platform_suggest': True,
        'platforms': ['douyin', 'xiaohongshu'],
    }).raise_for_status().json()

    assert '/api/v1/douyin/search/fetch_search_suggest_v2' in fallback_seen
    assert '/api/v1/douyin/search/fetch_search_suggest' in fallback_seen
    assert res2['suggest_sources'] == ['抖音']
    assert any(item['term'] == '众安尊享e生2026' for item in res2['platform_suggestions'])
    # Only the single successful V1 call is charged (+1 -> 3 total)
    assert client.get('/api/collection/status').json()['today_calls'] == 3


def test_xhs_missing_comment_count_preserved_and_rejected_items_dont_burn_quota(tmp_path):
    from backend.app.integrations import platforms

    # 1) XHS search cards routinely omit comment_count; must NOT be falsely rejected as 0 comments
    xhs_high_like_no_cmt = {
        'id': 'xhs-missing-cmt',
        'note_card': {
            'display_title': '尊享e生中高端plus2026 人工核保终于通过啦',
            'interact_info': {'liked_count': '295'},
        },
    }
    xhs_low_like_with_cmt = {
        'id': 'xhs-with-cmt',
        'note_card': {
            'display_title': '尊享e生2026学习笔记',
            'interact_info': {'liked_count': '5', 'comment_count': '1'},
        },
    }
    xhs_dead_zero = {
        'id': 'xhs-dead',
        'note_card': {
            'display_title': '尊享e生2026无人问津',
            'interact_info': {'liked_count': '0', 'comment_count': '0', 'collected_count': '0'},
        },
    }
    assert platforms.raw_passes_prefilter(
        'xiaohongshu',
        xhs_high_like_no_cmt,
        {'min_likes': 150, 'min_comments': 10},
    ) is True
    kept = platforms.filter_relevant_items(
        'xiaohongshu',
        '尊享e生',
        [xhs_high_like_no_cmt, xhs_low_like_with_cmt, xhs_dead_zero],
    )
    assert {item['id'] for item in kept} == {'xhs-missing-cmt', 'xhs-with-cmt'}

    # 2) Rejected mega-influencers must NOT consume max_videos admission slots in collection.py
    app, client = _setup(tmp_path)

    def quota_handler(req: httpx.Request):
        items = [
            {
                'aweme_info': {
                    'aweme_id': 'mega-1',
                    'desc': '尊享e生2026深度对比测评 #尊享e生',
                    'create_time': 1797000000,
                    'author': {'uid': 'm1', 'nickname': '百万大V一号', 'follower_count': 500000},
                    'statistics': {'digg_count': 5000, 'comment_count': 200, 'collect_count': 300, 'share_count': 100},
                    'video': {'duration': 480000},
                },
            },
            {
                'aweme_info': {
                    'aweme_id': 'mega-2',
                    'desc': '众安尊享e生中高端拆解 #尊享e生',
                    'create_time': 1797000000,
                    'author': {'uid': 'm2', 'nickname': '百万大V二号', 'follower_count': 800000},
                    'statistics': {'digg_count': 4200, 'comment_count': 180, 'collect_count': 260, 'share_count': 90},
                    'video': {'duration': 600000},
                },
            },
            {
                'aweme_info': {
                    'aweme_id': 'small-gem-1',
                    'desc': '尊享e生2026条款逐字精讲 #尊享e生',
                    'create_time': 1797000000,
                    'author': {'uid': 's1', 'nickname': '小号保单精讲1', 'follower_count': 4500},
                    'statistics': {'digg_count': 1200, 'comment_count': 45, 'collect_count': 210, 'share_count': 50},
                    'video': {'duration': 720000},
                },
            },
            {
                'aweme_info': {
                    'aweme_id': 'small-gem-2',
                    'desc': '尊享e生中高端计划一和计划二对比 #尊享e生',
                    'create_time': 1797000000,
                    'author': {'uid': 's2', 'nickname': '小号保单精讲2', 'follower_count': 6000},
                    'statistics': {'digg_count': 980, 'comment_count': 32, 'collect_count': 180, 'share_count': 40},
                    'video': {'duration': 540000},
                },
            },
        ]
        return httpx.Response(200, json={'code': 200, 'data': {'status_code': 0, 'data': items, 'has_more': 0}})

    app.state.integration_transport = httpx.MockTransport(quota_handler)
    job = client.post('/api/collection/search', json={
        'platforms': ['douyin'],
        'keywords': '尊享e生',
        'pages': 1,
        'max_videos': 2,
        'per_word_limit': 2,
        'comment_limit': 0,
        'publish_time': '180',
        'douyin_search_mode': 'video',
        'low_fan_only': True,
    }).raise_for_status().json()
    run_collection_job(app, job['id'])

    mats = client.get('/api/records/materials').raise_for_status().json()
    assert {m['platform_id'] for m in mats} == {'small-gem-1', 'small-gem-2'}
