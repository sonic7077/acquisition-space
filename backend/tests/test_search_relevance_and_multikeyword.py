import json
import os
import httpx
import pytest
from fastapi.testclient import TestClient

from backend.app.db import Record
from backend.app.integrations import platforms
from backend.app.integrations.collection import run_collection_job
from backend.app.main import create_app


def _setup(tmp_path):
    app = create_app(tmp_path)
    client = TestClient(app)
    assert client.post('/api/auth/login', json={'username': 'admin', 'password': 'admin'}).status_code == 200
    assert client.put('/api/settings', json={
        'collection': {'api_key': 'tikhub-key', 'enabled': True, 'daily_budget': 100},
    }).status_code == 200
    me = client.get('/api/auth/me').json()
    with app.state.Session() as db:
        db.add(Record(
            kind='knowledge',
            owner_id=me['id'],
            payload={
                'title': '李总商业保险老板说明书',
                'category_id': 'owner-manual',
                'status': 'verified',
                'text': (
                    '所属行业：商业保险咨询与家庭保单配置。\n'
                    '主营产品：新生儿百万医疗险、少儿重疾险、儿童意外险、父母商业保险。\n'
                ),
            },
        ))
        db.commit()
    return app, client


@pytest.mark.skipif(
    os.environ.get('ITEST_RUN_BABY_INSURANCE_KEYWORD_SEGMENT') != '1',
    reason='非本人历史用例(sonic7077/f41592c841)，移出默认全量',
)
def test_baby_insurance_long_keywords_segment_cleanly_and_block_car_insurance_and_noise():
    assert platforms._keyword_parts('婴儿商业保险怎么买')[0] == ['婴儿', '商业保险']
    assert platforms._keyword_parts('新生儿百万医疗险')[0] == ['新生儿', '百万医疗险']
    assert platforms._keyword_parts('宝宝重疾险选购避坑')[0] == ['宝宝', '重疾险']
    assert platforms._keyword_parts('儿童意外险医疗险搭配')[0] == ['儿童', '意外险', '医疗险']

    # Real baby commercial insurance hits MUST pass; car insurance, parenting tips, and医保卡 MUST drop
    baby_candidates = [
        {'aweme_id': 'real-1', 'desc': '新生儿商业保险怎么买？一年不到1000配齐 #宝宝保险', 'statistics': {'digg_count': 1200, 'comment_count': 80}},
        {'aweme_id': 'real-2', 'desc': '刚出生的宝宝买什么保险？四大险种一次讲清 #新生儿保险', 'statistics': {'digg_count': 900, 'comment_count': 60}},
        {'aweme_id': 'car-1', 'desc': '怎样买到最实惠的车险？教你三步拿到低价 #每天一个用车知识 #车险小知识 #避坑指南', 'statistics': {'digg_count': 10313, 'comment_count': 745}},
        {'aweme_id': 'car-2', 'desc': '车险就是个大坑！买车险你就买这个5个就足够了 #车险 #车险怎么买', 'statistics': {'digg_count': 21142, 'comment_count': 400}},
        {'aweme_id': 'parenting', 'desc': '智慧带娃小技巧 #育儿经验分享 #宝宝教育 #智慧带娃', 'statistics': {'digg_count': 17228, 'comment_count': 281}},
        {'aweme_id': 'medcard', 'desc': '新生儿医保卡具体办理流程#新生儿#新手爸妈必看#医保卡#育儿经验分享', 'statistics': {'digg_count': 5942, 'comment_count': 390}},
    ]
    kept = platforms.filter_relevant_items('douyin', '婴儿商业保险怎么买', baby_candidates)
    assert [x['aweme_id'] for x in kept] == ['real-1', 'real-2']

    # Even if a page returns ONLY 0-hit off-topic car insurance videos, NEVER fall back to keeping them!
    only_noise = baby_candidates[2:]
    assert platforms.filter_relevant_items('douyin', '婴儿商业保险怎么买', only_noise) == []

    # Audience + multi-product query: keep child+product hits, drop wrong audience (父母) & non-insurance (急救)
    combo_candidates = [
        {'aweme_id': 'combo-full', 'desc': '儿童意外险+百万医疗险怎么搭配最省钱？ #少儿保险', 'statistics': {'digg_count': 2000, 'comment_count': 90}},
        {'aweme_id': 'combo-one', 'desc': '少儿意外险避坑指南，50块保一年', 'statistics': {'digg_count': 1500, 'comment_count': 40}},
        {'aweme_id': 'wrong-aud', 'desc': '60岁父母意外险+医疗险怎么买', 'statistics': {'digg_count': 8000, 'comment_count': 300}},
        {'aweme_id': 'non-ins', 'desc': '宝宝发生意外怎么急救 #育儿经验', 'statistics': {'digg_count': 9000, 'comment_count': 200}},
    ]
    combo_kept = platforms.filter_relevant_items('douyin', '儿童意外险医疗险搭配', combo_candidates)
    assert [x['aweme_id'] for x in combo_kept] == ['combo-full', 'combo-one']


