"""Comprehensive tests for Phase-2 (P1 + P2) Writing Evolution:
  - P1-1: Approved final-draft loop -> >=5 threshold -> preference distillation -> zero re-distill -> prompt injection -> user isolation
  - P1-2: 38-topic 12,170-article corpus summary -> authorized corpus upload -> sanitized on-demand crystal distillation -> prompt injection
  - P2-1: 16-dim Style DNA + 6-axis radar -> personal custom style pack -> skills-meta & writing context integration
  - P2-2: TTS pronunciation calibration -> MiniMax `pronunciation_dict.tone` + fallback + `/api/assets/pixel` telemetry
"""
from __future__ import annotations

import json
import httpx
from fastapi.testclient import TestClient
import pytest

from backend.app.integrations.minimax_tts import MiniMaxTTSClient
from backend.app.integrations.writing_skills import prepare_tts_pronunciation
from backend.app.main import create_app


@pytest.fixture()
def env(tmp_path):
    app = create_app(tmp_path)
    admin = TestClient(app)
    assert admin.post('/api/auth/login', json={'username': 'admin', 'password': 'admin'}).status_code == 200
    team = admin.post('/api/teams', json={'name': '进化测试组'}).json()
    ip = admin.post('/api/ips', json={'name': '家庭保障主理人', 'team_id': team['id']}).json()
    admin.post('/api/users', json={
        'username': 'evo_leader', 'name': '张伟', 'password': 'LeaderPassword123!',
        'role': 'leader', 'team_id': team['id'], 'ip_ids': [ip['id']],
    })
    leader = TestClient(app)
    assert leader.post('/api/auth/login', json={'username': 'evo_leader', 'password': 'LeaderPassword123!'}).status_code == 200
    return app, admin, leader, ip, team


def test_p1_final_draft_five_threshold_distillation_injection_and_isolation(env):
    _app, admin, leader, ip, _team = env

    # Approve 5 drafts under leader account (skill: gzh-writer -> style_key: 公众号通用)
    for idx in range(1, 6):
        draft = leader.post('/api/drafts', json={
            'ip_id': ip['id'],
            'skill': 'gzh-writer',
            'title': f'家庭医疗险避坑要点第{idx}讲',
            'body': f'你先看条款边界。第一，免赔额和报销范围必须核对。第{idx}条案例是30万保额对应15万特药。具体以保险条款为准。',
        }).json()
        app_res = leader.post(f"/api/drafts/{draft['id']}/approve", json={'version': draft['version'], 'confirm_warnings': True})
        assert app_res.status_code == 200, app_res.text
        loop = app_res.json()['final_draft_loop']
        assert loop['style_key'] == '公众号通用'
        assert loop['undistilled_count'] == idx
        assert loop['distill_ready'] is (idx >= 5)

    # Leader status shows ready_styles contains 公众号通用; Admin sees ZERO of leader's drafts (strict isolation)
    st_leader = leader.get('/api/writing/preferences/status').json()
    assert '公众号通用' in st_leader['ready_styles']
    st_admin = admin.get('/api/writing/preferences/status').json()
    assert st_admin['total_final_drafts'] == 0

    # Distill preferences for leader
    dist = leader.post('/api/writing/preferences/distill', json={'style_key': '公众号通用'})
    assert dist.status_code == 200, dist.text
    d = dist.json()
    assert d['batch']['draft_count'] == 5
    assert d['preference']['distilled_count'] == 5
    assert len(d['preference']['stable_preferences']) >= 1

    # Re-distilling the same style with 0 new drafts is rejected (never re-distill!)
    again = leader.post('/api/writing/preferences/distill', json={'style_key': '公众号通用'})
    assert again.status_code == 422

    # Subsequent writing context for leader automatically injects distilled personal preferences
    ctx_leader = leader.post('/api/writing/context', json={
        'ip_id': ip['id'],
        'topic': '百万医疗险续保规则拆解',
        'skill': 'gzh-writer',
    }).json()
    assert '个人历史定稿蒸馏偏好' in ctx_leader['prompt']
    assert '公众号通用' in ctx_leader['writing_strategy']['user_preferences']

    # Admin's writing context does NOT leak leader's preferences
    ctx_admin = admin.post('/api/writing/context', json={
        'ip_id': ip['id'],
        'topic': '百万医疗险续保规则拆解',
        'skill': 'gzh-writer',
    }).json()
    assert '个人历史定稿蒸馏偏好' not in ctx_admin['prompt']


