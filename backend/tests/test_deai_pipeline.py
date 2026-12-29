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
