"""Tests for the slimmed prompt and two-stage off-script de-AI copywriting pipeline."""
import json

import httpx

from backend.app import deai_pipeline, worker
from backend.app.integrations.writing_skills import apply_writing_skill_strategy, enrich_writing_strategy_with_llm
from backend.tests.test_writer_profiles import env


def test_two_stage_deai_pipeline_strips_verbatim_transcript_and_deduplicates_owner_manual(env, monkeypatch):
    app, client, ip, _ = env
    app.state.enable_llm_routing = True
    assert client.put('/api/settings', json={'model': {
        'enabled': True, 'base_url': 'https://api.apikey.fan/v1', 'model': 'deepseek-flash', 'api_key': 'sk-test',
    }}).is_success

    verbatim_marker = '绝不能出现在二阶段提示词里的原话句段示例'
    long_transcript = (f'{verbatim_marker}，五十五岁爸妈一年三千九百一十三元拆成三笔买保险的逻辑。' * 16).strip()
    assert len(long_transcript) >= 600

    mat = client.post('/api/records/materials', json={
        'title': '55岁爸妈3913元怎么配',
        'body': '视频简介',
        'platform': '抖音',
        'author': '保险顾问',
    }).json()
    assert client.patch(f"/api/records/materials/{mat['id']}", json={'status': 'pending_rewrite'}).is_success

    captured = []

    def transport_handler(request: httpx.Request) -> httpx.Response:
        req = json.loads(request.content.decode('utf-8'))
        captured.append(req)
        max_tok = req.get('max_tokens', 0)
        if max_tok <= 400:
            body = json.dumps({'route': 'B2', 'reason': '给父母配险', 'audience_angle': '先纠偏顺序'}, ensure_ascii=False)
        elif max_tok == 2200:
            body = (
                '一、开场反差：抛出父母年度保障总预算与不含重疾险的结论，指出买偏比买少更危险。\n'
                '二、三段结构：第一笔基础医保作报价地基（占25%）；第二笔小额意外处理门诊突发（占25%）；'
                '第三笔百万医疗承接大额住院支出（占35%）；结尾说明为何该年龄不新购重疾（占15%）。\n'
                '三、必保避坑点：无职工医保才需自缴居民医保，疾病突发出院不属于意外责任。'
            )
        else:
            body = json.dumps({
                'title': '爸妈55岁，三笔钱先怎么花',
                'cover': '预算不高别买偏',
                'body': '给五十五岁的父母规划保障，最怕的是看似买齐了，真要住院掏大钱时却落了空。' * 25,
                'publish_copy': '55岁父母保障怎么分三笔花在刀刃上？#父母保险 #百万医疗险',
                'tags': ['父母保险', '百万医疗险'],
                'comment_insights': '',
                'fact_check': '具体条款与保费按实际合同确认。',
                'extras': '',
            }, ensure_ascii=False)
        return httpx.Response(200, json={'choices': [{'message': {'content': body}}]}, request=request)

    mock_transport = httpx.MockTransport(transport_handler)
    app.state.integration_transport = mock_transport
    orig_client = worker.httpx.Client
    monkeypatch.setattr(
        worker.httpx,
        'Client',
        lambda *a, **kw: orig_client(*a, **{**kw, 'transport': mock_transport}),
    )

    gen = client.post(f"/api/materials/{mat['id']}/writing", json={
        'writer_id': 'default:ip-writer-skill-builder',
        'writer_version': 1,
        'reference': long_transcript,
        'request_id': 'req-deai-two-stage',
    })
    assert gen.is_success, gen.text
    assert worker.run_once(app)
    job = client.get('/api/jobs/' + gen.json()['id']).json()
    assert job['status'] == 'completed' and job.get('draft_id')

    # Verify all 3 stages ran with optimal reasoning-effort settings for deepseek-flash
    route_reqs = [r for r in captured if r.get('max_tokens', 0) <= 400]
    stage1_reqs = [r for r in captured if r.get('max_tokens') == 2200]
    stage2_reqs = [r for r in captured if r.get('max_tokens', 0) >= 12000]
    assert route_reqs and route_reqs[0].get('thinking') == {'type': 'disabled'}
    assert stage1_reqs and stage1_reqs[0].get('thinking') == {'type': 'disabled'}
    assert stage2_reqs and stage2_reqs[0].get('reasoning_effort') == 'minimal'

    # Crucially: Stage 2 prompt does NOT contain the raw verbatim transcript marker,
    # keeping Stage 2 off-script and compact while preserving the original reference on the saved draft!
    stage2_user = stage2_reqs[0]['messages'][1]['content']
    assert verbatim_marker not in stage2_user
    assert '脱稿逻辑骨架与信息账本' in stage2_user
    assert '真人口播人味校准' in stage2_user
    assert '85%–115%' in stage2_user

    saved = client.get(f"/api/drafts/{job['draft_id']}").json()
    assert saved['writing_strategy'].get('deai_two_stage') is True
    assert verbatim_marker in saved['reference']


