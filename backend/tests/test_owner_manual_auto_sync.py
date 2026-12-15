"""Tests for automatic Boss Profile -> Knowledge Base (1-老板说明书/老板说明书) sync across
draft creation, editing/renaming, multi-boss additions, and legacy startup backfill."""
from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import select

from backend.app.db import Record
from backend.app.main import create_app


def _login(client: TestClient, username: str = 'admin', password: str = 'admin') -> None:
    resp = client.post('/api/auth/login', json={'username': username, 'password': password})
    assert resp.status_code == 200, resp.text


def _full_answers(tag: str) -> list[str]:
    return [
        f'{tag}：从事保险规划10年，服务800+家庭',
        f'{tag}：30-45岁家庭支柱',
        f'{tag}：家庭全险方案与保单托管',
        f'{tag}：执业证、60+理赔案例',
        f'{tag}：预算一万怎么配？结节能买吗？',
        f'{tag}：反对只吹收益不看条款',
        f'{tag}：不承诺收益、不泄露隐私',
        f'{tag}：平实直接，先看风险边界',
        f'{tag}：看懂条款再下单',
        f'{tag}：称呼你，不叫家人们',
        '800',
        '抖音、视频号，优先视频号',
    ]


def test_draft_edit_and_multiple_bosses_sync_by_boss_name(tmp_path):
    app = create_app(tmp_path)
    with TestClient(app) as client:
        _login(client)

        # 1. Partial draft save (POST /api/writers) automatically enters 1-老板说明书/老板说明书
        partial_answers = ['专注家庭保险配置8年', '35岁宝妈', '重疾险与医疗险'] + [''] * 9
        r1 = client.post('/api/writers', json={
            'name': '热心市民李先生',
            'industry': '保险咨询',
            'answers': partial_answers,
        })
        assert r1.status_code == 200, r1.text
        boss1 = r1.json()
        assert boss1['owner_manual_doc_id']

        kb = [d for d in client.get('/api/knowledge').json() if d.get('category_id') == 'owner-manual']
        assert len(kb) == 1
        assert kb[0]['id'] == boss1['owner_manual_doc_id']
        assert kb[0]['title'] == '热心市民李先生·老板说明书'
        assert kb[0]['path'] == '1-老板说明书/热心市民李先生-老板说明书.md'
        assert kb[0]['category_path'] == '1-老板说明书/老板说明书'
        assert kb[0]['status'] == 'pending'

        # Verify stored content has the filled answers
        doc1 = client.get(f"/api/knowledge/{kb[0]['id']}").json()
        assert '专注家庭保险配置8年' in doc1['text']
        assert '所属行业：保险咨询' in doc1['text']

        # 2. Updating Boss 1 to complete 12/12 answers via PATCH updates in place & upgrades to verified
        r1_upd = client.patch(f"/api/writers/{boss1['id']}", json={
            'version': boss1['version'],
            'name': '热心市民李先生',
            'industry': '保险咨询',
            'answers': _full_answers('李先生'),
        })
        assert r1_upd.status_code == 200, r1_upd.text
        boss1 = r1_upd.json()

        kb = [d for d in client.get('/api/knowledge').json() if d.get('category_id') == 'owner-manual']
        assert len(kb) == 1
        assert kb[0]['id'] == boss1['owner_manual_doc_id']
        assert kb[0]['status'] == 'verified'
        assert '李先生：从事保险规划10年' in client.get(f"/api/knowledge/{kb[0]['id']}").json()['text']

        # 3. Adding a SECOND boss (via generate) saves a SEPARATE file by the second boss's name
        r2 = client.post('/api/writers/generate', json={
            'name': '张总',
            'industry': '财税咨询',
            'answers': _full_answers('张总'),
        })
        assert r2.status_code == 200, r2.text
        boss2 = r2.json()
        assert boss2['owner_manual_doc_id']
        assert boss2['owner_manual_doc_id'] != boss1['owner_manual_doc_id']

        # 4. Adding a THIRD boss (via draft POST) ALSO saves a separate file by name
        r3 = client.post('/api/writers', json={
            'name': '王总/家装',
            'industry': '全屋定制',
            'answers': ['做全屋定制12年', '改善房业主'] + [''] * 10,
        })
        assert r3.status_code == 200, r3.text
        boss3 = r3.json()

        kb = [d for d in client.get('/api/knowledge').json() if d.get('category_id') == 'owner-manual']
        assert len(kb) == 3
        by_title = {d['title']: d for d in kb}
        assert set(by_title.keys()) == {
            '热心市民李先生·老板说明书',
            '张总·老板说明书',
            '王总/家装·老板说明书',
        }
        assert by_title['张总·老板说明书']['path'] == '1-老板说明书/张总-老板说明书.md'
        # Slash in boss name is sanitized safely in path
        assert by_title['王总/家装·老板说明书']['path'] == '1-老板说明书/王总_家装-老板说明书.md'
        # Boss 2's compiled knowledge_sources should NOT pull Boss 1's owner manual
        assert all(src.get('category_id') != 'owner-manual' for src in boss2.get('knowledge_sources', []))

        # 5. Renaming Boss 3 updates its own doc name in place (still 3 total docs)
        r3_ren = client.patch(f"/api/writers/{boss3['id']}", json={
            'version': boss3['version'],
            'name': '王总装修顾问',
        })
        assert r3_ren.status_code == 200, r3_ren.text
        kb_after_rename = [d for d in client.get('/api/knowledge').json() if d.get('category_id') == 'owner-manual']
        assert len(kb_after_rename) == 3
        titles_after = {d['title'] for d in kb_after_rename}
        assert '王总装修顾问·老板说明书' in titles_after
        assert '王总/家装·老板说明书' not in titles_after


