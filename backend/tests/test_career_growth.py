"""Tests for 5-tier progressive career stages, blank guides before industry confirm, Lv.0 autofill, deregister, and growth upgrade."""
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
    assert admin.post('/api/users', json={
        'username': 'member1',
        'name': '张CC',
        'role': 'member',
        'team_id': team['id'],
        'ip_ids': [ip['id']],
        'password': 'Member-123456!',
    }).status_code == 200
    rookie = TestClient(app)
    member = TestClient(app)
    return app, admin, rookie, member, team, ip


def test_five_progressive_stages_blank_guides_and_lv0_autofill(tmp_path):
    _app, admin, rookie, _member, _team, ip = _setup(tmp_path)

    # 1. Public stages endpoint exposes 5 progressive tiers with Lv.0 破土萌芽
    stages_res = rookie.get('/api/career/stages')
    assert stages_res.status_code == 200
    stages = stages_res.json()['stages']
    assert [s['id'] for s in stages] == ['starter', 'novice', 'rising', 'veteran', 'master']
    assert [s['label'] for s in stages] == ['破土萌芽', '初出茅庐', '渐入佳境', '久经打拼', '独当一面']
    assert [s['level'] for s in stages] == [0, 1, 2, 3, 4]
    assert [len(s['visible_indices']) for s in stages] == [2, 4, 7, 9, 12]
    assert [len(s['required_indices']) for s in stages] == [1, 3, 6, 7, 8]

    # 2. Login selecting Lv.0 破土萌芽
    login_res = rookie.post('/api/auth/login', json={
        'username': 'rookie1',
        'password': 'Rookie-123456!',
        'career_stage': 'starter',
    })
    assert login_res.status_code == 200, login_res.text
    career = login_res.json()['career']
    assert career['stage'] == 'starter'
    assert career['level'] == 0
    assert career['label'] == '破土萌芽'
    assert career['chosen'] is True

    # 3. Before confirming industry, ALL reference examples & placeholders are blank
    ref_blank = rookie.get('/api/writers/reference?career_stage=starter').json()
    assert ref_blank['visible_indices'] == [0, 2]
    assert ref_blank['required_indices'] == [0]
    assert '无需年限和历史案例' in ref_blank['questions'][0]
    assert '免费科普/方案梳理' in ref_blank['questions'][2]
    assert all(g['example'] == '' and g['placeholder'] == '' for g in ref_blank['question_guides'])

    guides_blank = rookie.post('/api/writers/question-guides', json={'industry': '', 'career_stage': 'starter'}).json()
    assert all(g['example'] == '' and g['placeholder'] == '' for g in guides_blank['guides'])
    assert guides_blank['auto_fill_answers'] == {}

    # 4. After confirming industry in Lv.0, examples generate AND Q1+Q3 synchronously auto-fill
    guides_pet = rookie.post('/api/writers/question-guides', json={'industry': '宠物', 'career_stage': 'starter'}).json()
    assert guides_pet['guides'][0]['example'] and '宠物' in guides_pet['guides'][0]['example']
    assert guides_pet['guides'][2]['example'] and '宠物' in guides_pet['guides'][2]['example']
    assert set(guides_pet['auto_fill_answers'].keys()) == {'0', '2'}
    assert '宠物' in guides_pet['auto_fill_answers']['0']

    # 5. Lv.0 user generates Boss Manual with just Q1+Q3; injected hidden higher-stage answers are stripped for non-admin
    starter_answers = [''] * 12
    starter_answers[0] = guides_pet['auto_fill_answers']['0']
    starter_answers[2] = guides_pet['auto_fill_answers']['2']
    starter_answers[3] = '企图绕过前端手动填写高阶信任背书'

    gen_res = rookie.post('/api/writers/generate', json={
        'name': '小林',
        'industry': '宠物',
        'career_stage': 'starter',
        'answers': starter_answers,
    })
    assert gen_res.status_code == 200, gen_res.text
    writer = gen_res.json()
    assert writer['status'] == 'active'
    assert writer['career_stage'] == 'starter'
    assert writer['answers'][0] == starter_answers[0]
    assert writer['answers'][2] == starter_answers[2]
    assert writer['answers'][3] == ''  # hidden higher-stage field stripped for non-admin!
    assert '破土萌芽' in writer['skill_text']
    assert '不编造从业年限' in writer['skill_text']

    # 6. Non-admin cannot manually jump stage via PUT /api/career/stage or POST /api/writers/generate
    assert rookie.put('/api/career/stage', json={'stage': 'veteran'}).status_code == 403
    assert rookie.post('/api/writers/generate', json={
        'name': '小林',
        'industry': '宠物',
        'career_stage': 'veteran',
        'answers': starter_answers,
    }).status_code == 403

    # Admin CAN preview/switch stages freely
    assert admin.put('/api/career/stage', json={'stage': 'rising'}).status_code == 200

    # 7. Hot questions pulls from real leads when available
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