def test_koubo_enrichment_replaces_initial_block_without_duplication(env, monkeypatch):
    app, _, _, _ = env
    app.state.enable_llm_routing = True
    ctx = {'prompt': '基础提示词。\n'}
    apply_writing_skill_strategy(
        ctx,
        skill='original-video-writer',
        topic='父母医疗险怎么买',
        reference_text='想给爸妈买份医疗险，不知道怎么选。',
    )
    assert ctx['prompt'].count('科普口播交付硬规则') == 1
    app.state.integration_transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            json={'choices': [{'message': {'content': '{"route":"C","reason":"体况问题","audience_angle":"三档拆解"}'}}]},
            request=request,
        )
    )
    enrich_writing_strategy_with_llm(
        app, None, None, ctx,
        base_url='https://api.example/v1', api_key='sk-x', model_name='test-m',
    )
    assert '大模型深度理解后确定的最终口播分型' in ctx['prompt']
    # Initial koubo block was replaced rather than duplicated!
    assert ctx['prompt'].count('科普口播交付硬规则') == 1


def test_deai_stage1_helper_skips_short_snippets_and_derivatives():
    assert deai_pipeline.should_run_two_stage_deai({
        'structured_output': True, 'skill': 'viral-rewrite-writer', 'reference': '太短了',
    }) is False
    assert deai_pipeline.should_run_two_stage_deai({
        'structured_output': True, 'skill': 'original-video-writer',
        'publish_derivative': True, 'reference': '长文案' * 200,
    }) is False
    assert deai_pipeline.should_run_two_stage_deai({
        'structured_output': True, 'skill': 'viral-rewrite-writer', 'reference': '长文案' * 200,
    }) is True


def test_deai_oral_prompt_avoids_conflicting_he_char_and_budgets_thinking_models():
    sys_p, user_p = deai_pipeline.build_deai_writing_prompt(
        {'skill': 'viral-rewrite-writer', 'topic': '父母医疗险怎么配'},
        '一、开场反差\n二、预算拆分',
    )
    assert '正式审核' not in user_p and '实际审核' not in user_p
    assert '最终承保结果为准' in user_p
    assert deai_pipeline.is_reasoning_model_name('deepseek-flash') is True
    assert deai_pipeline.needs_large_output_budget('deepseek-flash') is True
    assert deai_pipeline.needs_large_output_budget('gemini-3.1-pro') is True
    assert deai_pipeline.needs_large_output_budget('gemini-3.5-flash') is True
    assert deai_pipeline.is_reasoning_model_name('gemini-3.1-pro') is False
    assert deai_pipeline.needs_large_output_budget('claude-sonnet-5-6') is False


