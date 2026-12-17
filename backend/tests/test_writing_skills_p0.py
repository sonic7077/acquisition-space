"""Comprehensive tests for Phase-1 (P0) integration of `gameworld-science-koubo`
and `writing-agent-pro`:
  1. 5-gate oral & insurance compliance checks + quantified anti-AI density + delivery pack
  2. 5-route koubo classifier & prompt skeleton injection (A/B1/B2/C/D/E)
  3. 7 anonymous insurance style packs + primary/secondary compatibility matrix enforcement
  4. Non-admin RBAC access to `/api/writing/skills-meta` and `/api/writing/classify-route`
"""
from __future__ import annotations

from fastapi.testclient import TestClient
import pytest

from backend.app.db import Record
from backend.app.main import create_app


@pytest.fixture()
def env(tmp_path):
    app = create_app(tmp_path)
    c = TestClient(app)
    assert c.post('/api/auth/login', json={'username': 'admin', 'password': 'admin'}).status_code == 200
    team = c.post('/api/teams', json={'name': '保险内容组'}).json()
    ip = c.post('/api/ips', json={'name': '保险规划主理人', 'team_id': team['id']}).json()
    return app, c, ip, team


def test_writing_skills_meta_and_non_admin_access(env):
    app, admin, ip, team = env
    meta_res = admin.get('/api/writing/skills-meta')
    assert meta_res.status_code == 200, meta_res.text
    meta = meta_res.json()
    assert meta['koubo_skill']['installed'] is True
    assert len(meta['koubo_skill']['routes']) == 7  # auto + A/B1/B2/C/D/E
    assert meta['style_pack_skill']['installed'] is True
    packs = meta['style_pack_skill']['packs']
    assert len(packs) == 7
    assert all(p['crystal_count'] >= 3 for p in packs)
    matrix = meta['style_pack_skill']['mix_matrix']
    assert matrix['行动清单教练型']['长期主义书信型'] == 'forbidden'
    assert matrix['家庭保险测评型']['保险小白教练型'] == 'ok'

    # Non-admin leader with `drafts` permission can access skills-meta & classify-route
    admin.post('/api/users', json={
        'username': 'p0_leader', 'name': '张伟', 'password': 'LeaderPassword123!',
        'role': 'leader', 'team_id': team['id'], 'ip_ids': [ip['id']],
    })
    with TestClient(app) as leader:
        assert leader.post('/api/auth/login', json={'username': 'p0_leader', 'password': 'LeaderPassword123!'}).status_code == 200
        assert leader.get('/api/writing/skills-meta').status_code == 200
        clf = leader.post('/api/writing/classify-route', json={'topic': '甲状腺结节3级还能买重疾险吗？'})
        assert clf.status_code == 200
        assert clf.json()['route'] == 'C'


def test_five_gate_review_checks_density_and_delivery_pack(env):
    _app, c, ip, _team = env
    # Trigger: semicolons, '核' in oral body, competitor brand, absolute promise,
    # unqualified '确诊即赔', suicide in critical illness, AI flip/step/elevate density, fake reaction
    body = (
        '很多人以为重疾险确诊即赔；其实核保很严，重疾险两年内自杀不赔。\n'
        '大家总问地球Online里的产品是不是一定赔，其实有人说它肯定能过。\n'
        '这不是价格问题，是认知问题。不是条款问题，是选择问题。不是产品问题，是思路问题。不在保额多少，是给付方式。\n'
        '本质上这就是配置问题，归根结底看免赔额和结节分级，很多人看到这里会愣一下。\n'
        '2026年保费一年3993元，癌症特药免疫靶向按50%报销，〔核〕请核对条款。'
    )
    res = c.post('/api/drafts/checks', json={
        'skill': 'original-video-writer',
        'title': '重疾险避坑指南',
        'body': body,
    })
    assert res.status_code == 200, res.text
    data = res.json()
    by_id = {chk['id']: chk for chk in data['checks']}

    # Overlap must remain the last check (invariant depended on by reference_restricted override)
    assert data['checks'][-1]['id'] == 'overlap'

    # 1. Oral hygiene check catches semicolon, '核', competitor brand, and exact rate
    oral = by_id['koubo_oral_hygiene']
    assert oral['passed'] is False
    assert oral['blocking'] is False
    assert oral['semicolon_count'] == 1
    assert oral['he_char_count'] >= 2
    assert 'body' in oral.get('cleaned_fields', {})
    assert '；' not in oral['cleaned_fields']['body']
    issue_types = {i['type'] for i in oral['issues']}
    assert {'口播标点', '口播禁字', '品牌隔离', '费率口径'} <= issue_types

    # 2. Insurance fact & compliance check catches promises, suicide misattribution, unqualified diagnosis pay, 〔核〕
    ins = by_id['insurance_fact_compliance']
    assert ins['passed'] is False
    assert ins['blocking'] is False
    ins_types = {i['type'] for i in ins['issues']}
    assert {'绝对化承诺', '举例归属', '概念限定', '待核实标记'} <= ins_types

    # 3. Quantified anti-AI density check
    anti = by_id['anti_ai_style']
    assert anti['passed'] is False
    assert anti['density_stats']['flip_count'] >= 4
    assert anti['density_stats']['step_word_count'] >= 3
    assert anti['density_stats']['elevate_count'] >= 2
    matched_texts = ' '.join(h['matched'] for h in anti['style_hits'])
    assert '翻转句式过密' in matched_texts
    assert '台阶词过密' in matched_texts
    assert '升维词过密' in matched_texts

    # 4. Delivery pack extracts verify_items & pronunciation_glossary & detected route
    pack = data['delivery_pack']
    assert pack['detected_route']['route'] == 'C'
    assert any('待核标记' == it['kind'] for it in pack['verify_items'])
    assert any('50%' in it['excerpt'] or '3993元' in it['excerpt'] for it in pack['verify_items'])
    terms = {g['term'] for g in pack['pronunciation_glossary']}
    assert {'给付', '结节', '重疾', '免赔额'} <= terms


