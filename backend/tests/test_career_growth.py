"""Tests for 4-tier career stages, tiered Boss Manual templates, Q5 hot questions, and growth auto-upgrade."""
from fastapi.testclient import TestClient

from backend.app.db import Record
from backend.app.main import create_app


def _setup(tmp_path):
    app = create_app(tmp_path)
    admin = TestClient(app)
    assert admin.post('/api/auth/login', json={'username': 'admin', 'password': 'admin'}).is_success
    team = admin.post('/api/teams', json={'name': '新人成长组'}).json()
    ip = admin.post('/api/ips', json={'name': '保险新人IP', 'team_id': team['id']}).json()
    assert admin.post('/api/users', json={
        'username': 'rookie1',
        'name': '小林',
        'role': 'leader',
        'team_id': team['id'],
        'ip_ids': [ip['id']],
        'password': 'Rookie-123456!',
    }).status_code == 200
    rookie = TestClient(app)
    return app, admin, rookie, team, ip


def test_login_stage_selection_and_tiered_boss_manual(tmp_path):
    app, _admin, rookie, _team, ip = _setup(tmp_path)

    # 1. Public stages endpoint exposes 4 ordered tiers
    stages_res = rookie.get('/api/career/stages')
    assert stages_res.status_code == 200
    stages = stages_res.json()['stages']
    assert [s['id'] for s in stages] == ['novice', 'rising', 'veteran', 'master']
    assert [s['label'] for s in stages] == ['初出茅庐', '渐入佳境', '久经打拼', '独当一面']
    assert [len(s['required_indices']) for s in stages] == [4, 5, 6, 6]

    # 2. Login choosing 'novice' persists initial stage
    login_res = rookie.post('/api/auth/login', json={
        'username': 'rookie1',
        'password': 'Rookie-123456!',
        'career_stage': 'novice',
    })
    assert login_res.status_code == 200, login_res.text
    career = login_res.json()['career']
    assert career['stage'] == 'novice'
    assert career['label'] == '初出茅庐'
    assert career['chosen'] is True

    # Re-login without career_stage preserves previously saved stage
    relogin = rookie.post('/api/auth/login', json={'username': 'rookie1', 'password': 'Rookie-123456!'})
    assert relogin.status_code == 200
    assert relogin.json()['career']['stage'] == 'novice'

    # 3. Reference endpoint adapts Q1 wording and required count for novice vs veteran
    ref_novice = rookie.get('/api/writers/reference?career_stage=novice').json()
    assert ref_novice['required_indices'] == [0, 1, 4, 7]
    assert '无需年限和历史案例' in ref_novice['questions'][0]

    ref_vet = rookie.get('/api/writers/reference?career_stage=veteran').json()
    assert ref_vet['required_indices'] == [0, 1, 2, 4, 6, 7]
    assert '年限' in ref_vet['questions'][0]

    # 4. Novice user can generate Boss Manual with ONLY 4 core answers (no years/case history)
    novice_answers = [''] * 12
    novice_answers[0] = '保险条款翻译官，专注帮新手爸妈避坑百万医疗险和重疾险'
    novice_answers[1] = '28-36 岁第一次给宝宝和家庭买保险的新手爸妈，怕看不懂条款花冤枉钱'
    novice_answers[4] = '百万医疗和惠民保有什么区别？预算 5000 一家三口怎么买？'
    novice_answers[7] = '真诚平视、说大白话。原话：“没写进合同的承诺，咱们一律别轻信。”'

    gen_res = rookie.post('/api/writers/generate', json={
        'name': '小林',
        'industry': '保险与家庭保障',
        'career_stage': 'novice',
        'answers': novice_answers,
    })
    assert gen_res.status_code == 200, gen_res.text
    writer = gen_res.json()
    assert writer['status'] == 'active'
    assert writer['career_stage'] == 'novice'
    assert '初出茅庐' in writer['skill_text']
    assert '当前资历阶段与口吻边界' in writer['skill_text']
    assert '不编造从业年限' in writer['skill_text']  # safe default Q7 applied

    # Same 4 answers should fail under veteran (requires 6 items)
    vet_fail = rookie.post('/api/writers/generate', json={
        'name': '老手校验',
        'industry': '保险与家庭保障',
        'career_stage': 'veteran',
        'answers': novice_answers,
    })
    assert vet_fail.status_code == 422

    # 5. Hot questions pulls from real leads when available
    mat = rookie.post('/api/records/materials', json={
        'title': '父母医疗险对比', 'body': '测试素材', 'ip_id': ip['id'], 'platform': '抖音',
    }).json()
    for body_text in (
        '请问 60 岁父母有高血压还能买百万医疗险吗？',
        '预算 4000 给爸妈买防癌医疗险怎么选划算？',
        '体检查出肺结节健康告知怎么填才不会被拒赔？',
    ):
        r = rookie.post('/api/records/leads', json={
            'ip_id': ip['id'], 'material_id': mat['id'], 'title': '客户咨询', 'body': body_text, 'likes': 15,
        })
        assert r.status_code == 200, r.text

    hot = rookie.get('/api/writers/hot-questions?industry=保险').json()
    assert hot['real_lead_count'] >= 3
    assert hot['source'] == 'leads'
    assert any('高血压' in q for q in hot['questions'])