def test_parse_output_coerces_non_string_auxiliary_fields():
    from backend.app.rewrite import parse_output

    raw = (
        '以下是生成结果：\n```json\n'
        '{\n'
        '  "title": "重疾险交了几十年没用上算白交吗",\n'
        '  "cover": ["重疾险没出险", "钱都白交了吗？"],\n'
        '  "body": ["很多人一算保费就心疼。", "其实要先区分消费型和返还型。"],\n'
        '  "publish_copy": null,\n'
        '  "tags": "#重疾险 #保险科普",\n'
        '  "comment_insights": ["大家最怕交几十年没理赔", {"type": "痛点", "text": "担心保费打水漂"}],\n'
        '  "fact_check": {"pending": ["具体现金价值以条款为准"], "verified": "无"},\n'
        '  "extras": {}\n'
        '}\n```'
    )
    parsed = parse_output(raw, 'viral-rewrite-writer')
    assert parsed['title'] == '重疾险交了几十年没用上算白交吗'
    assert '很多人一算保费就心疼。' in parsed['body']
    assert '其实要先区分消费型和返还型。' in parsed['body']
    assert parsed['cover'] == '重疾险没出险\n钱都白交了吗？'
    assert parsed['publish_copy'] == ''
    assert parsed['tags'] == ['#重疾险', '#保险科普']
    assert '大家最怕交几十年没理赔' in parsed['comment_insights']
    assert '具体现金价值以条款为准' in parsed['fact_check']
    assert parsed['extras'] == ''


def test_active_material_writing_jobs_and_pending_rewrite_reconciliation(tmp_path):
    from fastapi.testclient import TestClient
    from backend.app.db import Record
    from backend.app.main import create_app

    data_dir = tmp_path / 'pending_mat_reconcile'
    app1 = create_app(data_dir)
    with app1.state.Session.begin() as db:
        ip = Record(id='ip-test-1', kind='ips', owner_id='admin', payload={'name': '测试IP', 'status': 'active'})
        mat_done = Record(
            id='mat-has-draft',
            kind='materials',
            ip_id='ip-test-1',
            owner_id='admin',
            payload={'title': '已有稿件的素材', 'status': 'pending_rewrite', 'body': '原始文案'},
        )
        mat_wait = Record(
            id='mat-still-pending',
            kind='materials',
            ip_id='ip-test-1',
            owner_id='admin',
            payload={'title': '真正待处理素材', 'status': 'pending_rewrite', 'body': '原始文案2'},
        )
        draft = Record(
            id='draft-from-mat',
            kind='drafts',
            ip_id='ip-test-1',
            owner_id='admin',
            payload={'title': '成稿1', 'body': '成稿正文', 'skill': 'viral-rewrite-writer', 'material_id': 'mat-has-draft', 'version': 1, 'status': 'pending'},
        )
        job_running = Record(
            id='job-running-1',
            kind='jobs',
            ip_id='ip-test-1',
            owner_id='admin',
            payload={
                'status': 'running',
                'progress': 56,
                'stage': '正在按逻辑骨架脱稿创作',
                'context': {'material_id': 'mat-still-pending', 'skill': 'viral-rewrite-writer', 'topic': '真正待处理素材'},
            },
        )
        db.add_all([ip, mat_done, mat_wait, draft, job_running])

    # Startup automatically migrates `mat-has-draft` from `pending_rewrite` -> `adopted`
    app2 = create_app(data_dir)
    with TestClient(app2) as client:
        assert client.post('/api/auth/login', json={'username': 'admin', 'password': 'admin'}).is_success
        mats = {m['id']: m for m in client.get('/api/records/materials').json()}
        assert mats['mat-has-draft']['status'] == 'adopted'
        assert mats['mat-still-pending']['status'] == 'pending_rewrite'

        notif = client.get('/api/notifications?limit=10').json()
        assert notif['pending_materials']['count'] == 1

        active_res = client.get('/api/materials/writing/active-jobs')
        assert active_res.status_code == 200, active_res.text
        jobs_map = active_res.json()['jobs_by_material']
        assert 'mat-still-pending' in jobs_map
        assert jobs_map['mat-still-pending']['active_job']['id'] == 'job-running-1'
        assert jobs_map['mat-still-pending']['active_job']['progress'] == 56