def test_writing_context_injects_koubo_route_and_style_pack_and_blocks_forbidden_mix(env):
    app, c, ip, _team = env
    # 1. Oral script context with explicit A route + custom world name (sanitizes competitor brand if passed)
    ctx_a = c.post('/api/writing/context', json={
        'ip_id': ip['id'],
        'topic': '免赔额到底是什么？一口气讲清楚',
        'skill': 'original-video-writer',
        'koubo_route': 'A',
        'world_name': '守夜镇',
    })
    assert ctx_a.status_code == 200, ctx_a.text
    ca = ctx_a.json()
    assert ca['writing_strategy']['koubo']['route'] == 'A'
    assert ca['writing_strategy']['koubo']['world_name'] == '守夜镇'
    assert '守夜镇' in ca['prompt']
    assert '正文分号（；）必须为 0' in ca['prompt']

    # 2. Article context with valid 2-style mix (家庭保险测评型 + 保险小白教练型)
    ctx_wap = c.post('/api/writing/context', json={
        'ip_id': ip['id'],
        'topic': '康乐一生2026癌症特药金四处限制拆解',
        'skill': 'gzh-writer',
        'primary_style': '家庭保险测评型',
        'secondary_style': '保险小白教练型',
    })
    assert ctx_wap.status_code == 200, ctx_wap.text
    cw = ctx_wap.json()
    assert cw['writing_strategy']['style_pack']['primary_style'] == '家庭保险测评型'
    assert cw['writing_strategy']['style_pack']['secondary_style'] == '保险小白教练型'
    assert cw['writing_strategy']['style_pack']['mix_status'] == 'ok'
    assert len(cw['writing_strategy']['style_pack']['crystals_used']) >= 1
    assert '家庭保险测评型' in cw['prompt']
    assert '精选写法晶体骨架' in cw['prompt']

    # 3. Forbidden mix (行动清单教练型 + 长期主义书信型) is rejected with HTTP 422
    bad_mix = c.post('/api/writing/context', json={
        'ip_id': ip['id'],
        'topic': '家庭保障规划',
        'skill': 'moments-writer',
        'primary_style': '行动清单教练型',
        'secondary_style': '长期主义书信型',
    })
    assert bad_mix.status_code == 422
    assert '禁止混搭' in bad_mix.text

    # 4. Rewrite endpoint also accepts style pack mix and koubo route
    draft = c.post('/api/drafts', json={
        'ip_id': ip['id'],
        'skill': 'original-video-writer',
        'title': '康乐一生2026特药金限制',
        'body': '化疗放疗按30%，免疫靶向按50%。具体以条款为准。',
    }).json()
    rw = c.post(f"/api/drafts/{draft['id']}/rewrite/context", json={
        'version': draft['version'],
        'ip_id': ip['id'],
        'writer_id': 'default:gzh-writer',
        'writer_version': 1,
        'skill': 'gzh-writer',
        'primary_style': '家庭保险测评型',
        'secondary_style': '普通人理财陪伴型',
        'instructions': '拆解四处限制',
    })
    assert rw.status_code == 200, rw.text
    assert rw.json()['writing_strategy']['style_pack']['primary_style'] == '家庭保险测评型'
    assert rw.json()['writing_strategy']['style_pack']['secondary_style'] == '普通人理财陪伴型'