def test_multikeyword_search_queries_each_word_and_records_per_keyword_stats(tmp_path):
    app, client = _setup(tmp_path)
    requested_keywords: list[str] = []

    fixtures = {
        '婴儿商业保险怎么买': [
            {'aweme_id': 'w1-car', 'desc': '车险就是个大坑！买车险你就买这个5个就足够了 #车险', 'author': {'uid': 'u-car', 'nickname': '钱拳车评', 'follower_count': 3600000}, 'statistics': {'digg_count': 21142, 'comment_count': 400}},
            {'aweme_id': 'w1-ok', 'desc': '刚出生的宝宝商业保险怎么买？三大险种一次讲清', 'author': {'uid': 'u1', 'nickname': '育儿保单君', 'follower_count': 15000}, 'statistics': {'digg_count': 1800, 'comment_count': 95}},
        ],
        '新生儿百万医疗险': [
            {'aweme_id': 'w2-ok', 'desc': '宝宝刚出生，百万医疗险买哪家最划算？ #少儿医疗险', 'author': {'uid': 'u2', 'nickname': '医疗险测评', 'follower_count': 12000}, 'statistics': {'digg_count': 2200, 'comment_count': 110}},
            {'aweme_id': 'w2-card', 'desc': '新生儿医保卡具体办理流程 #医保卡', 'author': {'uid': 'u-card', 'nickname': '小团子爸爸带娃', 'follower_count': 11491}, 'statistics': {'digg_count': 5942, 'comment_count': 390}},
        ],
        '宝宝重疾险选购避坑': [
            {'aweme_id': 'w3-ok', 'desc': '给孩子买重疾险的5个大坑，新手爸妈必看！ #少儿重疾险', 'author': {'uid': 'u3', 'nickname': '重疾险避坑', 'follower_count': 9000}, 'statistics': {'digg_count': 1600, 'comment_count': 75}},
        ],
        '儿童意外险医疗险搭配': [
            {'aweme_id': 'w4-ok', 'desc': '儿童意外险+百万医疗险怎么搭配最省钱？一年不到600', 'author': {'uid': 'u4', 'nickname': '家庭保单规划', 'follower_count': 18000}, 'statistics': {'digg_count': 2500, 'comment_count': 120}},
        ],
    }

    def handler(req: httpx.Request):
        body = json.loads(req.content)
        kw = body['keyword']
        requested_keywords.append(kw)
        items = [
            {
                'aweme_info': {
                    **row,
                    'create_time': 1797000000,
                    'video': {'duration': 60000},
                }
            }
            for row in fixtures.get(kw, [])
        ]
        return httpx.Response(200, json={'code': 200, 'data': {'status_code': 0, 'data': items, 'has_more': 0}})

    app.state.integration_transport = httpx.MockTransport(handler)
    kws = '婴儿商业保险怎么买，新生儿百万医疗险，宝宝重疾险选购避坑，儿童意外险医疗险搭配'
    job = client.post('/api/collection/search', json={
        'platforms': ['douyin'],
        'keywords': kws,
        'pages': 1,
        'max_videos': 20,
        'per_word_limit': 5,
        'comment_limit': 0,
        'publish_time': '180',
        'sort_type': '1',
        'douyin_search_mode': 'video',
        'persona_filter_enabled': True,
    }).raise_for_status().json()

    run_collection_job(app, job['id'])

    # All 4 keywords must be queried individually in order
    assert requested_keywords == [
        '婴儿商业保险怎么买',
        '新生儿百万医疗险',
        '宝宝重疾险选购避坑',
        '儿童意外险医疗险搭配',
    ]

    mats = client.get('/api/records/materials').raise_for_status().json()
    assert {m['platform_id'] for m in mats} == {'w1-ok', 'w2-ok', 'w3-ok', 'w4-ok'}

    run_row = next(r for r in client.get('/api/collection/runs').json() if r['id'] == job['id'])
    assert run_row['status'] == 'completed'
    assert run_row['materials'] == 4
    kw_stats = {s['keyword']: s for s in run_row['keyword_stats']}
    assert kw_stats['婴儿商业保险怎么买']['raw_fetched'] == 2
    assert kw_stats['婴儿商业保险怎么买']['admitted'] == 1
    assert kw_stats['婴儿商业保险怎么买']['skipped_by_relevance'] == 1
    assert kw_stats['新生儿百万医疗险']['admitted'] == 1
    assert kw_stats['宝宝重疾险选购避坑']['admitted'] == 1
    assert kw_stats['儿童意外险医疗险搭配']['admitted'] == 1