def test_p1_corpus_38_topic_index_upload_and_sanitized_crystal_distillation(env):
    _app, _admin, leader, ip, _team = env
    idx_res = leader.get('/api/writing/corpus/index')
    assert idx_res.status_code == 200, idx_res.text
    summary = idx_res.json()['summary']
    assert summary['total_articles'] >= 12000
    assert summary['topic_rule_count'] == 38
    assert '家庭保险测评型' in summary['by_style_pack']

    # Upload authorized sample markdown with PII to verify sanitization during distillation
    sample_md = (
        '为什么买高端医疗险不能只看住院报销比例？\n\n'
        '第一，先看医院范围是否包含特需部与国际部。第二，看免赔额和外购药清单。\n'
        '联系我微信 wxid_secret_999 或拨打 13812345678 领取资料 https://private.example.com/abc 。\n'
        '最后记住，具体以合同条款和实际情况为准。'
    ).encode('utf-8')
    up = leader.post(
        '/api/writing/corpus/upload',
        data={'style_pack': '家庭保险测评型'},
        files={'files': ('高端医疗险测评样本.md', sample_md, 'text/markdown')},
    )
    assert up.status_code == 200, up.text
    assert up.json()['saved'] == 1

    # Distill crystal on demand for 高端医疗险
    cr_res = leader.post('/api/writing/crystals/distill', json={
        'style_pack': '家庭保险测评型',
        'topic': '高端医疗险特需部与外购药限制',
        'max_sources': 2,
    })
    assert cr_res.status_code == 200, cr_res.text
    items = cr_res.json()['items']
    assert len(items) >= 1
    crystal_text = items[0]['text']
    # PII and URLs must NEVER leak into distilled crystal
    assert '13812345678' not in crystal_text
    assert 'wxid_secret_999' not in crystal_text
    assert 'private.example.com' not in crystal_text

    # Distilled crystal automatically feeds into writing context
    ctx = leader.post('/api/writing/context', json={
        'ip_id': ip['id'],
        'topic': '高端医疗险特需部怎么选',
        'skill': 'gzh-writer',
        'primary_style': '家庭保险测评型',
    }).json()
    assert '精选写法晶体骨架' in ctx['prompt']