def test_content_growth_analysis_and_auto_upgrade_from_novice_to_veteran(tmp_path):
    app, _admin, rookie, _team, ip = _setup(tmp_path)
    assert rookie.post('/api/auth/login', json={
        'username': 'rookie1', 'password': 'Rookie-123456!', 'career_stage': 'novice',
    }).is_success
    me_id = rookie.get('/api/auth/me').json()['id']

    # Create initial novice boss manual
    novice_answers = [''] * 12
    novice_answers[0] = '新手保险条款拆解员，专注百万医疗险避坑'
    novice_answers[1] = '给父母买保险的上班族'
    novice_answers[4] = '百万医疗险怎么选？'
    novice_answers[7] = '真诚实在，原话：“先把条款看明白再掏钱。”'
    writer = rookie.post('/api/writers/generate', json={
        'name': '小林',
        'industry': '保险与家庭保障',
        'career_stage': 'novice',
        'answers': novice_answers,
    }).json()

    # Before participating in enough content, cannot upgrade yet
    before = rookie.get('/api/career/profile').json()
    assert before['stage'] == 'novice'
    assert before['can_upgrade'] is False
    assert before['next_stage'] == 'rising'

    # Simulate real user participation: 4 approved drafts (with manual edits), 2 assets, materials & knowledge
    with app.state.Session.begin() as db:
        for i in range(4):
            db.add(Record(kind='drafts', ip_id=ip['id'], owner_id=me_id, payload={
                'title': f'给60岁父母配百万医疗险和重疾险避坑指南第{i + 1}篇',
                'body': '先把父母医保和体检报告拿出来核对，再看百万医疗险免赔额和续保条款。别听口头承诺，一切以合同白纸黑字为准。',
                'status': 'approved',
                'approved_version': 2,
                'version': 2,
                'history': [{'version': 1, 'body': '原始草稿正文，未修改。'}],
            }))
        for i in range(2):
            db.add(Record(kind='assets', ip_id=ip['id'], owner_id=me_id, payload={
                'title': f'百万医疗险口播视频{i + 1}', 'status': 'ready',
            }))

    # Now internal analysis detects earned upgrade to 'rising'
    analysis = rookie.post('/api/career/analyze', json={'use_llm': False}).json()
    assert analysis['stage'] == 'novice'
    assert analysis['can_upgrade'] is True
    assert analysis['recommended_stage'] == 'rising'
    assert analysis['metrics']['drafts_approved'] == 4
    assert analysis['metrics']['manual_edits_count'] == 4
    assert any('百万医疗险' in t for t in analysis['top_topics'])
    assert analysis['upgrade_proposal']['target_stage'] == 'rising'
    assert '0' in analysis['upgrade_proposal']['suggested_answers']

    # Apply upgrade and regenerate upgraded Boss Manual
    applied = rookie.post('/api/career/apply-upgrade', json={
        'target_stage': 'rising',
        'writer_id': writer['id'],
        'expected_version': writer['version'],
        'answers_patch': {
            '0': analysis['upgrade_proposal']['suggested_answers']['0'],
            '2': '家庭基础保障规划、父母医疗险对比与核保预审，预算 5000–15000 元/年',
            '3': analysis['upgrade_proposal']['suggested_answers']['3'],
        },
        'regenerate_manual': True,
    })
    assert applied.status_code == 200, applied.text
    res_body = applied.json()
    assert res_body['profile']['stage'] == 'rising'
    assert res_body['profile']['label'] == '渐入佳境'
    assert len(res_body['profile']['stage_history']) >= 2
    assert res_body['writer']['career_stage'] == 'rising'
    assert '渐入佳境' in res_body['writer']['skill_text']