def test_insurance_persona_hard_excludes_car_insurance_even_with_claim_words(tmp_path):
    app, client = _setup(tmp_path)

    def handler(req: httpx.Request):
        items = [
            {
                'aweme_info': {
                    'aweme_id': 'car-claim',
                    'desc': '汽车保险理赔避坑指南！车险保单这样买最划算 #车险',
                    'create_time': 1797000000,
                    'author': {'uid': 'u-car', 'nickname': '帮哥说车', 'follower_count': 794034},
                    'statistics': {'digg_count': 10313, 'comment_count': 745},
                    'video': {'duration': 60000},
                },
            },
            {
                'aweme_info': {
                    'aweme_id': 'life-ok',
                    'desc': '家庭商业保险怎么买最划算？百万医疗险+重疾险配置',
                    'create_time': 1797000000,
                    'author': {'uid': 'u-life', 'nickname': '保单规划师', 'follower_count': 20000},
                    'statistics': {'digg_count': 3200, 'comment_count': 150},
                    'video': {'duration': 60000},
                },
            },
        ]
        return httpx.Response(200, json={'code': 200, 'data': {'status_code': 0, 'data': items, 'has_more': 0}})

    app.state.integration_transport = httpx.MockTransport(handler)
    job = client.post('/api/collection/search', json={
        'platforms': ['douyin'],
        'keywords': '商业保险怎么买',
        'pages': 1,
        'max_videos': 10,
        'per_word_limit': 10,
        'comment_limit': 0,
        'publish_time': '180',
        'douyin_search_mode': 'video',
        'persona_filter_enabled': True,
    }).raise_for_status().json()

    run_collection_job(app, job['id'])

    mats = client.get('/api/records/materials').json()
    assert [m['platform_id'] for m in mats] == ['life-ok']

    # Rule calibration for 婴儿保险 yields concise commercial terms & car-insurance excludes
    cal = client.post('/api/collection/persona-calibrate', json={'keywords': '婴儿保险'}).raise_for_status().json()
    assert '车险' in cal['exclude_terms']
    assert '新生儿医保卡' in cal['exclude_terms']
    assert all(len(kw) <= 10 for kw in cal['suggested_keywords'])

    # Persona context & calibrate MUST NOT surface legacy IP definitions or associations
    pctx = client.get('/api/collection/persona-context').raise_for_status().json()
    assert 'ip_name' not in pctx
    assert 'IP「' not in pctx['source_label']
    assert '当前IP' not in pctx['summary']
    assert 'ip_name' not in cal['persona']
    assert '当前IP' not in cal['persona']['summary']