def test_parse_output_recovers_trailing_truncated_json_and_rejects_half_body():
    import pytest
    from backend.app.rewrite import parse_output

    # 1) Truncated right after comment_insights (leaving trailing `,"`) -> full draft cleanly recovered!
    truncated_tail = (
        '{"title":"一家三口配医疗险，先保挣钱的",'
        '"cover":"家庭医疗险｜孩子先配还是大人先配？",'
        '"body":"第一段正文内容完整闭合。\\n\\n第二段结尾也很完整。",'
        '"publish_copy":"一家三口医疗险顺序看这篇就懂了 #家庭医疗险 #医疗险怎么买",'
        '"tags":["家庭医疗险","医疗险怎么买","未闭合标签'
    )
    parsed = parse_output(truncated_tail, 'viral-rewrite-writer')
    assert parsed['title'] == '一家三口配医疗险，先保挣钱的'
    assert parsed['cover'] == '家庭医疗险｜孩子先配还是大人先配？'
    assert parsed['body'].endswith('第二段结尾也很完整。')
    assert parsed['tags'] == ['家庭医疗险', '医疗险怎么买']

    truncated_comma_quote = (
        '{"title":"测试标题","body":"完整正文内容。","publish_copy":"发布文案","comment_insights":"洞察完整。","'
    )
    parsed2 = parse_output(truncated_comma_quote, 'viral-rewrite-writer')
    assert parsed2['title'] == '测试标题'
    assert parsed2['body'] == '完整正文内容。'
    assert parsed2['comment_insights'] == '洞察完整。'

    # 2) Truncated mid-body -> MUST raise ValueError (never accept half-written body!)
    truncated_mid_body = '{"title":"测试标题","body":"正文写到一半突然被截断了'
    with pytest.raises(ValueError, match='模型未按JSON格式返回'):
        parse_output(truncated_mid_body, 'viral-rewrite-writer')


def test_worker_auto_retries_truncated_mid_body_json_with_thinking_disabled(env, monkeypatch):
    import json
    import httpx
    import backend.app.worker as worker

    app, client, ip, _ = env
    app.state.enable_llm_routing = False
    assert client.put('/api/settings', json={'copywriting': {
        'enabled': True, 'base_url': 'https://api.apikey.fan/v1', 'model': 'deepseek-flash', 'api_key': 'sk-test',
    }}).is_success
    mat = client.post('/api/records/materials', json={
        'ip_id': ip['id'],
        'title': '一家三口健康风险不同，医疗险这样配才对',
        'body': '一家三口生病特点大不同，保障重点千万别配错！',
        'platform': '小红书',
        'status': 'pending_rewrite',
    }).json()

    seen_reqs: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode('utf-8'))
        seen_reqs.append(body)
        if len(seen_reqs) == 1:
            # First call truncated mid-body (cannot be salvaged directly -> must auto-retry with thinking disabled!)
            return httpx.Response(200, json={'choices': [{'finish_reason': 'length', 'message': {'content': '{"title":"一家三口医疗险","body":"正文刚写到一半'}}]}, request=request)
        return httpx.Response(200, json={'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps({
            'title': '一家三口医疗险这样配',
            'cover': '一家三口医疗险顺序',
            'body': '先把挣钱的大人保稳，再配孩子的小额住院医疗。',
            'publish_copy': '一家三口医疗险顺序看懂不踩坑 #家庭医疗险',
            'tags': ['#家庭医疗险'],
            'comment_insights': '高频关心先保大人还是孩子。',
            'fact_check': '以合同条款为准。',
            'extras': '',
        }, ensure_ascii=False)}}]}, request=request)

    mock_transport = httpx.MockTransport(handler)
    app.state.integration_transport = mock_transport
    orig_client = worker.httpx.Client
    monkeypatch.setattr(
        worker.httpx,
        'Client',
        lambda *a, **kw: orig_client(*a, **{**kw, 'transport': mock_transport}),
    )
    gen = client.post(f"/api/materials/{mat['id']}/writing", json={
        'writer_id': 'default:ip-writer-skill-builder',
        'writer_version': 1,
        'reference': '一家三口医疗险先保大人还是孩子？',
        'request_id': 'req-retry-truncated-json',
    })
    assert gen.status_code == 200, gen.text
    assert worker.run_once(app) is True
    job = client.get('/api/jobs/' + gen.json()['id']).json()
    assert job['status'] == 'completed' and job.get('draft_id')
    assert len(seen_reqs) == 2
    assert seen_reqs[0]['max_tokens'] >= 20000
    assert seen_reqs[0].get('reasoning_effort') == 'minimal'
    assert seen_reqs[1].get('thinking') == {'type': 'disabled'}
    assert 'reasoning_effort' not in seen_reqs[1]