def test_progressive_growth_upgrade_from_lv0_to_lv1_and_lv2_and_deregister(tmp_path):
    app, _admin, rookie, member, _team, ip = _setup(tmp_path)

    # 1. Start rookie at Lv.0 破土萌芽
    assert rookie.post('/api/auth/login', json={
        'username': 'rookie1', 'password': 'Rookie-123456!', 'career_stage': 'starter',
    }).is_success
    me_id = rookie.get('/api/auth/me').json()['id']

    lv0_answers = [''] * 12
    lv0_answers[0] = '专注保险科普的条款翻译官，想帮普通上班族看懂第一份医疗险'
    lv0_answers[2] = '免费条款大白话科普与基础保障梳理'
    writer = rookie.post('/api/writers/generate', json={
        'name': '小林',
        'industry': '保险与家庭保障',
        'career_stage': 'starter',
        'answers': lv0_answers,
    }).json()

    # Before approving 1 draft, Lv.0 cannot upgrade to Lv.1 yet
    before = rookie.get('/api/career/profile').json()
    assert before['stage'] == 'starter'
    assert before['can_upgrade'] is False
    assert before['next_stage'] == 'novice'
    assert rookie.post('/api/career/apply-upgrade', json={
        'target_stage': 'novice',
        'writer_id': writer['id'],
        'expected_version': writer['version'],
        'answers_patch': {'1': '年轻上班族', '7': '真诚大白话'},
    }).status_code == 403

    # Approve 1 draft -> earns Lv.1 初出茅庐
    with app.state.Session.begin() as db:
        db.add(Record(kind='drafts', ip_id=ip['id'], owner_id=me_id, payload={
            'title': '年轻人第一份百万医疗险怎么避坑',
            'body': '先把医保和免赔额看明白，一切以白纸黑字条款为准。',
            'status': 'approved',
            'approved_version': 1,
            'version': 1,
            'history': [],
        }))

    analysis_lv1 = rookie.post('/api/career/analyze', json={'use_llm': False}).json()
    assert analysis_lv1['can_upgrade'] is True
    assert analysis_lv1['recommended_stage'] == 'novice'
    assert analysis_lv1['upgrade_proposal']['target_stage'] == 'novice'
    # Diff items should guide newly unlocked Q2 (1) and Q8 (7)
    diff_indices = [item['index'] for item in analysis_lv1['upgrade_proposal']['diff_items']]
    assert 1 in diff_indices and 7 in diff_indices
    assert any(item['index'] == 1 and item['is_new'] is True for item in analysis_lv1['upgrade_proposal']['diff_items'])

    applied_lv1 = rookie.post('/api/career/apply-upgrade', json={
        'target_stage': 'novice',
        'writer_id': writer['id'],
        'expected_version': writer['version'],
        'answers_patch': {
            '0': analysis_lv1['upgrade_proposal']['suggested_answers']['0'],
            '1': '25-35 岁第一次研究保险的年轻上班族与新手爸妈',
            '7': '真诚平视、说大白话。原话：“没写进合同的承诺，咱们一律别轻信。”',
        },
        'regenerate_manual': True,
    })
    assert applied_lv1.status_code == 200, applied_lv1.text
    lv1_body = applied_lv1.json()
    assert lv1_body['profile']['stage'] == 'novice'
    assert lv1_body['profile']['label'] == '初出茅庐'
    assert lv1_body['writer']['career_stage'] == 'novice'
    assert '初出茅庐' in lv1_body['writer']['skill_text']

    # 2. Simulate more real practice (3 more approved edited drafts + 2 assets) -> earns Lv.2 渐入佳境
    with app.state.Session.begin() as db:
        for i in range(3):
            db.add(Record(kind='drafts', ip_id=ip['id'], owner_id=me_id, payload={
                'title': f'给60岁父母配百万医疗险避坑指南第{i + 1}篇',
                'body': '先把父母医保和体检报告拿出来核对，再看百万医疗险免赔额和续保条款。',
                'status': 'approved',
                'approved_version': 2,
                'version': 2,
                'history': [{'version': 1, 'body': '原始草稿正文，未修改。'}],
            }))
        for i in range(2):
            db.add(Record(kind='assets', ip_id=ip['id'], owner_id=me_id, payload={
                'title': f'百万医疗险口播视频{i + 1}', 'status': 'ready',
            }))

    analysis_lv2 = rookie.post('/api/career/analyze', json={'use_llm': False}).json()
    assert analysis_lv2['can_upgrade'] is True
    assert analysis_lv2['recommended_stage'] == 'rising'
    assert any('百万医疗险' in t for t in analysis_lv2['top_topics'])
    lv2_diff_indices = [item['index'] for item in analysis_lv2['upgrade_proposal']['diff_items']]
    assert 4 in lv2_diff_indices and 6 in lv2_diff_indices

    lv1_writer = lv1_body['writer']
    applied_lv2 = rookie.post('/api/career/apply-upgrade', json={
        'target_stage': 'rising',
        'writer_id': lv1_writer['id'],
        'expected_version': lv1_writer['version'],
        'answers_patch': {
            '0': analysis_lv2['upgrade_proposal']['suggested_answers']['0'],
            '4': '百万医疗和惠民保怎么选？父母有高血压能买吗？',
            '6': '不泄露客户隐私，不编造案例，不承诺保证收益。',
        },
        'regenerate_manual': True,
    })
    assert applied_lv2.status_code == 200, applied_lv2.text
    assert applied_lv2.json()['profile']['stage'] == 'rising'
    assert applied_lv2.json()['writer']['career_stage'] == 'rising'

    # 3. Member can deregister their own Boss Profile with reset_career=true
    assert member.post('/api/auth/login', json={
        'username': 'member1', 'password': 'Member-123456!', 'career_stage': 'starter',
    }).is_success
    m_writer = member.post('/api/writers/generate', json={
        'name': '张CC',
        'industry': '保险与家庭保障',
        'career_stage': 'starter',
        'answers': lv0_answers,
    }).json()
    del_res = member.delete(f"/api/writers/{m_writer['id']}?version={m_writer['version']}&reset_career=true")
    assert del_res.status_code == 200, del_res.text
    assert member.get('/api/writers').json() == []

    # After deregister, next enforced login without career_stage requires re-selecting stage
    member_fresh = TestClient(app)
    reblocked = member_fresh.post('/api/auth/login', json={
        'username': 'member1',
        'password': 'Member-123456!',
        'enforce_career_stage': True,
    })
    assert reblocked.status_code == 428
    assert reblocked.json()['detail']['code'] == 'CAREER_STAGE_REQUIRED'