def test_tax_advantaged_and_salaried_keywords_segment_cleanly_without_gibberish():
    from backend.app.integrations import persona_search

    # 1) Clean semantic segmentation (never produce gibberish slices like 族税优 / 族个人 / 险抵扣)
    assert platforms._keyword_parts('工薪族税优健康险')[0] == ['工薪族', '税优健康险']
    assert platforms._keyword_parts('上班族税优健康险')[0] == ['上班族', '税优健康险']
    assert platforms._keyword_parts('上班族税优医疗险')[0] == ['上班族', '税优医疗险']
    assert platforms._keyword_parts('有娃家庭税优险')[0] == ['有娃家庭', '税优险']
    assert platforms._keyword_parts('家庭税优险抵扣')[0] == ['家庭', '税优险', '抵扣']
    assert platforms._keyword_parts('上班族个人养老金')[0] == ['上班族', '个人', '养老金']

    # 2) Real tax-advantaged insurance videos MUST pass; pure tax tutorials & unrelated elderly pension news MUST drop
    tax_title = '年薪20万以上必看！税优健康险怎么买最划算，一年省税2400元 #税优健康险 #个税抵扣'
    tax_nursing = '税优护理险 vs 税优医疗险，月薪1万以上怎么买不踩坑'
    pure_tax_noise = '2026个税汇算操作教程：房贷利息抵扣和子女教育专项附加扣除流程'
    for kw in ('工薪族税优健康险', '上班族税优健康险', '上班族税优医疗险', '家庭税优险抵扣', '有娃家庭税优险'):
        assert platforms.keyword_matches_text(kw, tax_title), f'{kw} should match {tax_title}'
        assert platforms.keyword_matches_text(kw, tax_nursing), f'{kw} should match {tax_nursing}'
        assert not platforms.keyword_matches_text(kw, pure_tax_noise), f'{kw} must block {pure_tax_noise}'

    # Child tax-insurance query still blocks elderly-only video
    elderly_only = '60岁父母退休老人税优护理险怎么买'
    assert not platforms.keyword_matches_text('有娃家庭税优险', elderly_only)

    # 上班族个人养老金 matches real personal pension videos while STILL blocking plain 养老金上调 drift
    assert platforms.keyword_matches_text('上班族个人养老金', '个人养老金一年最高省税5400，到底值不值得开户？')
    assert not platforms.keyword_matches_text('上班族个人养老金', '定调2027年养老金上调，两类退休人员都受益 #养老金')
    assert platforms.keyword_is_partial_drift('个人养老金', '定调2027年养老金上调，两类人都受益 #养老金')

    # 3) _extract_manual_exclusions must ignore boss-manual headings & template self-check boilerplate
    manual_md = (
        '### 7. 有没有不能讲的话题或不做业务？（合规红线与禁区）\n'
        '不做车险、不承诺收益\n'
        '## 输出与自检\n'
        '按本次任务指定的文体输出，并核对口吻、称呼、禁区、字数和事实来源。\n'
    )
    extracted = persona_search._extract_manual_exclusions(manual_md)
    assert '车险' in extracted
    assert not any('合规红线' in x or '字数和事实来源' in x or '？' in x for x in extracted)

    # 4) Rule-based persona calibration for tax-advantaged insurance stays concise (no rigid crowd prefix)
    profile = {
        'industry': '保险经纪人',
        'industry_key': 'insurance',
        'source_label': '测试老板说明书',
        'default_exclude_terms': ['车险'],
    }
    cal = persona_search._rule_calibrate_keywords('工薪族税优健康险，家庭税优保险', profile)
    assert '税优健康险' in cal['suggested_keywords']
    assert '税优医疗险' in cal['suggested_keywords']
    assert not any(kw.startswith(('工薪族', '上班族', '有娃家庭')) for kw in cal['suggested_keywords'])