def test_worker_retries_proxy_error_and_falls_back_to_direct(env, monkeypatch):
    import json
    import httpx
    import backend.app.worker as worker
    import backend.app.net_proxy as net_proxy

    app, client, ip, _ = env
    app.state.enable_llm_routing = False
    assert client.put('/api/settings', json={'copywriting': {
        'enabled': True, 'base_url': 'https://api.apikey.fan/v1', 'model': 'deepseek-flash', 'api_key': 'sk-test',
    }}).is_success
    mat = client.post('/api/records/materials', json={
        'ip_id': ip['id'],
        'title': '查出结节还能买，月缴十九块',
        'body': '甲状腺结节也能核保通过的医疗险思路',
        'platform': '抖音',
        'status': 'pending_rewrite',
    }).json()

    monkeypatch.setattr(net_proxy, 'system_proxy_url', lambda _url='': 'http://127.0.0.1:1082')
    used_proxies: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if len(used_proxies) == 1:
            raise httpx.ProxyError('503 Service Unavailable', request=request)
        return httpx.Response(200, json={'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps({
            'title': '查出结节还能买，月缴十九块',
            'cover': '结节核保思路',
            'body': '甲状腺结节二级以内也能通过智能核保拿到标准承保或除外承保。',
            'publish_copy': '查出结节别盲目投保，先看智能核保结论 #医疗险',
            'tags': ['#医疗险'],
            'comment_insights': '高频关心结节能否通过核保。',
            'fact_check': '核保结论以产品智能核保为准。',
            'extras': '',
        }, ensure_ascii=False)}}]}, request=request)

    mock_transport = httpx.MockTransport(handler)
    orig_client = worker.httpx.Client

    def tracking_client(*a, **kw):
        used_proxies.append(kw.get('proxy'))
        kw.pop('proxy', None)
        return orig_client(*a, **{**kw, 'transport': mock_transport})

    monkeypatch.setattr(worker.httpx, 'Client', tracking_client)
    gen = client.post(f"/api/materials/{mat['id']}/writing", json={
        'writer_id': 'default:ip-writer-skill-builder',
        'writer_version': 1,
        'reference': '查出结节后医疗险应该如何做智能核保？',
        'request_id': 'req-retry-proxy-503',
    })
    assert gen.status_code == 200, gen.text
    assert worker.run_once(app) is True
    job = client.get('/api/jobs/' + gen.json()['id']).json()
    assert job['status'] == 'completed' and job.get('draft_id')
    assert used_proxies == ['http://127.0.0.1:1082', None]