def test_koubo_route_locked_before_lv2_and_unlocked_at_lv2(tmp_path):
    app, _admin, rookie, _team, ip = _setup(tmp_path)
    assert rookie.post('/api/auth/login', json={
        'username': 'rookie1', 'password': 'Rookie-123456!', 'career_stage': 'novice',
    }).is_success
    me_id = rookie.get('/api/auth/me').json()['id']

    novice_answers = [''] * 12
    novice_answers[0] = '新手条款翻译官'
    novice_answers[1] = '新手爸妈'
    novice_answers[4] = '百万医疗怎么买？'
    novice_answers[7] = '大白话沟通'
    writer = rookie.post('/api/writers/generate', json={
        'name': '小林', 'industry': '保险与家庭保障', 'career_stage': 'novice', 'answers': novice_answers,
    }).json()

    with app.state.Session.begin() as db:
        draft = Record(kind='drafts', ip_id=ip['id'], owner_id=me_id, payload={
            'title': '给爸妈买医疗险避坑',
            'body': '先看免赔额和续保条款，再看预算。',
            'reference': '对标逐字稿：先核对父母医保和体检报告再选百万医疗险。',
            'status': 'pending',
            'version': 1,
            'history': [],
        })
        db.add(draft)
        db.flush()
        draft_id = draft.id

    payload = {
        'version': 1,
        'writer_id': writer['id'],
        'writer_version': writer['version'],
        'skill': 'viral-rewrite-writer',
        'reference': '对标逐字稿：先核对父母医保和体检报告再选百万医疗险。',
        'transcript_confirmed': True,
        'koubo_route': 'A',
        'world_name': '测试世界镇',
    }

    # Under Lv.1 novice, manual koubo_route='A' & world_name are locked to system auto-decision
    locked_ctx = rookie.post(f'/api/drafts/{draft_id}/rewrite/context', json=payload)
    assert locked_ctx.status_code == 200, locked_ctx.text
    locked_body = locked_ctx.json()
    assert locked_body.get('strategy_routing_pending', {}).get('mode') == 'koubo'
    assert locked_body.get('strategy_routing_pending', {}).get('world_name') == ''
    assert locked_body['writing_strategy']['koubo']['auto_detected'] is True

    # After moving to Lv.2 rising, manual koubo_route='A' & world_name are unlocked
    assert rookie.put('/api/career/stage', json={'stage': 'rising'}).status_code == 200
    unlocked_ctx = rookie.post(f'/api/drafts/{draft_id}/rewrite/context', json=payload)
    assert unlocked_ctx.status_code == 200, unlocked_ctx.text
    unlocked_body = unlocked_ctx.json()
    assert unlocked_body['writing_strategy']['koubo']['route'] == 'A'
    assert unlocked_body['writing_strategy']['koubo']['auto_detected'] is False
    assert '测试世界镇' in unlocked_body['prompt']