def test_p2_style_dna_radar_and_custom_style_pack_isolation(env):
    _app, admin, leader, ip, _team = env
    dna = leader.post('/api/writing/style-dna/analyze', json={
        'name': '冷静保单审计型',
        'domain': '高端医疗与家庭保障',
        'samples': [
            '买保险别先问哪款最好。先问这笔钱出事时能不能拿到手。第一看免赔额，第二看外购药目录，第三看续保条件。以30万保额为例，化疗放疗按30%算就是9万。',
            '我见过很多家庭每年交2万元保费，真住院才发现特需部不在报销范围。建议今天就把手里的保单拿出来逐项核对三件事：保什么、不保什么、怎么赔。',
        ],
    })
    assert dna.status_code == 200, dna.text
    rep = dna.json()
    radar = rep['radar_scores']
    assert set(radar.keys()) == {'真实性', '权力姿态', '情感浓度', '逻辑严密', '具体细节', '行动导向'}
    assert all(1 <= v <= 10 for v in radar.values())
    assert rep['sentence_stats']['avg_sentence_len'] > 0

    # Save as personal custom style pack
    saved = leader.post('/api/writing/style-packs/custom', json={
        'name': '冷静保单审计型',
        'domain': '高端医疗与家庭保障',
        'tagline': rep['suggested_recipe']['tagline'],
        'opening': rep['suggested_recipe']['opening'],
        'rhetoric': rep['suggested_recipe']['rhetoric'],
        'taboo': rep['suggested_recipe']['taboo'],
        'recipe': rep['suggested_recipe']['recipe_markdown'],
        'radar_scores': radar,
    })
    assert saved.status_code == 200, saved.text

    # Leader sees custom style pack in skills-meta; Admin does NOT (strict isolation)
    meta_leader = leader.get('/api/writing/skills-meta').json()
    assert any(p['name'] == '冷静保单审计型' and p.get('is_custom') for p in meta_leader['style_pack_skill']['packs'])
    meta_admin = admin.get('/api/writing/skills-meta').json()
    assert not any(p['name'] == '冷静保单审计型' for p in meta_admin['style_pack_skill']['packs'])

    # Custom style pack works directly in writing context
    ctx = leader.post('/api/writing/context', json={
        'ip_id': ip['id'],
        'topic': '保单年检三步法',
        'skill': 'gzh-writer',
        'primary_style': '冷静保单审计型',
        'secondary_style': '家庭保险测评型',
    })
    assert ctx.status_code == 200, ctx.text
    assert '冷静保单审计型' in ctx.json()['prompt']


def test_p2_tts_pronunciation_calibration_minimax_and_pixel_status(env):
    _app, _admin, leader, ip, _team = env
    text = '定额给付型重疾险针对甲状腺结节和癌症特药靶向治疗怎么赔？保额和趸交怎么选？'
    pron = prepare_tts_pronunciation(text)
    assert pron['hit_count'] >= 5
    assert '给付/(ji3)(fu4)' in pron['minimax_tone_rules']
    assert '结节/(jie2)(jie2)' in pron['minimax_tone_rules']
    assert '趸交/(dun3)(jiao1)' in pron['minimax_tone_rules']

    # MiniMaxTTSClient injects pronunciation_dict.tone and gracefully falls back if proxy rejects it
    seen_payloads: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode('utf-8'))
        seen_payloads.append(body)
        if len(seen_payloads) == 1:
            # First call includes pronunciation_dict
            assert 'pronunciation_dict' in body
            assert '给付/(ji3)(fu4)' in body['pronunciation_dict']['tone']
            return httpx.Response(200, json={'base_resp': {'status_code': 2013, 'status_msg': 'unsupported field'}})
        # Fallback retry succeeds cleanly without pronunciation_dict
        assert 'pronunciation_dict' not in body
        return httpx.Response(200, json={'base_resp': {'status_code': 0}, 'data': {'audio': b'FAKEAUDIO'.hex()}})

    client = MiniMaxTTSClient('sk-test-minimax', transport=httpx.MockTransport(handler), sleep=lambda _s: None)
    out_bytes = client.synthesize_audio_bytes('定额给付型重疾险与结节说明', 'male-qn-qingse')
    assert out_bytes == b'FAKEAUDIO'
    assert len(seen_payloads) == 2

    # `/api/assets/pixel` exposes pronunciation_calibration for approved draft
    draft = leader.post('/api/drafts', json={
        'ip_id': ip['id'],
        'skill': 'original-video-writer',
        'title': '结节与给付型重疾险',
        'body': text,
    }).json()
    leader.post(f"/api/drafts/{draft['id']}/approve", json={'version': draft['version'], 'confirm_warnings': True})
    px = leader.get(f"/api/assets/pixel?draft_id={draft['id']}&version={draft['version']}")
    assert px.status_code == 200, px.text
    cal = px.json()['pronunciation_calibration']
    assert cal['hit_count'] >= 5
    assert any(g['term'] == '给付' and g['reading'] == 'jǐ fù' for g in cal['glossary'])
