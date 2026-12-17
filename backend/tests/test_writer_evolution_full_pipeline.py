"""Tests for per-user default writer evolution overlays, orthogonal oral+style-pack mix,
38-topic auto-crystal injection, and 4-channel derivative prompt wiring."""
from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import select

from backend.app.db import Record
from backend.app.integrations.writing_skills import apply_writing_skill_strategy
from backend.app.main import create_app


def _login(client: TestClient, username: str, password: str) -> None:
    r = client.post('/api/auth/login', json={'username': username, 'password': password})
    assert r.status_code == 200, r.text


def test_writer_evolution_adopt_rollback_isolation_oral_mix_and_derivatives(tmp_path):
    app = create_app(tmp_path)
    with TestClient(app) as admin, TestClient(app) as user_a, TestClient(app) as user_b:
        _login(admin, 'admin', 'admin')
        team = admin.post('/api/teams', json={'name': '进化测试组'}).json()
        ip = admin.post('/api/ips', json={'name': '进化测试IP', 'positioning': '家庭保障规划', 'team_id': team['id']}).json()
        assert admin.post('/api/users', json={
            'username': 'evo_a', 'password': 'Password123!', 'name': '张伟',
            'role': 'leader', 'team_id': team['id'], 'ip_ids': [ip['id']],
        }).status_code in (200, 201)
        assert admin.post('/api/users', json={
            'username': 'evo_b', 'password': 'Password456!', 'name': '李驰',
            'role': 'leader', 'team_id': team['id'], 'ip_ids': [ip['id']],
        }).status_code in (200, 201)

        # Enable LLM model settings so pending-content/generate can queue jobs
        assert admin.put('/api/settings', json={
            'model': {'enabled': True, 'base_url': 'https://api.example.com/v1', 'model': 'gpt-test', 'api_key': 'sk-test-123'},
        }).status_code == 200

        _login(user_a, 'evo_a', 'Password123!')
        _login(user_b, 'evo_b', 'Password456!')

        # 1. User A creates a custom 16-dim DNA style pack
        cp_res = user_a.post('/api/writing/style-packs/custom', json={
            'name': '张总温和拆条款风',
            'domain': '家庭保险规划',
            'tagline': '先讲真实花钱场景，再拆条款边界',
            'opening': '先别急着买，先看最关键的一条边界',
            'rhetoric': '生活化类比 + 数字锚点',
            'taboo': '绝不制造焦虑或承诺理赔',
            'recipe': '开场用家庭买单场景拉近距离，中段逐条对照条款原文，结尾落回可执行核对动作。',
            'radar_scores': {'专业度': 5, '口语感': 4},
        })
        assert cp_res.status_code == 200, cp_res.text

        # 2. User A approves 2 drafts (oral & gzh) and distills preferences (force=True)
        d1 = user_a.post('/api/drafts', json={
            'ip_id': ip['id'],
            'title': '重疾险癌症特药金四点核对',
            'skill': 'original-video-writer',
            'body': '买重疾险前先看条款，别急着付钱。第一看药品清单，第二看赔付比例。先查条款再决定。',
            'fact_status': 'none',
        }).json()
        assert user_a.post(f"/api/drafts/{d1['id']}/approve", json={'version': 1}).status_code == 200

        dist = user_a.post('/api/writing/preferences/distill', json={'style_key': '短视频口播通用', 'force': True})
        assert dist.status_code == 200, dist.text

        # 3. User A adopts distilled preference into original-video-writer (v1) and binds custom style pack (v2)
        ad = user_a.post('/api/writing/writer-overlays/original-video-writer/adopt', json={'style_key': '短视频口播通用'})
        assert ad.status_code == 200, ad.text
        assert ad.json()['version'] == 1
        assert '短视频口播通用' in ad.json()['adopted_style_keys']

        upd = user_a.put('/api/writing/writer-overlays/original-video-writer', json={
            'default_style_pack': '张总温和拆条款风',
            'stable_preferences': ['开头先抛家庭真实买单场景', '结尾给 1 个可执行核对动作'],
        })
        assert upd.status_code == 200, upd.text
        assert upd.json()['version'] == 2
        assert upd.json()['default_style_pack'] == '张总温和拆条款风'
        assert upd.json()['can_rollback'] is True

        # User B does NOT see User A's evolution overlay or custom pack (strict isolation)
        ov_b = user_b.get('/api/writing/writer-overlays').json()
        vid_b = next(x for x in ov_b['items'] if x['skill'] == 'original-video-writer')
        assert vid_b['version'] == 0
        assert vid_b['default_style_pack'] == ''

        # 4. Orthogonal oral + 16-dim custom style pack + adopted writer evolution rules + capped crystal
        with app.state.Session() as db:
            from backend.app.db import User
            ua_row = db.scalar(select(User).where(User.username == 'evo_a'))
            ctx = {'prompt': '基础写手提示词。\n', 'word_limit': 600}
            apply_writing_skill_strategy(
                ctx,
                skill='original-video-writer',
                topic='重疾险癌症特药金怎么挑',
                reference_text='很多家庭买重疾险只看保额不看特药清单。',
                koubo_route='auto',
                primary_style=None,  # should auto-pick User A's bound default_style_pack!
                db=db,
                user=ua_row,
            )
            assert '口播叠加文风指导（与五分法正交协作' in ctx['prompt']
            assert '张总温和拆条款风' in ctx['prompt']
            assert '默认写手个人进化规则（短视频写手 · 个人进化 v2' in ctx['prompt']
            assert ctx['writing_strategy']['style_pack']['oral_overlay'] is True
            assert ctx['writing_strategy']['style_pack']['from_writer_default'] is True
            assert len(ctx['writing_strategy']['style_pack']['crystals_used']) <= 1

            # Also verify P2 auto 38-topic crystal injection when no style pack is bound (gzh-writer)
            ctx_gzh = {'prompt': '公众号基础提示词。\n'}
            apply_writing_skill_strategy(
                ctx_gzh,
                skill='gzh-writer',
                topic='重疾险理赔核保避坑',
                reference_text='很多家庭买重疾险忽略健康告知和理赔免责条款。',
                db=db,
                user=ua_row,
            )
            assert '38主题自动匹配写法晶体骨架' in ctx_gzh['prompt']
            assert ctx_gzh['writing_strategy']['auto_crystals']['titles']

        # 5. Pending-publication 4-channel derivative generation wires strategy + evolution into jobs!
        # Bind custom pack to gzh-writer too and trigger derivative generation on approved draft d1
        assert user_a.put('/api/writing/writer-overlays/gzh-writer', json={
            'default_style_pack': '张总温和拆条款风',
            'stable_preferences': ['公众号每节配一条条款核对问题'],
        }).status_code == 200
        gen = user_a.post(f"/api/assets/pending-content/{d1['id']}/generate", json={
            'version': 1,
            'skills': ['gzh-writer'],
        })
        assert gen.status_code in (200, 202), gen.text
        job_id = gen.json()['jobs'][0]['id']
        with app.state.Session() as db:
            jrow = db.get(Record, job_id)
            jctx = (jrow.payload or {}).get('context') or {}
            assert '张总温和拆条款风' in jctx.get('prompt', '')
            assert '公众号每节配一条条款核对问题' in jctx.get('prompt', '')
            assert jctx.get('writing_strategy', {}).get('style_pack', {}).get('primary_style') == '张总温和拆条款风'

        # 6. Rollback restores original-video-writer back to v1
        rb = user_a.post('/api/writing/writer-overlays/original-video-writer/rollback')
        assert rb.status_code == 200, rb.text
        assert rb.json()['version'] == 1
        assert rb.json()['default_style_pack'] == ''