def test_login_gate_requires_stage_without_boss_manual_and_auto_evaluates_existing_manual(tmp_path):
    app, admin, rookie, team, ip = _setup(tmp_path)

    # 1. Account with NO Boss Manual clicking login without career_stage is blocked with 428
    blocked = rookie.post('/api/auth/login', json={
        'username': 'rookie1',
        'password': 'Rookie-123456!',
        'enforce_career_stage': True,
    })
    assert blocked.status_code == 428, blocked.text
    detail = blocked.json()['detail']
    assert detail['code'] == 'CAREER_STAGE_REQUIRED'
    assert 'session' not in blocked.cookies

    # 2. Selecting a career_stage on login succeeds immediately
    ok_pick = rookie.post('/api/auth/login', json={
        'username': 'rookie1',
        'password': 'Rookie-123456!',
        'career_stage': 'novice',
        'enforce_career_stage': True,
    })
    assert ok_pick.status_code == 200, ok_pick.text
    assert ok_pick.json()['career']['stage'] == 'novice'

    # 3. Account that ALREADY has an active Boss Manual (e.g. 9 years, 600+ families) with no prior career record
    assert admin.post('/api/users', json={
        'username': 'vet1',
        'name': '张总',
        'role': 'leader',
        'team_id': team['id'],
        'ip_ids': [ip['id']],
        'password': 'Veteran-123456!',
    }).status_code == 200
    vet = TestClient(app)
    assert vet.post('/api/auth/login', json={'username': 'vet1', 'password': 'Veteran-123456!'}).is_success
    vet_id = vet.get('/api/auth/me').json()['id']

    # Seed an existing Boss Manual directly (simulating legacy account before career_stage existed)
    with app.state.Session.begin() as db:
        db.add(Record(kind='writers', ip_id=None, owner_id=vet_id, payload={
            'name': '张总',
            'industry': '保险与家庭保障',
            'status': 'active',
            'version': 1,
            'answers': [
                '从事家庭风险与保障规划 9 年的独立顾问，累计为 600+ 户家庭做过保单体检与方案配置。',
                '30–45 岁已婚有娃家庭支柱',
                '家庭全险定制规划与保单托管服务',
                '持证执业，近三年协助完成 47 起理赔',
                '预算 1 万一家三口怎么配？结节能买吗？',
                '反感只推高佣金不讲免责的话术',
                '不泄露客户隐私，不承诺刚兑收益',
                '直接耐心，像给老朋友拆账',
                '', '', '', '视频号、抖音',
            ],
            'skill_text': '# 张总 · 老板说明书',
            'rules': [],
            'history': [],
        }))

    # Fresh client logs in WITHOUT clicking career_stage -> auto-evaluates as veteran & enters directly!
    vet_fresh = TestClient(app)
    auto_login = vet_fresh.post('/api/auth/login', json={
        'username': 'vet1',
        'password': 'Veteran-123456!',
        'enforce_career_stage': True,
    })
    assert auto_login.status_code == 200, auto_login.text
    body = auto_login.json()
    assert body['career']['stage'] == 'veteran'
    assert body['career']['label'] == '久经打拼'
    assert body['career_auto_assessed']['stage'] == 'veteran'
    assert '张总' in body['career_auto_assessed']['reason']

    # Subsequent login without career_stage also enters directly (already evaluated)
    again = vet_fresh.post('/api/auth/login', json={
        'username': 'vet1',
        'password': 'Veteran-123456!',
        'enforce_career_stage': True,
    })
    assert again.status_code == 200, again.text
    assert again.json()['career']['stage'] == 'veteran'
    assert 'career_auto_assessed' not in again.json()
