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

            # Verify unbound gzh-writer auto-matches `writing-agent-pro` style pack from title + body
            ctx_gzh = {'prompt': '公众号基础提示词。\n'}
            apply_writing_skill_strategy(
                ctx_gzh,
                skill='gzh-writer',
                topic='重疾险理赔核保避坑',
                reference_text='很多家庭买重疾险忽略健康告知和理赔免责条款。',
                db=db,
                user=ua_row,
            )
            assert 'writing-agent-pro' in ctx_gzh['prompt']
            assert ctx_gzh['writing_strategy']['writer_spec']['engine'] == 'writing-agent-pro'
            assert ctx_gzh['writing_strategy']['style_pack']['auto_matched'] is True
            assert ctx_gzh['writing_strategy']['style_pack']['primary_style']
            assert ctx_gzh['strategy_routing_pending']['mode'] == 'style_pack'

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


def test_rebuilt_four_pillar_writing_workflow(tmp_path, monkeypatch):
    """End-to-end verification for all 4 rebuilt workflow pillars:
    1) Distillation syncs to `writer-self-evolve` hub & daily scheduled job upgrades writer norms.
    2) Linked customer demand activates `customer-needs-miner` and highlights `demand_highlights` on drafts.
    3) `ip-writer-skill-builder` generic material init rewrite integrates Boss Manual (`owner-manual`).
    4) Dual-track core specs (oral=koubo / gzh+tietu+moments=writing-agent-pro) + LLM semantic routing for unbound packs.
    """
    import json
    from datetime import datetime, timedelta, timezone
    import httpx
    from backend.app.db import User
    from backend.app.integrations.writing_skills import enrich_writing_strategy_with_llm
    from backend.app.writing_evolution import EVOLVE_SCHED_KIND, run_due_writer_evolve_schedules
    from backend.app.worker import run_once

    app = create_app(tmp_path)
    with TestClient(app) as admin, TestClient(app) as user_a:
        _login(admin, 'admin', 'admin')
        team = admin.post('/api/teams', json={'name': '全链路测试组'}).json()
        ip = admin.post('/api/ips', json={'name': '张总测试IP', 'positioning': '家庭保险规划', 'team_id': team['id']}).json()
        assert admin.post('/api/users', json={
            'username': 'boss_a', 'password': 'Password123!', 'name': '张总',
            'role': 'leader', 'team_id': team['id'], 'ip_ids': [ip['id']],
        }).status_code in (200, 201)
        assert admin.put('/api/settings', json={
            'model': {'enabled': True, 'base_url': 'https://api.example.com/v1', 'model': 'gpt-test', 'api_key': 'sk-test-123'},
        }).status_code == 200

        _login(user_a, 'boss_a', 'Password123!')

        # --- Pillar 1: Distillation -> `writer-self-evolve` hub sync -> Daily scheduled evolution ---
        d_gzh = user_a.post('/api/drafts', json={
            'ip_id': ip['id'],
            'title': '居民养老险提前交怎么核对',
            'skill': 'gzh-writer',
            'body': '想提前交明年居民养老险，先确认参保地有没有开放。第一步查渠道，第二步核对年份。具体以当地经办机构为准。',
            'fact_status': 'none',
        }).json()
        assert user_a.post(f"/api/drafts/{d_gzh['id']}/approve", json={'version': 1}).status_code == 200

        dist = user_a.post('/api/writing/preferences/distill', json={'style_key': '公众号通用', 'force': True})
        assert dist.status_code == 200, dist.text
        dist_json = dist.json()
        assert dist_json['evolve_sync']['synced'] is True
        assert 'gzh-writer' in dist_json['evolve_sync']['target_skills']

        hub_before = user_a.get('/api/writing/evolve-hub').json()
        assert hub_before['skill_installed'] is True
        assert any(w['skill'] == 'gzh-writer' for w in hub_before['pending_writers'])

        # Configure daily schedule and make it due -> trigger daily runner
        sched_res = user_a.put('/api/writing/evolve-hub/schedule', json={'enabled': True, 'daily_hour': 4, 'daily_minute': 30})
        assert sched_res.status_code == 200
        assert sched_res.json()['daily_hour'] == 4

        with app.state.Session() as db:
            ua = db.scalar(select(User).where(User.username == 'boss_a'))
            srow = db.scalar(select(Record).where(Record.kind == EVOLVE_SCHED_KIND, Record.owner_id == ua.id))
            assert srow is not None
            srow.payload = {**(srow.payload or {}), 'next_run_at': (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()}
            db.commit()

        executed = run_due_writer_evolve_schedules(app)
        assert executed == 1

        # Verify gzh-writer overlay received synthesized writing_norms & structure_rules from `writer-self-evolve`
        ov_list = user_a.get('/api/writing/writer-overlays').json()['items']
        gzh_ov = next(x for x in ov_list if x['skill'] == 'gzh-writer')
        assert gzh_ov['version'] >= 1
        assert gzh_ov['evolved_by_skill'] is True
        assert len(gzh_ov['writing_norms']) >= 2
        assert len(gzh_ov['structure_rules']) >= 2

        # --- Pillar 2 & 3: Boss Manual + ip-writer-skill-builder generic init + customer-needs-miner highlights ---
        with app.state.Session() as db:
            ua = db.scalar(select(User).where(User.username == 'boss_a'))
            kb_boss = Record(
                id='kb-boss-manual-1',
                kind='knowledge',
                owner_id=ua.id,
                payload={
                    'title': '张总·老板说明书',
                    'category_id': 'owner-manual',
                    'category_path': '1-老板说明书/老板说明书',
                    'status': 'verified',
                    'hash': 'hash-boss-1',
                    'path': '1-老板说明书/张总·老板说明书.md',
                    'text': '我是10年资深家庭保险规划顾问张总，服务30-45岁中产家庭，主讲重疾险与医疗险避坑，称呼观众为朋友们，绝不承诺理赔。',
                },
            )
            mat = Record(
                id='mat-viral-1',
                kind='materials',
                owner_id=ua.id,
                payload={
                    'title': '35岁买重疾险别踩这3个坑',
                    'body': '很多人买重疾险只看保额不看癌症特药和免责条款。',
                    'platform': '抖音',
                    'status': 'pending',
                },
            )
            lead = Record(
                id='lead-need-1',
                kind='leads',
                owner_id=ua.id,
                payload={
                    'material_id': 'mat-viral-1',
                    'body': '我有甲状腺结节2级，35岁预算5000能买哪款重疾险？会不会被拒保？',
                    'content_type': '需求',
                    'intent': '问方案',
                    'effective_demand': True,
                    'likes': 18,
                },
            )
            db.add_all([kb_boss, mat, lead])
            db.commit()

        preview = user_a.post('/api/materials/mat-viral-1/writing/context', json={
            'writer_id': 'default:ip-writer-skill-builder',
            'writer_version': 1,
            'reference': '买重疾险先看这三点：第一看特药清单，第二看体检异常能不能过，第三看续保和等待期。',
            'need_id': 'lead-need-1',
            'koubo_route': 'auto',
        })
        assert preview.status_code == 200, preview.text
        pctx = preview.json()
        assert '已集成《老板说明书》' in pctx['prompt']
        assert '10年资深家庭保险规划顾问张总' in pctx['prompt']
        assert '初始化写手（ip-writer-skill-builder）爆款素材通用初改规范' in pctx['prompt']
        assert '客户需求挖掘写手（customer-needs-miner）联动分析指令' in pctx['prompt']
        assert 'gameworld-science-koubo' in pctx['prompt']
        assert pctx['owner_manual_integrated']['title'] == '张总·老板说明书'
        assert pctx['demand_mining_enabled'] is True

        # Queue & run worker job with mock LLM returning `demand_highlights`
        submit_job = user_a.post('/api/materials/mat-viral-1/writing', json={
            'writer_id': 'default:ip-writer-skill-builder',
            'writer_version': 1,
            'reference': '买重疾险先看这三点：第一看特药清单，第二看体检异常能不能过，第三看续保和等待期。',
            'need_id': 'lead-need-1',
            'koubo_route': 'auto',
            'request_id': 'req-four-pillar-1',
        })
        assert submit_job.status_code == 200, submit_job.text
        job_id = submit_job.json()['id']

        mock_draft_json = json.dumps({
            'title': '有结节还能买重疾险吗',
            'cover': '结节买重疾先看3步',
            'body': '朋友们，体检发现甲状腺结节别慌，先别直接乱买。第一看结节分级，第二看五档结论差别，第三按预算做规划。',
            'publish_copy': '甲状腺结节投保重疾险先看分级与通道差异，附三步自查法。',
            'tags': ['重疾险', '甲状腺结节'],
            'comment_insights': '客户主要担心结节被拒保和预算5000够不够。',
            'fact_check': '以实际条款与审核结论为准。',
            'extras': '',
            'demand_highlights': [
                '【核心痛点】35岁带甲状腺结节2级，担心直接被拒保且预算约5000元。',
                '【必答问题】说清标准体/除外/加费/延期/拒保五档差别，不把除外说成拒保。',
                '【落地动作】先整理近半年超声复查报告再走智能通道试算。',
            ],
        }, ensure_ascii=False)

        import backend.app.worker as worker_mod

        class _FakeWorkerClient:
            def __init__(self, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def post(self, url, **kwargs):
                return httpx.Response(
                    200,
                    json={'choices': [{'message': {'content': mock_draft_json}}]},
                    request=httpx.Request('POST', url),
                )

        monkeypatch.setattr(worker_mod.httpx, 'Client', _FakeWorkerClient)
        try:
            assert run_once(app)
        finally:
            monkeypatch.undo()

        job_done = user_a.get(f'/api/jobs/{job_id}').json()
        assert job_done['status'] == 'completed', job_done
        draft_res = user_a.get(f"/api/drafts/{job_done['draft_id']}").json()
        assert draft_res['owner_manual_integrated']['title'] == '张总·老板说明书'
        assert len(draft_res['demand_highlights']) == 3
        assert draft_res['demand_highlights'][0].startswith('【核心痛点】')

        # User can freely trim/delete a highlight via PATCH /api/drafts/{id}
        trimmed = user_a.patch(f"/api/drafts/{job_done['draft_id']}", json={
            'version': draft_res['version'],
            'demand_highlights': draft_res['demand_highlights'][:1],
        })
        assert trimmed.status_code == 200, trimmed.text
        assert len(trimmed.json()['demand_highlights']) == 1

        # --- Pillar 4: LLM semantic routing for unbound `writing-agent-pro` & `gameworld-science-koubo` ---
        def _route_mock(request: httpx.Request) -> httpx.Response:
            req_obj = json.loads(request.content.decode('utf-8'))
            sys_msg = str((req_obj.get('messages') or [{}])[0].get('content') or '')
            if 'writing-agent-pro' in sys_msg:
                ans = json.dumps({
                    'primary_style': '普通人理财陪伴型',
                    'secondary_style': '温柔案例陪伴型',
                    'reason': '文章围绕家庭退休养老金储备与长期钱包安排，最契合普通人理财陪伴型。',
                    'content_focus': '从退休每月现金流缺口切入，温和讲清缴费年份与领取规划。',
                }, ensure_ascii=False)
            else:
                ans = json.dumps({
                    'route': 'C',
                    'reason': '正文围绕甲状腺结节能否投保，属于典型 C 体况型核保问题。',
                    'audience_angle': '先读报告原文去掉恐吓，再讲齐五档结论与智能通道差别。',
                }, ensure_ascii=False)
            return httpx.Response(200, json={'choices': [{'message': {'content': ans}}]})

        app.state.enable_llm_routing = True
        app.state.llm_routing_transport = httpx.MockTransport(_route_mock)
        with app.state.Session() as db:
            ua = db.scalar(select(User).where(User.username == 'boss_a'))
            # Unbound moments-writer -> LLM upgrades to writing-agent-pro `普通人理财陪伴型`
            ctx_m = {'prompt': '朋友圈基础提示词。\n'}
            apply_writing_skill_strategy(
                ctx_m,
                skill='moments-writer',
                topic='40岁开始给家里准备退休养老金晚不晚',
                reference_text='很多中年家庭担心退休后每月收入断档，想提前规划一笔稳定现金流。',
                db=db,
                user=ua,
            )
            assert ctx_m['writing_strategy']['writer_spec']['engine'] == 'writing-agent-pro'
            assert 'koubo' not in ctx_m['writing_strategy']
            enrich_writing_strategy_with_llm(
                app, db, ua, ctx_m,
                base_url='https://api.example.com/v1', api_key='sk-test', model_name='gpt-test',
            )
            assert ctx_m['writing_strategy']['style_pack']['primary_style'] == '普通人理财陪伴型'
            assert ctx_m['writing_strategy']['style_pack']['ai_matched'] is True
            assert '大模型深度理解后确定的最终风格包' in ctx_m['prompt']

            # Unbound original-video-writer -> stays strictly on `gameworld-science-koubo` (NO writing-agent-pro style pack)
            ctx_v = {'prompt': '短视频基础提示词。\n', 'word_limit': 600}
            apply_writing_skill_strategy(
                ctx_v,
                skill='original-video-writer',
                topic='体检查出甲状腺结节还能买保险吗',
                reference_text='35岁体检查出结节2级，担心直接被拒保。',
                db=db,
                user=ua,
            )
            assert ctx_v['writing_strategy']['writer_spec']['engine'] == 'gameworld-science-koubo'
            assert 'style_pack' not in ctx_v['writing_strategy']
            enrich_writing_strategy_with_llm(
                app, db, ua, ctx_v,
                base_url='https://api.example.com/v1', api_key='sk-test', model_name='gpt-test',
            )
            assert ctx_v['writing_strategy']['koubo']['route'] == 'C'
            assert ctx_v['writing_strategy']['koubo']['ai_matched'] is True
            assert '大模型深度理解后确定的最终口播分型' in ctx_v['prompt']


def test_writer_overlay_rule_edit_and_prune(tmp_path):
    """Editing and pruning individual writer overlay rules persists cleanly, respects empty pruned overlays, and supports rollback."""
    from backend.app.writing_evolution import build_user_preference_prompt_block

    app = create_app(tmp_path)
    with TestClient(app) as admin, TestClient(app) as user_c:
        _login(admin, 'admin', 'admin')
        team = admin.post('/api/teams', json={'name': '规范编辑测试组'}).json()
        ip = admin.post('/api/ips', json={'name': '规范编辑IP', 'positioning': '家庭保障规划', 'team_id': team['id']}).json()
        assert admin.post('/api/users', json={
            'username': 'edit_u', 'password': 'Password123!', 'name': '编辑测试',
            'role': 'leader', 'team_id': team['id'], 'ip_ids': [ip['id']],
        }).status_code in (200, 201)
        _login(user_c, 'edit_u', 'Password123!')

        # Seed a distilled preference & adopt into viral-rewrite-writer
        d = user_c.post('/api/drafts', json={
            'ip_id': ip['id'],
            'title': '社保缴费怎么选档',
            'skill': 'original-video-writer',
            'body': '开头先抛具体缴费场景，再核对缴费记录和历史档位。先别急着点确认，核对清楚再缴费。',
            'fact_status': 'none',
        }).json()
        assert user_c.post(f"/api/drafts/{d['id']}/approve", json={'version': 1}).status_code == 200
        assert user_c.post('/api/writing/preferences/distill', json={'style_key': '短视频口播通用', 'force': True}).status_code == 200
        ad = user_c.post('/api/writing/writer-overlays/viral-rewrite-writer/adopt', json={'style_key': '短视频口播通用'})
        assert ad.status_code == 200, ad.text
        v1 = ad.json()
        assert v1['version'] == 1

        # Edit existing rule (including >160 char sentence) and prune other categories
        long_rule = (
            '开头直接把听众放进手机已打开、正准备选档或补缴的真实场景里，先讲这一步别急着点确认、应该先核对哪三个页面字段，'
            '再按参保地和个人缴费年限拆出可执行步骤，结合缴费记录、预计领取时间、实际缴费档次和当年一次性缴费金额逐项算清，'
            '涉及地方政策差异时明确提示去查对应小程序或柜台记录，最后提醒以当地社保部门正式窗口和页面为准，不替听众下绝对结论，确保口播自然且合规。'
        )
        assert len(long_rule) > 160
        upd = user_c.put('/api/writing/writer-overlays/viral-rewrite-writer', json={
            'writing_norms': ['先讲核对顺序，再给行动建议'],
            'structure_rules': ['首句 15 字内直入缴费痛点'],
            'stable_preferences': [long_rule],
            'kept_expressions': ['先别急着点确认'],
            'removed_or_softened': [],
            'forbidden_or_caution': ['禁止承诺绝对收益'],
        })
        assert upd.status_code == 200, upd.text
        v2 = upd.json()
        assert v2['version'] == 2
        assert v2['can_rollback'] is True
        assert v2['stable_preferences'] == [long_rule]
        assert v2['writing_norms'] == ['先讲核对顺序，再给行动建议']
        assert v2['structure_rules'] == ['首句 15 字内直入缴费痛点']
        assert v2['removed_or_softened'] == []
        assert v2['forbidden_or_caution'] == ['禁止承诺绝对收益']

        # Prune all rules to empty -> adopted raw preference must NOT resurrect in prompt
        cleared = user_c.put('/api/writing/writer-overlays/viral-rewrite-writer', json={
            'writing_norms': [],
            'structure_rules': [],
            'stable_preferences': [],
            'kept_expressions': [],
            'removed_or_softened': [],
            'forbidden_or_caution': [],
        })
        assert cleared.status_code == 200, cleared.text
        assert cleared.json()['version'] == 3
        with app.state.Session() as db:
            from backend.app.db import User
            u_row = db.scalar(select(User).where(User.username == 'edit_u'))
            prompt_block, used_keys = build_user_preference_prompt_block(
                db, u_row, primary_style=None, skill='viral-rewrite-writer',
            )
            assert prompt_block == ''
            assert used_keys == []

        # Rollback restores v2 rules intact
        rb = user_c.post('/api/writing/writer-overlays/viral-rewrite-writer/rollback')
        assert rb.status_code == 200, rb.text
        assert rb.json()['version'] == 2
        assert rb.json()['stable_preferences'] == [long_rule]
        assert rb.json()['writing_norms'] == ['先讲核对顺序，再给行动建议']