def test_hybrid_copywriting_stage1_deepseek_stage2_sonnet_with_json_fallback(env, monkeypatch):
    """Hybrid copywriting routes Stage-1 outline to deepseek-flash and Stage-2 off-script drafting to claude-sonnet-5-6."""
    app, client, ip, _ = env
    app.state.enable_llm_routing = True
    put_res = client.put('/api/settings', json={
        'model': {
            'enabled': True, 'base_url': 'https://api.apikey.fan/v1', 'model': 'gpt-6.2-sol', 'api_key': 'sk-main',
        },
        'copywriting': {
            'enabled': True,
            'base_url': 'https://api.apikey.fan/v1',
            'model': 'deepseek-flash',
            'api_key': 'sk-ds',
            'stage2_enabled': True,
            'stage2_base_url': 'https://api.apikey.fan/v1',
            'stage2_model': 'claude-sonnet-5-6',
            'stage2_api_key': 'sk-sonnet',
        },
    })
    assert put_res.is_success, put_res.text
    masked = put_res.json()['copywriting']
    assert masked['model'] == 'deepseek-flash'
    assert masked['stage2_enabled'] is True
    assert masked['stage2_model'] == 'claude-sonnet-5-6'
    assert masked['api_key_configured'] is True
    assert masked['stage2_api_key_configured'] is True
    assert 'stage2_api_key_encrypted' not in masked

    long_transcript = ('很多家长给孩子买少儿百万医疗，最容易忽略外购药和保证续保这两个核心条款。' * 16).strip()
    mat = client.post('/api/records/materials', json={
        'title': '少儿百万医疗怎么避坑',
        'body': '视频简介',
        'platform': '抖音',
        'author': '测评博主',
    }).json()
    assert client.patch(f"/api/records/materials/{mat['id']}", json={'status': 'pending_rewrite'}).is_success

    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        req = json.loads(request.content.decode('utf-8'))
        auth = request.headers.get('authorization', '')
        calls.append({'model': req.get('model'), 'auth': auth, 'max_tokens': req.get('max_tokens'), 'has_rf': 'response_format' in req})
        if req.get('model') == 'claude-sonnet-5-6' and 'response_format' in req:
            return httpx.Response(400, json={'error': {'message': 'response_format json_object unsupported'}}, request=request)
        if req.get('max_tokens', 0) <= 400:
            body = json.dumps({'route': 'B2', 'reason': '少儿医疗配置', 'audience_angle': '条款核查'}, ensure_ascii=False)
        elif req.get('max_tokens') == 2200:
            body = (
                '一、开场痛点：指出家长给孩子选医疗险常只看保额不看外购药和续保条件。\n'
                '二、核心拆解：第一项核查保证续保期限（占40%）；第二项核查院外特药清单与比例（占40%）；'
                '第三项核对免赔额与门诊衔接（占20%）。\n'
                '三、结尾落点：落回合同白纸黑字核对。'
            )
        else:
            body = json.dumps({
                'title': '给孩子配医疗险，先核对这两条',
                'cover': '少儿医疗别买偏',
                'body': '给小朋友配医疗险，真正拉开差距的从来不是几百万保额数字，而是能不能稳定续保和外购药报不报。' * 16,
                'publish_copy': '少儿百万医疗怎么选才不踩续保和外购药的坑？#少儿医疗险 #保险避坑',
                'tags': ['少儿医疗险', '保险避坑'],
                'comment_insights': '',
                'fact_check': '以产品条款与核保结论为准。',
                'extras': '',
            }, ensure_ascii=False)
        return httpx.Response(200, json={'choices': [{'message': {'content': body}}]}, request=request)

    mock_transport = httpx.MockTransport(handler)
    app.state.integration_transport = mock_transport
    orig_client = worker.httpx.Client
    monkeypatch.setattr(
        worker.httpx,
        'Client',
        lambda *a, **kw: orig_client(*a, **{**kw, 'transport': mock_transport}),
    )

    gen = client.post(f"/api/materials/{mat['id']}/writing", json={
        'writer_id': 'default:ip-writer-skill-builder',
        'writer_version': 1,
        'reference': long_transcript,
        'request_id': 'req-hybrid-ds-sonnet',
    })
    assert gen.is_success, gen.text
    assert worker.run_once(app) is True
    job = client.get('/api/jobs/' + gen.json()['id']).json()
    assert job['status'] == 'completed' and job.get('draft_id')

    stage1_calls = [c for c in calls if c['max_tokens'] == 2200]
    stage2_calls = [c for c in calls if c['model'] == 'claude-sonnet-5-6']
    assert stage1_calls and stage1_calls[0]['model'] == 'deepseek-flash' and 'sk-ds' in stage1_calls[0]['auth']
    assert len(stage2_calls) == 2
    assert stage2_calls[0]['has_rf'] is True and stage2_calls[1]['has_rf'] is False
    assert all('sk-sonnet' in c['auth'] for c in stage2_calls)

    saved = client.get(f"/api/drafts/{job['draft_id']}").json()
    assert saved['writing_strategy'].get('hybrid_two_stage') is True
    assert saved['writing_strategy'].get('stage1_model') == 'deepseek-flash'
    assert saved['writing_strategy'].get('stage2_model') == 'claude-sonnet-5-6'