def test_koubo_route_locked_before_lv2_and_unlocked_at_lv2(tmp_path):
    app, _admin, rookie, _member, _team, ip = _setup(tmp_path)
    assert rookie.post('/api/auth/login', json={
        'username': 'rookie1', 'password': 'Rookie-123456!', 'career_stage': 'novice',
    }).is_success
    me_id = rookie.get('/api/auth/me').json()['id']

    novice_answers = [''] * 12
    novice_answers[0] = '新手条款翻译官'
    novice_answers[1] = '新手爸妈'
    novice_answers[2] = '免费科普'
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

    # Earn Lv.2 rising via real approved drafts & apply-upgrade
    with app.state.Session.begin() as db:
        for i in range(4):
            db.add(Record(kind='drafts', ip_id=ip['id'], owner_id=me_id, payload={
                'title': f'父母医疗险实战第{i + 1}篇',
                'body': '先把免赔额和健康告知核对清楚。',
                'status': 'approved',
                'approved_version': 2,
                'version': 2,
                'history': [{'version': 1, 'body': '旧草稿'}],
            }))
    up = rookie.post('/api/career/apply-upgrade', json={
        'target_stage': 'rising',
        'writer_id': writer['id'],
        'expected_version': writer['version'],
        'answers_patch': {
            '4': '百万医疗险怎么选？',
            '6': '不泄露客户隐私，不承诺收益。',
        },
        'regenerate_manual': True,
    })
    assert up.status_code == 200, up.text
    up_writer = up.json()['writer']

    unlocked_ctx = rookie.post(f'/api/drafts/{draft_id}/rewrite/context', json={
        **payload,
        'writer_id': up_writer['id'],
        'writer_version': up_writer['version'],
    })
    assert unlocked_ctx.status_code == 200, unlocked_ctx.text
    unlocked_body = unlocked_ctx.json()
    assert unlocked_body['writing_strategy']['koubo']['route'] == 'A'
    assert unlocked_body['writing_strategy']['koubo']['auto_detected'] is False
    assert '测试世界镇' in unlocked_body['prompt']


def test_login_gate_requires_stage_without_boss_manual_and_auto_evaluates_existing_manual(tmp_path):
    app, admin, rookie, _member, team, ip = _setup(tmp_path)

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

    # 2. Selecting Lv.0 starter on login succeeds immediately
    ok_pick = rookie.post('/api/auth/login', json={
        'username': 'rookie1',
        'password': 'Rookie-123456!',
        'career_stage': 'starter',
        'enforce_career_stage': True,
    })
    assert ok_pick.status_code == 200, ok_pick.text
    assert ok_pick.json()['career']['stage'] == 'starter'
    assert ok_pick.json()['career']['label'] == '破土萌芽'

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