def test_startup_backfill_syncs_legacy_boss_profiles_idempotently(tmp_path):
    # Boot #1: inject two legacy writers (1 active with skill_text, 1 draft with 12 answers) with owner_manual_doc_id=None
    app1 = create_app(tmp_path)
    with app1.state.Session() as db:
        admin_id = db.scalars(select(Record)).first()  # ensure DB initialized
        from backend.app.db import User
        admin = db.scalar(select(User).where(User.username == 'admin'))
        db.add(Record(
            kind='writers',
            ip_id=None,
            owner_id=admin.id,
            payload={
                'name': '历史激活老板',
                'industry': '保险',
                'status': 'active',
                'version': 1,
                'answers': _full_answers('历史激活'),
                'skill_text': '# 历史激活老板 · 老板说明书\n这是历史正文',
                'rules': [],
                'history': [],
                'is_default': True,
            },
        ))
        db.add(Record(
            kind='writers',
            ip_id=None,
            owner_id=admin.id,
            payload={
                'name': '历史草稿老板',
                'industry': '医疗健康',
                'status': 'draft',
                'version': 1,
                'answers': _full_answers('历史草稿'),
                'skill_text': '',
                'rules': [],
                'history': [],
                'is_default': False,
            },
        ))
        db.commit()

    # Boot #2: startup backfill should automatically populate 1-老板说明书/老板说明书
    app2 = create_app(tmp_path)
    with TestClient(app2) as client:
        _login(client)
        kb = [d for d in client.get('/api/knowledge').json() if d.get('category_id') == 'owner-manual']
        assert len(kb) == 2
        by_title = {d['title']: d for d in kb}
        assert set(by_title.keys()) == {'历史激活老板·老板说明书', '历史草稿老板·老板说明书'}
        assert by_title['历史激活老板·老板说明书']['status'] == 'verified'
        assert by_title['历史草稿老板·老板说明书']['status'] == 'verified'

    # Boot #3: idempotent — still exactly 2 docs, no duplicates
    app3 = create_app(tmp_path)
    with TestClient(app3) as client:
        _login(client)
        kb3 = [d for d in client.get('/api/knowledge').json() if d.get('category_id') == 'owner-manual']
        assert len(kb3) == 2


def test_core_six_required_allows_generate_with_unlimited_word_limit(tmp_path):
    from backend.app.writing import body_length_check

    app = create_app(tmp_path)
    with TestClient(app) as client:
        _login(client)

        ref = client.get('/api/writers/reference').json()
        assert ref['required_indices'] == [0, 1, 2, 4, 6, 7]
        assert ref['optional_indices'] == [3, 5, 8, 9, 10, 11]
        assert ref['default_word_limit'] is None
        assert ref['default_answers'] == {'11': '视频号、抖音、小红书、公众号'}

        # Core 6 filled, optional Q10/Q11 blank, Q12 filled with default 4 platforms
        core_only = [''] * 12
        core_only[0] = '专注家庭保险规划10年，服务500+家庭'
        core_only[1] = '30-45岁家庭支柱，担心买错保单'
        core_only[2] = '家庭全险定制，主力年缴8000-20000元'
        core_only[4] = '预算1万怎么配？结节能买吗？老人医疗险怎么选？'
        core_only[6] = '不承诺收益，不做车险，不泄露隐私'
        core_only[7] = '直白算账风格，原话：先把风险和条款讲明白再掏钱。'
        core_only[11] = '视频号、抖音、小红书、公众号'

        # Missing one core required item -> 422
        missing_one = list(core_only)
        missing_one[4] = ''
        bad = client.post('/api/writers/generate', json={'name': '残缺老板', 'industry': '保险', 'answers': missing_one})
        assert bad.status_code == 422

        # All 6 core required items filled, Q10 & Q11 blank -> 200 with word_limit=None (no limit)
        ok = client.post('/api/writers/generate', json={'name': '极速建档老板', 'industry': '保险', 'answers': core_only})
        assert ok.status_code == 200, ok.text
        writer = ok.json()
        assert writer['status'] == 'active'
        assert writer['word_limit'] is None
        assert writer['answers'][9] == ''
        assert writer['answers'][10] == ''
        assert writer['answers'][11] == '视频号、抖音、小红书、公众号'
        assert '口播正文字数不限制' in writer['skill_text']
        # Unfilled optional Q4/Q6/Q9/Q10/Q11 should be cleanly omitted instead of ugly blank headings
        assert '### 4.' not in writer['skill_text']
        assert '### 6.' not in writer['skill_text']
        assert '### 9.' not in writer['skill_text']
        assert '### 10.' not in writer['skill_text']
        assert '### 11.' not in writer['skill_text']
        assert '### 12.' in writer['skill_text']
        # Review body_length_check honors unlimited oral length for custom boss profile with word_limit=None
        long_text = '保' * 1200
        chk = body_length_check(
            {'skill': 'original-video-writer', 'word_limit': None, 'writer_snapshot': {'is_system': False}},
            long_text,
        )
        assert chk['passed'] is True
        assert chk['limit'] is None
        # Synced into Knowledge Base under 1-老板说明书/老板说明书
        kb = [d for d in client.get('/api/knowledge').json() if d.get('category_id') == 'owner-manual']
        assert any(d['title'] == '极速建档老板·老板说明书' and d['status'] == 'verified' for d in kb)
